"""Read-only Notion companion. Use the same Windows writer lock, without production mutations."""
from __future__ import annotations
from contextlib import closing
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import re
import socket
import time
from urllib.parse import urlsplit

import requests

from src.intelligence_queue import Inbox, exclusive, authorize
from src.intelligence_watch import Monitor, article, project_index
from src.intelligence_watch_settings import Reader, encode, key_for, refresh
from src.intelligence_watch_bridge import bind
from src.intelligence_watch_store import Journal, transaction


class ReadOnly:
    def __init__(self, credential):
        self.session = requests.Session()
        self.session.headers.update({"Authorization": "Bearer " + credential, "Notion-Version": "2025-09-03"})
        self.calls = 0
        self.limited = 0

    def __call__(self, path, data):
        if not re.fullmatch(r"(?:data_sources/[a-f0-9-]+(?:/query)?|pages/[a-f0-9-]+/properties/[^/]+|blocks/[a-f0-9-]{32,36}/children(?:\?start_cursor=[A-Za-z0-9_-]+)?)", path):
            raise ValueError("Invalid source query")
        if (data is not None) != path.endswith("/query"):
            raise ValueError("Read-only queries only")
        for attempt in range(4):
            time.sleep(0.36)
            self.calls += 1
            try:
                res = self.session.request("POST" if data is not None else "GET",
                    "https://api.notion.com/v1/" + path, json=data, allow_redirects=False, timeout=(6, 45))
            except (requests.Timeout, requests.ConnectionError):
                if attempt == 3:
                    raise RuntimeError("Read failed") from None
                time.sleep(2**attempt)
                continue
            if res.status_code == 200:
                return res.json()
            self.limited+=int(res.status_code==429)
            if res.status_code != 429 and res.status_code < 500:
                raise RuntimeError("Read failed " + str(res.status_code))
            delay=max(1,int(res.headers.get("Retry-After", 2**attempt)))
            if delay>60:
                raise RuntimeError("Retry deferred to next run")
            time.sleep(delay)
        raise RuntimeError("Source unavailable")


def public_feed(url, allowed_origins, fetch=requests.get):
    """Public RSS headers only. Never forward Notion credentials or follow links."""
    import feedparser
    route = urlsplit(url)
    if (route.scheme != "https" or route.username or route.password or route.port not in (None, 443)
            or route.hostname not in allowed_origins or route.query or route.fragment):
        raise ValueError("Not an approved feed origin")
    with fetch(url, timeout=(5, 20), stream=True, allow_redirects=False) as response:
        if response.status_code != 200:
            raise RuntimeError("Feed unavailable")
        content = bytearray()
        for block in response.iter_content(32768):
            content.extend(block)
            if len(content) > 3000000:
                raise ValueError("Oversize feed")
    if b"<!ENTITY" in bytes(content).upper():
        raise ValueError("Invalid feed")
    parsed = feedparser.parse(bytes(content))
    if parsed.bozo or not parsed.version:
        raise ValueError("Malformed feed")
    for item in parsed.entries:
        if not item.get("link") or urlsplit(item.link).scheme != "https" or not item.get("title"):
            continue
        stamp = item.get("published_parsed") or item.get("updated_parsed")
        yield {"id": "feed:" + key_for(item.link), "title": item.title, "source": route.hostname,
               "published": time.strftime("%Y-%m-%d", stamp) if stamp else "",
               "published_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", stamp) if stamp else None,
               "url": item.link, "coverage": "title", "text": "", "score": None, "processed": False}


def ingest(journal, engine, source, iterable, today, version, started):
    db = journal.db
    n = 0
    try:
        for a in iterable:
            verdict = engine.route(a, today)
            journal.record(a, verdict)
            n += 1
        with transaction(db):
            db.execute("INSERT INTO status_log VALUES(?,?,1,?,'')", (source, started, n))
            db.execute("INSERT OR REPLACE INTO cursor_state VALUES(?,?)",
                       ("source:" + source, encode([version, started])))
    except Exception as exc:
        db.execute("INSERT INTO status_log VALUES(?,?,0,?,?)", (source, started, n, type(exc).__name__))
        raise
    return n


