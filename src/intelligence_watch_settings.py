"""Read-only business configuration, separate from legacy policy checks."""
from __future__ import annotations

import hashlib
import json
import math
import re
import time

from src.intelligence_identity import EntityIndex, normalize

TIERS = ("T1", "T2", "T3", "T4")
DIMENSIONS = ("market", "fit", "impact", "opportunity", "novelty", "evidence")
TABLES = ("entities", "targets", "rules", "policy")
REQUIRED = {"entities": {"Name", "EntityKey", "Status", "Aliases", "Watch"},
            "targets": {"Label", "Query", "Kind", "Enabled"},
            "rules": {"TagName", "Keywords", "MatchField", "Weight", "Enabled"},
            "policy": {"Rule ID", "Condition", "Enabled", "Watch Enabled"}}


def encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def key_for(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def split(s):
    return [x.strip() for x in re.split(r"[,\n|、]", s or "") if x.strip()]


def terms(row):
    return [row["Name"], *split(row.get("Aliases")), *split(row.get("Former Names"))]


def entity_id(row):
    return row.get("EntityKey") or "page:" + row["id"].replace("-", "")


def decode(prop):
    kind = prop["type"]
    val = prop.get(kind)
    if prop.get("has_more"):
        raise ValueError("Partial property")
    if kind in ("title", "rich_text"):
        return "".join(item["plain_text"] for item in val)
    if kind in ("select", "status"):
        return (val or {}).get("name")
    if kind in ("relation", "multi_select"):
        return [item["id" if kind == "relation" else "name"] for item in val]
    if kind == "date":
        return (val or {}).get("start")
    return val if kind in ("url", "number", "checkbox") else None


class Reader:
    """Only query data sources. DB IDs are checked as parents, never queried as sources."""

    def __init__(self, request, catalog):
        self.request, self.catalog = request, catalog

    def rows(self, table, where=None):
        source = self.catalog[table]["source"]
        url = "data_sources/" + source
        schema = self.request(url, None)
        if schema["parent"]["database_id"] != self.catalog[table]["database"]:
            raise ValueError("Wrong parent")
        if REQUIRED.get(table, set()) - schema["properties"].keys():
            raise ValueError("Missing configuration fields")
        seen, cursors = set(), set()
        payload = {"filter": where} if where else {}
        while True:
            response = self.request(url + "/query", payload)
            if type(response["has_more"]) is not bool:
                raise ValueError("Incomplete page")
            for page in response["results"]:
                uid = page["id"]
                if uid in seen or page["parent"]["data_source_id"] != source:
                    raise ValueError("Duplicate or misplaced row")
                seen.add(uid)
                row = {}
                for field, prop in page["properties"].items():
                    if prop.get("has_more") and prop["type"] == "relation":
                        row[field] = self.relation(uid, prop["id"])
                    else:
                        row[field] = decode(prop)
                yield dict(row, id=uid, created=page["created_time"], edited=page["last_edited_time"])
            if not response["has_more"]:
                break
            cursor = response["next_cursor"]
            if not cursor or cursor in cursors:
                raise ValueError("Incomplete query")
            payload = dict(payload, start_cursor=cursor)
            cursors.add(cursor)

    def relation(self, uid, prop):
        base = "pages/" + uid + "/properties/" + prop
        url, ids, seen = base, [], set()
        while True:
            result = self.request(url, None)
            ids.extend(i["relation"]["id"] for i in result["results"])
            if not result["has_more"]:
                return ids
            cur = result["next_cursor"]
            if not cur or cur in seen:
                raise ValueError("Incomplete relation")
            seen.add(cur)
            url = base + "?start_cursor=" + cur

    def config(self):
        def snapshot():
            return {k: sorted(self.rows(k), key=lambda x: x["id"]) for k in TABLES}
        a = snapshot()
        if a != snapshot():
            raise ValueError("Settings changed during pagination")
        return a


class Settings:
    def __init__(self, raw):
        self.raw = raw
        self.version = key_for(raw)
        sections = {}
        for table in TABLES:
            if len({r["id"] for r in raw[table]}) != len(raw[table]):
                raise ValueError("Duplicate row")
        for row in raw["policy"]:
            name = row["Rule ID"] or ""
            if not name.startswith("WATCH/") or not row.get("Watch Enabled"):
                continue
            if row["Enabled"] or name in sections:
                raise ValueError("Overlapping policy")
            sections[name] = json.loads(row["Condition"])
        self.values = sections["WATCH/config"]
        self.topics = {k.split("/",2)[2]: v for k, v in sections.items() if k.startswith("WATCH/topic/")}
        self.patterns = {k.split("/",2)[2]: v for k, v in sections.items() if k.startswith("WATCH/term/")}
        c = self.values
        weights = c["weights"]
        if (set(weights) != set(DIMENSIONS) or any(type(w) not in (int, float) or w < 0 for w in weights.values())
                or sum(weights.values()) != 100 or not 0 <= c["cutoff"] <= 100
                or not 0 <= c["explore_percent"] <= 100 or set(c["order"]) != set(TIERS)
                or len(c["order"]) != 4 or set(c["days"]) != set(TIERS)
                or any(type(n) is not int or n < 1 for n in [*c["days"].values(), c["batch"], c["shortlist"]])
                or not c["stages"] or not c["material"] or not c["evidence"]):
            raise ValueError("Invalid watch settings")
        for key, values in self.patterns.items():
            if not isinstance(values, list) or not all(isinstance(x, str) and x.strip() for x in values):
                raise ValueError("Invalid watch terms")
        if (set(c["stage_order"]) != set(c["stages"]) or c["followup_route"] not in TIERS
                or set(c["importance_order"]) != set(c["importance"])
                or not set(c["firm_stages"]) <= set(c["stages"])):
            raise ValueError("Invalid state mapping")
        tags = {r["TagName"] for r in raw["rules"] if r.get("TagName")}
        used = [*c["material"], *c["evidence"], *c["early"], *c.get("signal_context", []),
                *c.get("quiet", []), *c["exclude"], *c["stages"].values(),
                *c["importance"].values()]
        for topic in self.topics.values():
            if not topic or not all(isinstance(group, list) and group for group in topic):
                raise ValueError("Empty condition")
            used.extend(tag for group in topic for tag in group)
        if set(used) - self.patterns.keys() - tags:
            raise ValueError("Unknown tag")
        self.people, self.paused = {}, set()
        ids = {}
        for row in raw["entities"]:
            key = entity_id(row)
            if not row["Name"] or key in self.people or row.get("Watch") not in (*TIERS, None, "", "Stop"):
                raise ValueError("Invalid entity")
            self.people[key] = row
            ids[row["id"]] = key
            if row.get("Watch") == "Stop" or (row["Status"] != c["active"]
                                               and (row["Status"] or not row.get("Watch"))):
                self.paused.add(key)
        self.index = EntityIndex({k: terms(x) for k, x in self.people.items()})
        self.conflicts = {s: sorted(v) for s, v in self.index.by_alias.items() if len(v) > 1}
        self.links = []
        for k, x in self.people.items():
            for rel in ("Parent", "JV Partners", "Affiliates", "Sites", "Brands"):
                for uid in x.get(rel, []):
                    if uid not in ids or ids[uid] == k:
                        raise ValueError("Invalid related entity")
                    self.links.append((k, ids[uid], rel, x.get("Checked"), x.get("Evidence")))
        self.targets = [t for t in raw["targets"] if t["Enabled"]]
        self.feeds = [t for t in raw["targets"] if t.get("Watch Feed") and t.get("Kind") == "rss"]
        if any(t["Enabled"] for t in self.feeds):
            raise ValueError("Watch feeds cannot share legacy delivery")
        self.rules = [r for r in raw["rules"] if r["Enabled"] and r["TagName"]]
        for r in self.rules:
            if r.get("MatchField") not in ("title", "body", "both", None, "") or not math.isfinite(r["Weight"] or 0):
                raise ValueError("Invalid rule")

    def plan(self):
        """Search proposals, never silently enable a paid search or merge two entities."""
        present = {normalize(q) for t in self.raw["targets"] for q in (t.get("Query") or "").splitlines()}
        for k, row in self.people.items():
            if k in self.paused or not row.get("Watch"):
                continue
            for q in terms(row):
                key = normalize(q)
                if key not in present and key not in self.conflicts:
                    present.add(key)
                    yield {"entity": k, "query": q, "enabled": False, "origin": row["id"]}


def refresh(db, load, stamp=None):
    """Cache snapshots atomically. A failed refresh only permits diagnostic replay."""
    stamp = time.time() if stamp is None else stamp
    db.executescript("""
      CREATE TABLE IF NOT EXISTS snapshots(id TEXT PRIMARY KEY, value TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS refreshes(seq INTEGER PRIMARY KEY, checked REAL, version TEXT,
                                        state TEXT, error TEXT);
    """)
    try:
        cfg = Settings(load())
        last_ok = db.execute("SELECT value FROM refreshes JOIN snapshots ON version=id WHERE state='fresh' ORDER BY seq DESC LIMIT 1").fetchone()
        if last_ok and any(v and not cfg.raw.get(k) for k,v in json.loads(last_ok[0]).items() if k in TABLES):
            raise ValueError("Empty master response")
    except Exception as exc:
        last = db.execute("""SELECT version,checked,value FROM refreshes JOIN snapshots
                           ON version=id WHERE state='fresh' ORDER BY seq DESC LIMIT 1""").fetchone()
        db.execute("INSERT INTO refreshes VALUES(NULL,?,?,?,?)",
                   (stamp, last[0] if last else None, "cached" if last else "failed", type(exc).__name__))
        if not last:
            raise
        cfg = Settings(json.loads(last[2]))
        if cfg.version != last[0]:
            raise ValueError("Corrupt cache")
        return cfg, True, last[1]
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute("INSERT OR IGNORE INTO snapshots VALUES(?,?)", (cfg.version, encode(cfg.raw)))
        db.execute("INSERT INTO refreshes VALUES(NULL,?,?,'fresh','')", (stamp, cfg.version))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    return cfg, False, stamp


def previous(db, version):
    """A rollback preview must be re-approved in Notion before it can be activated."""
    row = db.execute("SELECT value FROM snapshots WHERE id=?", (version,)).fetchone()
    cfg = Settings(json.loads(row[0]))
    if cfg.version != version:
        raise ValueError("Invalid rollback snapshot")
    return cfg
