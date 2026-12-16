"""Local durable inbox. One designated Windows account, never a CI runner."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import time

VERSION = "inbox-1"
LIMIT = 3


def clean(value):
    return str(value).replace("-", "").casefold()


def authorize(config, db, host):
    if (not host or config.get("host", "").casefold() != host.casefold()
            or not db or clean(config.get("database")) != clean(db)
            or os.getenv("GITHUB_ACTIONS") or os.getenv("CI")):
        raise RuntimeError("Not the designated Intelligence writer")


@contextlib.contextmanager
def exclusive(root):
    """Process death releases this OS lock; the file itself is not a lease."""
    with (root / "writer.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError("Writer already running") from exc
        yield


@contextlib.contextmanager
def writer(db):
    if os.name != "nt":
        raise RuntimeError("Windows writer required")
    root = Path(os.environ["LOCALAPPDATA"]) / "CompanyIntelligence"
    config = json.loads((root / "writer.json").read_text(encoding="utf-8-sig"))
    authorize(config, db, socket.gethostname())
    with exclusive(root):
        # A review simulation may never consume the live writer's pending claims.
        name = "review.db" if str(config.get("mode")).strip().upper() == "REVIEW" else "queue.db"
        with contextlib.closing(Inbox(root / name)) as queue:
            queue.config, queue.root = config, root
            queue.recover()
            yield queue


class Inbox:
    def __init__(self, path, clock=time.time):
        self.clock = clock
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            PRAGMA synchronous=FULL;
            CREATE TABLE IF NOT EXISTS inbox(
              article TEXT PRIMARY KEY, source TEXT NOT NULL, project TEXT DEFAULT '',
              event TEXT DEFAULT '', detected REAL, reason TEXT DEFAULT '', state TEXT,
              attempts INTEGER DEFAULT 0, due REAL, error TEXT DEFAULT '', processed REAL,
              version TEXT, payload TEXT, intent TEXT DEFAULT '', body_hash TEXT DEFAULT '');
            CREATE INDEX IF NOT EXISTS schedule ON inbox(state,due);
            CREATE TABLE IF NOT EXISTS fact_sources(
              fact TEXT, article TEXT, event TEXT, PRIMARY KEY(fact,article,event));
            CREATE TABLE IF NOT EXISTS reviews(
              event TEXT PRIMARY KEY, article TEXT, project TEXT, verdict TEXT,
              reason TEXT, evidence TEXT, reviewed REAL, version TEXT);
        """)

    def close(self):
        self.db.close()

    def add(self, article, source, payload=None, project="", event="", reason="intake"):
        key = clean(article)
        body = (payload or {}).get("body", "")
        digest = hashlib.sha256(body.encode()).hexdigest() if body else ""
        self.db.execute("""INSERT INTO inbox
            (article,source,project,event,detected,reason,state,due,version,payload,body_hash)
            VALUES(?,?,?,?,?,?,'ready',?,?,?,?)
            ON CONFLICT(article) DO UPDATE SET payload=excluded.payload,body_hash=excluded.body_hash
            WHERE inbox.state IN ('ready','retry') AND excluded.payload IS NOT NULL""",
            (key, source, project, event, self.clock(), reason, self.clock(), VERSION,
             json.dumps(payload, ensure_ascii=False) if payload else None, digest))

    def get(self, article):
        return self.db.execute("SELECT * FROM inbox WHERE article=?", (clean(article),)).fetchone()

    def due(self, count):
        return self.db.execute("""SELECT * FROM inbox WHERE state IN ('ready','retry')
            AND due<=? ORDER BY detected,rowid LIMIT ?""", (self.clock(), count)).fetchall()

    def claim(self, article):
        return self.db.execute("""UPDATE inbox SET state='running', attempts=attempts+1,
            processed=? WHERE article=? AND state IN ('ready','retry') AND due<=?""",
            (self.clock(), clean(article), self.clock())).rowcount == 1

    def set(self, article, state, reason, error=""):
        row = self.get(article)
        if not row:
            raise KeyError("Article missing from inbox")
        due = None
        if state == "retry":
            if row["attempts"] >= LIMIT:
                state = "technical_error"
            else:
                due = self.clock() + 900 * 2 ** row["attempts"]
        self.db.execute("""UPDATE inbox SET state=?, reason=?, processed=?, due=?, error=?,
            payload=CASE WHEN ?='done' THEN NULL ELSE payload END WHERE article=?""",
            (state, reason, self.clock(), due, error, state, clean(article)))

    def intent(self, refs, key, props):
        # Durable before any request. Never re-POST a create after a timeout.
        for ref in refs:
            if self.get(ref["page_id"])["state"] != "running":
                raise RuntimeError("Unclaimed article")
            self.db.execute("""UPDATE inbox SET state='uncertain',project=?,intent=?
                WHERE article=?""", (key, json.dumps(props), clean(ref["page_id"])))

    def marker_failure(self, article):
        self.db.execute("UPDATE inbox SET attempts=attempts+1 WHERE article=?", (clean(article),))
        self.set(article, "technical_error" if self.get(article)["attempts"] >= LIMIT else "ack",
                 "marker_failure")

    def recover(self):
        for row in self.db.execute("SELECT article FROM inbox WHERE state='running'").fetchall():
            self.set(row["article"], "retry", "interrupted", "process_exit")

    def review(self, event, article, project, verdict, reason, evidence):
        self.db.execute("INSERT OR REPLACE INTO reviews VALUES(?,?,?,?,?,?,?,?)",
                        (event, clean(article), project, verdict, reason, evidence, self.clock(), VERSION))

    def record_fact(self, fact, article, event):
        if not fact:
            raise ValueError("Cannot group an incomplete identity")
        self.db.execute("INSERT OR IGNORE INTO fact_sources VALUES(?,?,?)", (fact, clean(article), event))

    def groups(self):
        return self.db.execute("""SELECT fact, count(distinct article) AS sources
            FROM fact_sources GROUP BY fact ORDER BY fact""").fetchall()

    def snapshot(self, path):
        with contextlib.closing(sqlite3.connect(path)) as copy:
            self.db.backup(copy)
