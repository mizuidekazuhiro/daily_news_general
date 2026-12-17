"""One local validation grant. Integer nanodollars, no date/directory rollover."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
from datetime import datetime, timedelta, timezone

MODEL = "gpt-5.4-mini"
LIMIT = 5_000_000_000
PHASE_LIMIT = 1_000_000_000
TRIAL = "phase6-daily"
FOLLOW_ON = "phase6-follow-on"


def follow_on_guard(db, now, maximum):
    start, end, ceiling = db.execute("SELECT start,end,ceiling FROM follow_on WHERE id=1").fetchone()
    trial_end = db.execute("SELECT end FROM trial WHERE id=1").fetchone()[0]
    if not trial_end <= start <= now.timestamp() < end or end-start > 14*86400:
        raise RuntimeError("Closed")
    if db.execute("SELECT count(*) FROM trial_results").fetchone()[0] != 20:
        raise RuntimeError("Initial trial incomplete")
    midnight = now.replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
    if db.execute("SELECT count(*) FROM calls WHERE category IN (?,?) AND started>=?",
                  (TRIAL, FOLLOW_ON, midnight)).fetchone()[0] >= 10:
        raise RuntimeError("Daily limit")
    spent = db.execute("SELECT coalesce(sum(liability),0) FROM calls WHERE category=?",
                       (FOLLOW_ON,)).fetchone()[0]
    if spent+maximum > min(ceiling, 290_000_000):
        raise RuntimeError("Review cap")


def charge(usage):
    count, cached, output = (usage["input_tokens"], usage.get("input_tokens_details", {}).get("cached_tokens", 0),
                             usage["output_tokens"])
    if any(type(n) is not int or n < 0 for n in (count, cached, output)) or cached > count:
        raise ValueError("Invalid usage")
    return (count-cached)*750 + cached*75 + output*4500


def ledger_path():
    # Fixed per account and validation campaign. Never derived from argv or cwd.
    return Path(os.environ["LOCALAPPDATA"]) / "CompanyIntelligenceValidation" / "grant-20261217.sqlite"


class Budget:
    def __init__(self, path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS calls(
              id TEXT PRIMARY KEY, category TEXT, reserved INTEGER, liability INTEGER, usage TEXT,
              status TEXT, started REAL, elapsed REAL, response TEXT)""")

    def connect(self):
        return sqlite3.connect(self.path, timeout=30, isolation_level=None)

    def reserve(self, key, category, maximum):
        if type(maximum) is not int or maximum < 1:
            raise ValueError("Invalid reservation")
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("SELECT status,response FROM calls WHERE id=?", (key,)).fetchone()
            if old:
                if old[0] != "ok":
                    raise RuntimeError("Prior result uncertain; automatic retry denied")
                return json.loads(old[1])
            if db.execute("SELECT coalesce(sum(liability),0) FROM calls").fetchone()[0]+maximum > LIMIT:
                raise RuntimeError("Campaign limit")
            if category == "phase14-comparison":
                from src.intelligence_watch_comparison import check_reservation
                check_reservation(db, datetime.now(timezone(timedelta(hours=9))), maximum)
            if category.startswith("phase6-"):
                now = datetime.now(timezone(timedelta(hours=9)))
                total, uncertain = db.execute("""SELECT coalesce(sum(liability),0),
                   count(*) FILTER(WHERE status!='ok' OR usage='null') FROM calls
                   WHERE category LIKE 'phase6-%'""").fetchone()
                if uncertain or total+maximum > PHASE_LIMIT:
                    raise RuntimeError("Validation paused")
                if category == "phase6-body8":
                    # One-off evaluation only. Leave the scheduled trials' reservations intact.
                    if not (20261217 <= int(now.strftime("%Y%m%d")) <= 20261220):
                        raise RuntimeError("Evaluation closed")
                    midnight=now.replace(hour=0,minute=0,second=0,microsecond=0)
                    for start,limit in ((midnight,40_000_000),(midnight.replace(day=1),80_000_000)):
                        used=db.execute("SELECT coalesce(sum(liability),0) FROM calls WHERE category=? AND started>=?",
                                        (category,start.timestamp())).fetchone()[0]
                        if used+maximum>limit:
                            raise RuntimeError("Evaluation budget")
                if category == FOLLOW_ON:
                    follow_on_guard(db, now, maximum)
                if category == TRIAL:
                    start,end = db.execute("SELECT start,end FROM trial WHERE id=1").fetchone()
                    midnight = now.replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
                    if not start <= now.timestamp() < end or end-start>14*86400:
                        raise RuntimeError("Trial closed")
                    if db.execute("SELECT count(*) FROM calls WHERE category=? AND started>=?",
                                  (category,midnight)).fetchone()[0]>=10:
                        raise RuntimeError("Daily limit")
            db.execute("INSERT INTO calls VALUES(?,?,?,?,NULL,'reserved',?,NULL,NULL)",
                       (key, category, maximum, maximum, time.time()))
            db.commit()

    def finish(self, key, usage, status, result=None):
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT reserved,started FROM calls WHERE id=? AND status='reserved'", (key,)).fetchone()
            if not row:
                raise RuntimeError("No open reservation")
            try:
                cost = charge(usage)
                if cost == 0:
                    raise ValueError("Missing usage")
            except (ValueError, TypeError, KeyError, AttributeError):
                cost, usage = row[0], None
            db.execute("""UPDATE calls SET liability=?,usage=?,status=?,response=?,elapsed=? WHERE id=?""",
                       (cost, json.dumps(usage), status, json.dumps(result, ensure_ascii=False),
                        time.time()-row[1], key))
            db.commit()
            if cost > row[0]:
                raise RuntimeError("Reservation mismatch")


