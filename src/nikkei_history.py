"""Bounded Notion reads. The archive is queried by issue date, never by creation order."""

import json
import os
import re
import sqlite3
import time
from contextlib import closing
from datetime import date, timedelta

import requests

from src.nikkei_ranking import check, ident


def notion_request(path, payload=None):
    for attempt in range(4):
        try:
            # Keep the integration below the sustained read rate even on fast connections.
            time.sleep(0.35)
            resp = requests.request(
                "POST" if payload is not None else "GET",
                "https://api.notion.com/v1/" + path,
                json=payload,
                timeout=25,
                headers={
                    "Authorization": "Bearer " + os.environ["NOTION_TOKEN"],
                    "Notion-Version": "2022-06-28",
                },
            )
            if resp.ok:
                return resp.json()
            if resp.status_code not in (429, 500, 502, 503, 504):
                raise ValueError("notion_access")
            time.sleep(max(2**attempt, int(resp.headers.get("Retry-After", 1))))
        except requests.RequestException:
            time.sleep(2**attempt)
    raise RuntimeError("notion_unavailable")


def get_body(pid):
    result = notion_request(f"blocks/{pid}/children?page_size=100")
    if result["has_more"]:
        raise ValueError("truncated_body")
    parts = []
    active = False
    for b in result["results"]:
        field = b["type"]
        value = "".join(t["plain_text"] for t in b[field].get("rich_text", []))
        if field == "heading_2":
            active = value == "本文"
        elif active and field == "paragraph":
            parts.append(value)
    return "\n".join(parts)


def library(day, edition, days, scored):
    db = os.getenv("NIKKEI_ARTICLES_DB_ID") or os.environ["NOTION_ARTICLE_DB_ID"]
    start = (date.fromisoformat(day) - timedelta(days=days)).isoformat()
    payload = {
        "filter": {
            "and": [
                {"property": "Issue Date", "date": {op: value}}
                for op, value in [("on_or_after", start), ("on_or_before", day)]
            ]
        },
        "page_size": 100,
    }
    current = []
    old = []
    by_url = {a["url"]: a for a in scored}
    seen = set()
    for _ in range(48):
        res = notion_request("databases/" + db + "/query", payload)
        for row in res["results"]:
            props = row["properties"]
            if (props["Source"]["select"] or {}).get("name") != "Nikkei":
                continue
            ed = (props["Edition"]["select"] or {}).get("name")
            when = props["Issue Date"]["date"]["start"][:10]
            if ed not in ("morning", "evening") or (when, ed == "evening") > (
                day,
                edition == "evening",
            ):
                continue
            url = props["URL"]["url"]
            a = {
                "title": "".join(t["plain_text"] for t in props["Title"]["title"]),
                "url": url,
                "page_id": row["id"],
                "notion_url": row["url"],
                "body": "",
                "edition": ed,
                "date": when,
            }
            check([a])
            if (day, edition) == (when, ed):
                src = by_url.get(url, {})
                if src.get("page_id") and norm_id(src["page_id"]) != norm_id(row["id"]):
                    raise ValueError("notion_page_mismatch")
                if src and a["title"] not in (
                    src.get("title"),
                    src.get("source_title"),
                    src.get("page_title"),
                    src.get("headline"),
                ):
                    raise ValueError("notion_title_mismatch")
                status = (props["Full Text Status"]["select"] or {}).get("name")
                if status == "rejected_navigation_text":
                    # The saver intentionally rejected this body. Never resurrect the
                    # scraped navigation text from the scoring input or Notion.
                    a["body"] = ""
                elif status in ("saved", "existing"):
                    a["body"] = src.get("text") or get_body(row["id"])
                else:
                    raise ValueError("notion_body_status")
                a["published_at"] = src.get("published_at") or None
                a["source_revision"] = src.get("revision") or None
                a["legacy"] = props["Importance Score"]["number"]
                if src and a["legacy"] != src.get("importance_score"):
                    raise ValueError("notion_score_mismatch")
                current.append(a)
            else:
                old.append(dict(a, mutable=True))
        if not res["has_more"]:
            if not by_url or set(by_url) - {a["url"] for a in current}:
                raise ValueError("notion_save_missing")
            return current, old
        cursor = res["next_cursor"]
        if not cursor or cursor in seen:
            raise ValueError("invalid_cursor")
        seen.add(cursor)
        payload["start_cursor"] = cursor
    raise ValueError("notion_page_limit")


def norm_id(pid):
    return pid.replace("-", "").lower()


