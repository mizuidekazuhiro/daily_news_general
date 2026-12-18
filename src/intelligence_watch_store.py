"""Private companion journal. The owner alone may mark source pages processed."""
from collections import defaultdict
from contextlib import contextmanager
from datetime import date
import json
from src.intelligence_identity import normalize
from src.intelligence_watch_settings import TIERS, encode, key_for


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


class Journal:
    def __init__(self, inbox):
        self.q, self.db = inbox, inbox.db
        self.db.executescript("""
          CREATE TABLE IF NOT EXISTS screening(
            id TEXT PRIMARY KEY, article TEXT, input TEXT, version TEXT, run_day TEXT,
            result TEXT, reviewed REAL);
          CREATE INDEX IF NOT EXISTS article_records ON screening(article,reviewed);
          CREATE INDEX IF NOT EXISTS content_records ON screening(input);
          CREATE TABLE IF NOT EXISTS work(
            id TEXT PRIMARY KEY, lane TEXT, priority INTEGER, created REAL);
          CREATE TABLE IF NOT EXISTS cursor_state(k TEXT PRIMARY KEY,v TEXT);
          CREATE TABLE IF NOT EXISTS evidence(input TEXT,article TEXT,source TEXT,
            PRIMARY KEY(input,article));
          CREATE TABLE IF NOT EXISTS transitions(
            seq INTEGER PRIMARY KEY,project TEXT,prior TEXT,tier TEXT,route TEXT,reason TEXT,
            sources TEXT,at REAL,version TEXT,manual INTEGER);
          CREATE TABLE IF NOT EXISTS fact_log(
            id TEXT PRIMARY KEY,project TEXT,occurred TEXT,stage TEXT,level TEXT,
            payload TEXT,recorded REAL);
          CREATE TABLE IF NOT EXISTS citations(
            fact TEXT,article TEXT,PRIMARY KEY(fact,article));
          CREATE TABLE IF NOT EXISTS status_log(
            source TEXT, checked REAL, succeeded INTEGER, count INTEGER, details TEXT);
          CREATE TABLE IF NOT EXISTS opinions_watch(
            input TEXT PRIMARY KEY,answer TEXT,checked REAL);
        """)

    def record(self, article, result):
        # Publication date prevents a reprint on another date erasing a later observation.
        body = normalize(article["text"])
        content = key_for([body or article["id"], normalize(article["title"]), article["published"]])
        identity = key_for([article["id"], content, result["version"], result])
        now = self.q.clock()
        with transaction(self.db):
            self.db.execute("INSERT OR IGNORE INTO evidence VALUES(?,?,?)",
                            (content, article["id"], article["source"]))
            last = self.db.execute("SELECT id,result,input FROM screening WHERE article=? ORDER BY rowid DESC LIMIT 1",
                                   (article["id"],)).fetchone()
            if last:
                identity = last[0] if (last[1] == encode(result) and last[2] == content) else key_for([identity, last[0]])
            self.db.execute("INSERT OR IGNORE INTO screening VALUES(?,?,?,?,?,?,?)",
                            (identity, article["id"], content, result["version"], result["as_of"], encode(result), now))
            # A stopped source must not survive in an earlier batch.
            self.db.execute("""DELETE FROM work WHERE id IN
               (SELECT input FROM screening WHERE article=? AND input<>?)
               AND NOT EXISTS(SELECT 1 FROM evidence e WHERE e.input=work.id AND e.article<>?)""",
                            (article["id"], content, article["id"]))
            if result["decision"] in {"outside", "mention", "suppressed", "check_identity"} or not result["primary"]:
                self.db.execute("DELETE FROM work WHERE id=?", (content,))
                if self.q.get(content) and self.q.get(content)["state"] in ("ready", "retry"):
                    self.q.set(content, "screened", result["decision"])
                return content
            prior = self.q.get(content)
            if prior and prior["state"] == "review" and last and last[2] == content:
                old = json.loads(last[1])
                if any(old.get(k) != result.get(k) for k in ("version", "paths", "links", "decision", "candidates")):
                    self.db.execute("UPDATE inbox SET state='ready',attempts=0,due=? WHERE article=?", (now, content))
            if prior and prior["state"] == "screened":
                self.db.execute("UPDATE inbox SET state='ready',due=? WHERE article=?", (now, content))
            self.q.add(content, article["source"], dict(article, body=article["text"]), reason=result["decision"])
            if self.q.get(content)["state"] in ("ready", "retry"):
                self.db.execute("""INSERT INTO work VALUES(?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET lane=excluded.lane,priority=excluded.priority""",
                    (content, result["primary"], int(bool(result["links"])), now))
        return content

    def take(self, settings):
        # Round robin cursor is durable even if the allowance is one item a day.
        c = settings.values
        chosen = []
        with transaction(self.db):
            row = self.db.execute("SELECT v FROM cursor_state WHERE k='lane'").fetchone()
            idx, missed = int(row[0]) if row else 0, 0
            while len(chosen) < c["batch"] and missed < len(TIERS):
                lane = c["order"][idx]
                idx = (idx + 1) % len(TIERS)
                job = self.db.execute("""SELECT w.id FROM work w JOIN inbox i ON w.id=i.article
                    WHERE w.lane=? AND i.state IN ('ready','retry') AND i.due<=?
                    AND (SELECT version FROM screening WHERE input=w.id ORDER BY rowid DESC LIMIT 1)=?
                    ORDER BY w.priority DESC,w.created,w.rowid LIMIT 1""",
                    (lane, self.q.clock(), settings.version)).fetchone()
                if not job:
                    missed += 1
                    continue
                if not self.q.claim(job[0]):
                    raise RuntimeError("Claim lost")
                chosen.append(job[0])
                missed = 0
            self.db.execute("INSERT OR REPLACE INTO cursor_state VALUES('lane',?)", (str(idx),))
        return chosen

    def complete(self, item, worker):
        row = self.q.get(item)
        if row["state"] != "running":
            raise RuntimeError("Unclaimed input")
        try:
            prior = self.db.execute("SELECT answer FROM opinions_watch WHERE input=?", (item,)).fetchone()
            if prior:
                answer = json.loads(prior[0])
                if answer.get("status") == "proposal":
                    # Re-evaluate current rules without re-billing the same evidence.
                    result = self.db.execute("SELECT result FROM screening WHERE input=? ORDER BY rowid DESC LIMIT 1",
                                             (item,)).fetchone()
                    answer = dict(answer, decision=json.loads(result[0]), reused=True)
            else:
                answer = worker(json.loads(row["payload"]))
            if not isinstance(answer, dict) or not answer:
                raise ValueError("Empty review")
            with transaction(self.db):
                self.db.execute("INSERT OR REPLACE INTO opinions_watch VALUES(?,?,?)",
                                (item, encode(answer), self.q.clock()))
                self.q.set(item, "review", "proposal_only")
                self.db.execute("DELETE FROM work WHERE id=?", (item,))
            return answer
        except Exception as exc:
            self.q.set(item, "retry", "worker_failure", type(exc).__name__)
            raise

    def move(self, project, tier, reason, sources, version, *, approved=False, validated=False, route=None):
        if not sources or not reason or not project or tier not in TIERS:
            raise ValueError("Evidence and tier required")
        with transaction(self.db):
            row = self.db.execute("SELECT tier,manual FROM transitions WHERE project=? ORDER BY seq DESC LIMIT 1",
                                  (project,)).fetchone()
            previous = row[0] if row else None
            if previous == tier:
                return False
            if not approved and ("T1" in (tier, previous) or not validated or row and row[1]):
                return False
            self.db.execute("INSERT INTO transitions VALUES(NULL,?,?,?,?,?,?,?,?,?)",
                            (project, previous, tier, route or tier, reason, encode(sources),
                             self.q.clock(), version, int(approved)))
        return True

    def undo(self, project, *, approved):
        row = self.db.execute("SELECT * FROM transitions WHERE project=? ORDER BY seq DESC LIMIT 1",
                              (project,)).fetchone()
        if not approved or not row or not row["prior"]:
            raise ValueError("No approved prior tier")
        return self.move(project, row["prior"], "restore", json.loads(row["sources"]),
                         row["version"], approved=True)

    def fact(self, event, sources):
        # The project key must be supplied by a resolved project, never by company matching alone.
        if not all(event.get(k) for k in ("project", "occurred", "stage", "level", "fact_id")) or not sources:
            raise ValueError("Unresolved fact")
        date.fromisoformat(event["occurred"])
        fid = key_for([event["project"], event["fact_id"]])
        with transaction(self.db):
            prior = self.db.execute("SELECT payload FROM fact_log WHERE id=?", (fid,)).fetchone()
            if prior and prior[0] != encode(event):
                raise ValueError("Conflicting evidence")
            self.db.execute("INSERT OR IGNORE INTO fact_log VALUES(?,?,?,?,?,?,?)",
                            (fid, event["project"], event["occurred"], event["stage"],
                             event["level"], encode(event), self.q.clock()))
            self.db.executemany("INSERT OR IGNORE INTO citations VALUES(?,?)", [(fid, s) for s in sources])
        return fid

    def feed(self, start, end):
        for row in self.db.execute("SELECT * FROM fact_log WHERE occurred BETWEEN ? AND ? ORDER BY occurred,id",
                                   (start, end)):
            event = json.loads(row["payload"])
            event["sources"] = [r[0] for r in self.db.execute(
                "SELECT article FROM citations WHERE fact=? ORDER BY article", (row["id"],))]
            event["recorded"] = row["recorded"]
            event["id"] = row["id"]
            yield event


def capacity(events, eligible_stages):
    """One latest event per asset, with unlike stages and products kept apart."""
    latest = {}
    for item in events:
        if (item.get("early") or item.get("status") != "Committed" or not item.get("sources")
                or item.get("level") != "confirmed_fact"):
            continue
        k = item["project"]
        if k in latest and latest[k]["occurred"] == item["occurred"] and latest[k] != item:
            raise ValueError("Same-day competing updates")
        if k not in latest or latest[k]["occurred"] < item["occurred"]:
            latest[k] = item
    totals = defaultdict(int)
    for item in latest.values():
        cap = item.get("capacity")
        if not cap or item["stage"] not in eligible_stages or not cap.get("verified"):
            continue
        if cap["after"] - cap["before"] != cap["net"] or cap["source"] not in item["sources"]:
            raise ValueError("Capacity basis mismatch")
        totals[tuple(item[k] for k in ("country", "product", "process", "stage", "startup", "unit"))] += cap["net"]
    return dict(totals)
