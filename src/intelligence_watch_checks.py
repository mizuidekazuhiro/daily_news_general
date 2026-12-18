"""Scheduled post-trial review, limited to an explicitly screened manifest."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3

from src.intelligence_budget import ledger_path, FOLLOW_ON, follow_on_guard
from src.intelligence_queue import exclusive
from src.intelligence_watch_trial import review, validate, literal_pair


def run(folder, now):
    with closing(sqlite3.connect(ledger_path().as_uri()+"?mode=ro", uri=True)) as db:
        start, end = db.execute("SELECT start,end FROM follow_on WHERE id=1").fetchone()
        if now.timestamp() < start or now.timestamp() >= end:
            return "outside-window"
        follow_on_guard(db, now, 0)
        jobs = db.execute("SELECT digest,title FROM screened_next ORDER BY slot,digest").fetchall()
        done = {x[0] for x in db.execute("SELECT digest FROM check_results")}
    count = 0
    for key, title in jobs:
        if key in done:
            continue
        if hashlib.sha256(title.encode()).hexdigest() != key:
            raise ValueError("Input changed")
        answer = review(title, {key}, category=FOLLOW_ON)
        issues = validate(title, answer)
        pair = literal_pair(title, answer)
        with closing(sqlite3.connect(ledger_path().as_uri()+"?mode=rw", uri=True)) as db:
            db.execute("INSERT OR IGNORE INTO check_results VALUES (?,?,?,?)",
                       (key,now.isoformat(),json.dumps(issues),json.dumps(pair)))
            db.commit()
        count += 1
        if count == 10:
            break
    return count


def main():
    folder = Path(os.environ["LOCALAPPDATA"])/"CompanyIntelligence"/"watch"/"checks"
    now = datetime.now(timezone(timedelta(hours=9)))
    with exclusive(folder):
        record = dict(time=now.isoformat(),ok=False)
        try:
            record.update(processed=run(folder,now),ok=True)
        except Exception as exc:
            record["error"] = type(exc).__name__
        with (folder/"runs.jsonl").open("a",encoding="utf8") as fh:
            fh.write(json.dumps(record)+"\n")
        return 0 if record["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
