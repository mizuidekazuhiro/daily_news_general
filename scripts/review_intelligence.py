"""Replay sanitized case JSON. No Notion, status updates or mail."""
import argparse
import contextlib
from datetime import datetime, timezone
import json
from pathlib import Path

from src.intelligence_queue import Inbox, exclusive
from src.intelligence_review import ai_review, assess, digest

RESERVE = 12000  # micro USD, per attempt


def replay(queue, cases, *, cap=0, client=None):
    db = queue.db
    db.execute("""CREATE TABLE IF NOT EXISTS opinions(
        hash TEXT PRIMARY KEY, month TEXT, reserved INTEGER, response TEXT)""")
    month = datetime.now(timezone.utc).strftime("%Y-%m")
    for item in cases:
        event, article, case = item["event"], item["article"], item["case"]
        result = assess(case)
        opinion = None
        if result[1] in ("check_link", "verify_novelty", "material_change", "identity_conflict"):
            prompt = {k: case.get(k) for k in ("body", "fact", "entities", "projects", "history", "kind", "when")}
            key = digest("review-v1", prompt)
            hit = db.execute("SELECT response FROM opinions WHERE hash=?", (key,)).fetchone()
            spent = db.execute("SELECT coalesce(sum(reserved),0) FROM opinions WHERE month=?", (month,)).fetchone()[0]
            if hit and hit[0]:
                opinion = json.loads(hit[0])
            elif hit:
                result = "TECHNICAL_ERROR", "check_previous_call"
            elif client and spent + RESERVE <= cap:
                # Reserve before issuing the request, even across process death.
                db.execute("INSERT INTO opinions VALUES(?,?,?,NULL)", (key, month, RESERVE))
                try:
                    opinion = ai_review(client, prompt, budget_microusd=RESERVE)
                    db.execute("UPDATE opinions SET response=? WHERE hash=?", (json.dumps(opinion), key))
                except Exception as exc:
                    result = "TECHNICAL_ERROR", type(exc).__name__
            if opinion is not None:
                result = assess(case, opinion)
        queue.review(event, article, "|".join(case["projects"]), *result, digest(case["body"]))
        yield event, *result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("cases", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--monthly-microusd", type=int, default=0)
    args = parser.parse_args()
    client = None
    if args.monthly_microusd:
        client = True  # Opt in. All transport uses the shared validation ledger.
    args.directory.mkdir(exist_ok=True, parents=True)
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    with exclusive(args.directory), contextlib.closing(Inbox(args.directory / "replay.db")) as queue:
        for result in replay(queue, cases, cap=args.monthly_microusd, client=client):
            print(json.dumps(result))


if __name__ == "__main__":
    main()