def call(category, prompt, schema, output_limit=480, *, cap=LIMIT):
    """Only for pre-screened input. No tool calls, redirects or transport retries."""
    import requests
    from jsonschema import validate
    if not 1 <= output_limit <= 1500:
        raise ValueError("Invalid output bound")
    body = dict(model=MODEL, store=False, input=prompt, max_output_tokens=output_limit,
                reasoning={"effort":"none"}, service_tier="default",
                text={"format":{"type":"json_schema","name":"decision","strict":True,"schema":schema}})
    encoded = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if len(encoded)>18000:
        raise ValueError("Oversize prompt")
    key = hashlib.sha256(encoded).hexdigest()
    # One input token per UTF-8 byte plus framing allowance. No tools or files.
    path = ledger_path()
    if (category.startswith("phase6-") or category == "phase14-comparison") and not path.is_file():
        raise RuntimeError("Missing grant")
    budget = Budget(path)
    maximum = (len(encoded)+4096)*750+output_limit*4500
    if maximum > cap:
        raise ValueError("Per-attempt limit")
    cached = budget.reserve(key, category, maximum)
    if cached is not None:
        return cached
    usage = None
    status = "transport"
    try:
        response = requests.post("https://api.openai.com/v1/responses", data=encoded,
                                 headers={"Authorization":"Bearer "+os.environ["OPENAI_API_KEY"],
                                          "Content-Type":"application/json"},
                                 timeout=(10,75), allow_redirects=False)
        status = "http_" + str(response.status_code)
        if response.status_code != 200:
            raise ValueError(status)
        status = "invalid"
        data = response.json()
        if not data.get("model", "").startswith(MODEL) or data.get("service_tier") not in ("default",None):
            raise ValueError("Unexpected service tier")
        usage = data.get("usage")
        if data.get("status") != "completed":
            status = "incomplete"
            raise ValueError(status)
        output = json.loads(next(part["text"] for msg in data["output"] for part in msg.get("content", [])
                                 if part.get("type")=="output_text"))
        validate(output, schema)
    except Exception:
        budget.finish(key, usage, status)
        raise RuntimeError(status) from None
    budget.finish(key, usage, "ok", output)
    return output