def _published_rows(state, day, ed, notion):
    """Only committed delivery rows authorize a historical issue.
    The checkpoint file may have been generated by a different process.
    """
    import hashlib

    from bs4 import BeautifulSoup

    stamp = day.replace("-", "")
    stem = f"{ed}-{stamp}"
    path = state / (stem + ".report.json")
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("checkpoint_missing")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != notion["report_hash"]:
        raise ValueError("checkpoint_changed")
    doc = json.loads(raw)
    if (doc["issue_date"], doc["edition"]) != (stamp, ed):
        raise ValueError("wrong_issue")
    html = doc["html"]
    soup = BeautifulSoup(html, "html.parser")
    audit = state / "briefing" / (stem + ".json")
    previous = {}
    verified_revision = False
    if audit.is_file() and not audit.is_symlink():
        saved = json.loads(audit.read_bytes())
        v = saved["summary"]
        if (v.get("issue_date"), v.get("edition")) == (day, ed) and v.get(
            "mode"
        ) != "blocked":
            if (
                v.get("html_sha256")
                and v["html_sha256"] != hashlib.sha256(html.encode()).hexdigest()
            ):
                raise ValueError("revision_mismatch")
            verified_revision = bool(v.get("html_sha256"))
            previous = {
                (x["url"], x["title"], x["notion_url"]): (k, x)
                for k, x in saved["articles"].items()
            }
    records = []
    for row in soup.select("table.idx tr"):
        original, page = row.select("a")
        url = original["href"]
        title = original.get_text()
        key, x = previous.get((url, title, page["href"]), ("", {}))
        if verified_revision and (not key or x.get("article_id") != ident(url)):
            raise ValueError("invalid_revision_mapping")
        key = key or next(
            (
                r["page_id"]
                for r in notion["pages"]
                if r["url"] == url and r["title"] == title
            ),
            "",
        )
        if not key:
            match = re.search(
                r"([0-9a-fA-F]{32})$", page["href"].replace("-", "").rstrip("/")
            )
            key = match[1] if match else ""
        rec = dict(
            date=day,
            edition=ed,
            url=url,
            title=title,
            body="",
            page_id=key,
            notion_url=page["href"],
            exposure="main" if row.find("b") else "index",
            origin="checkpoint",
            revision=x.get("revision") if verified_revision else None,
            source_revision=x.get("source_revision"),
            actor=x.get("actor", ""),
            event=x.get("event", ""),
            region=x.get("region", ""),
            stage=x.get("stage", ""),
            published_at=x.get("published_at"),
        )
        if rec["revision"]:
            rec["origin"] = "delivered_revision"
        records.append(rec)
    if records:
        check(records)
        if verified_revision and len(records) != len(previous):
            raise ValueError("incomplete_revision_mapping")
        return records
    # Legacy reports may contain only selected links. Current Notion attributes
    # are useful only if corroborated by that specific delivered report.
    links = {}
    for anchor in soup.select("a[href]"):
        try:
            links[ident(anchor["href"])] = anchor
        except ValueError:
            continue
    return [
        dict(
            p,
            body="",
            origin="legacy_link",
            exposure="unknown",
            url=links[ident(p["url"])]["href"],
            title=links[ident(p["url"])].get_text(strip=True) or p["title"],
        )
        for p in notion["pages"]
        if ident(p["url"]) in links
    ]


def delivered(state, day, edition, notion_rows):
    """Materialize as-of history on demand. No post-SMTP write or mutable cursor."""
    start = date.fromisoformat(day) - timedelta(days=9)
    end = date.fromisoformat(day)
    journal = state / "issues.sqlite3"
    diagnostics = []
    result = {}
    if not journal.is_file():
        return [], [{"delivery": "unknown", "reason": "no_ledger"}]
    if journal.is_symlink():
        raise ValueError("invalid_delivery_ledger")
    with closing(
        sqlite3.connect(journal.resolve().as_uri() + "?mode=ro", uri=True)
    ) as db:
        rows = db.execute(
            "select issue_date,edition,delivery,generation,report_hash from issues where issue_date between ? and ? order by issue_date,edition",
            (start.strftime("%Y%m%d"), end.strftime("%Y%m%d")),
        ).fetchall()
    for stamp, ed, status, generation, checksum in rows:
        when = date.fromisoformat(stamp).isoformat()
        if ed not in ("morning", "evening") or (when, ed == "evening") >= (
            day,
            edition == "evening",
        ):
            continue
        note = dict(date=when, edition=ed, delivery=status, generation=generation)
        diagnostics.append(note)
        if status != "smtp_accepted":
            continue
        if not (state / f"{ed}-{stamp}.report.json").exists():
            # No proof of a specific article in this confirmed issue. The current
            # Notion date cannot prove which links it contained.
            note.update(reason="missing_checkpoint", confirmed=None)
            continue
        pages = [p for p in notion_rows if (p["date"], p["edition"]) == (when, ed)]
        try:
            batch = _published_rows(
                state, when, ed, dict(report_hash=checksum, pages=pages)
            )
        except (ValueError, KeyError, TypeError, OSError) as exc:
            # A changed checkpoint must not silently turn a known predecessor into NEW.
            raise ValueError("unverified_delivery_history") from exc
        for p in batch:
            result[when, ed, ident(p["url"])] = p
        note.update(
            confirmed=len(batch),
            reason="" if batch else "no_confirmed_links",
            missing_revision=sum(not r.get("revision") for r in batch),
            provenance=sorted({r["origin"] for r in batch}),
        )
    return list(result.values()), diagnostics