def batch(journal, engine, today, *, screened=None, analyzer=None):
    """No remote processing unless both a screened title and an approved callback exist."""
    cfg = engine.cfg
    output, failures = [], []
    for content in journal.take(cfg):
        def process(item):
            # Never send the raw preview, internal project, identity or Notion URL.
            public = (screened or {}).get(item["id"])
            opinion = None
            if public and analyzer and public == item["title"]:
                opinion = analyzer({"article": public}, cfg.values["objective"], screened=True)
            result = engine.route(item, today, opinion)
            return {"decision": result, "analysis": opinion, "status": "proposal"}
        try:
            proposal = journal.complete(content, process)
            output.append(dict(proposal, content=content))
        except Exception as exc:
            failures.append([content, type(exc).__name__])
    return output, failures


def cycle(queue, reader, today, *, hosts=(), now=time.time, fetch=requests.get,
          screened=None, analyzer=None):
    journal = Journal(queue)
    db = queue.db
    queue.recover()
    cfg, cached, stamp = refresh(db, reader.config)
    result = dict(version=cfg.version, cached=cached, fetched=stamp, errors=[], counts={}, targets=[])
    if cached:
        result["errors"].append("stale_configuration")
        return result
    projects = project_index(bind(reader.rows("projects"), cfg))
    engine = Monitor(cfg, projects)
    result["targets"] = list(cfg.plan())
    # Changes to anchors, ownership, or activation require a full re-screen.
    version = key_for([cfg.version, sorted((k, p["status"], sorted(p["entities"]), p["anchors"], p["headline"])
                                          for k, p in projects.items())])
    for source in ("general", "nikkei"):
        row = db.execute("SELECT v FROM cursor_state WHERE k=?", ("source:" + source,)).fetchone()
        where = None
        if row and json.loads(row[0])[0] == version:
            # Read the overlapping timestamp again. Stable input IDs prevent repeat billing.
            since = datetime.fromtimestamp(json.loads(row[0])[1], timezone.utc) - timedelta(minutes=2)
            where = {"timestamp": "last_edited_time", "last_edited_time": {"on_or_after": since.isoformat()}}
        start = now()
        try:
            rows = (article(r, source) for r in reader.rows(source, where))
            result["counts"][source] = ingest(journal, engine, source, rows, today, version, start)
        except Exception as exc:
            result["errors"].append([source, type(exc).__name__])
    for target in cfg.feeds:
        if not target.get("Watch Feed") or target.get("Kind") != "rss":
            continue
        source = target["id"]
        try:
            start = now()
            hours = target["Watch Hours"]
            if not isinstance(hours, (int, float)) or hours <= 0:
                raise ValueError("Missing interval")
            last = db.execute("SELECT v FROM cursor_state WHERE k=?", ("source:" + source,)).fetchone()
            if last and json.loads(last[0])[0] == version and start-json.loads(last[0])[1] < hours*3600:
                continue
            rows = public_feed(target["RSS"], hosts, fetch)
            result["counts"][source] = ingest(journal, engine, source, rows, today, version, start)
        except Exception as exc:
            result["errors"].append([source, type(exc).__name__])
    if not result["errors"]:
        result["proposals"], failures = batch(journal, engine, today, screened=screened, analyzer=analyzer)
        result["errors"].extend(failures)
    result["pending"] = dict(db.execute("SELECT lane,count(*) FROM work GROUP BY lane"))
    return result


def main():
    root = Path(os.environ["LOCALAPPDATA"]) / "CompanyIntelligence"
    owner = json.loads((root / "writer.json").read_text("utf-8-sig"))
    catalog = json.loads((root / "watch-sources.json").read_text("utf-8-sig"))
    authorize(owner, catalog["projects"]["database"], socket.gethostname())
    reader = Reader(ReadOnly(os.environ["NOTION_TOKEN"]), catalog)
    today = datetime.now(timezone(timedelta(hours=9))).date().isoformat()
    with exclusive(root), closing(Inbox(root / "watch.db")) as inbox:
        result = cycle(inbox, reader, today, hosts=owner.get("feed_hosts", []))
        result["calls"] = reader.request.calls
        path = root / "watch-run.json"
        tmp = path.with_suffix(".new")
        tmp.write_text(encode(result), "utf8")
        tmp.replace(path)
        if result["errors"]:
            raise RuntimeError("Incomplete watch run")


if __name__ == "__main__":
    main()
