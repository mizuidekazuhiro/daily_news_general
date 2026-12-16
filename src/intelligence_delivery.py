"""A single authority per run. Journal decisions before Notion; publish after readback."""
from __future__ import annotations

from datetime import date, datetime, timezone, timedelta
import json
from pathlib import Path
import re

from src.intelligence_queue import clean
from src.intelligence_review import digest, normal, numbers

JST = timezone(timedelta(hours=9))
MODES = {"LEGACY", "SHADOW", "REVIEW", "LIMITED_AUTO", "LIVE"}


def mode(config):
    # A steel collector's INTELLIGENCE_V2_MODE never grants this process authority.
    value = str(config.get("mode", "LEGACY")).strip().upper()
    if value == "OFF":
        return "LEGACY"
    if value not in MODES:
        raise ValueError("Unknown Intelligence writer mode")
    return value


def risk(operation, existing):
    text = normal(" ".join(str(operation.get(k) or "") for k in
                           ("event_type", "latest_event_type", "key_facts", "what_changed", "insight")))
    if re.search(r"transaction|cancel|withdraw|merger|acqui|joint venture|\bjv\b|m&a|"
                 r"合弁|出資|中止|撤回|売却|買収|分割|統合|訂正|矛盾|子会社|親会社", text):
        return 3
    if (existing and operation["action"] == "update" and not operation.get("what_changed")
            and normal(operation["key_facts"]) == normal(existing.key_facts)
            and operation.get("latest_event_type") == existing.stage
            and operation.get("latest_fact_level") == existing.fact):
        return 1
    return 2


def gate(config, operation, existing, articles):
    policy = mode(config)
    if policy in {"LEGACY", "SHADOW"}:
        return ""  # Existing safety/policy checks are still mandatory.
    if policy == "REVIEW":
        return "review_only"
    level = risk(operation, existing)
    if level == 3:
        return "material_change"
    if not articles or any(not a.body or not a.title for a in articles):
        return "missing_evidence"
    if existing and operation["action"] == "create":
        return "conflicting_create"
    if not existing and operation["action"] != "create":
        return "no_unique_match"
    # A reviewed release manifest, not an LLM score, enables a category.
    category = "confirmation" if level == 1 else operation.get("latest_event_type")
    qualification = config.get("qualified", {}).get(category, {})
    if not (qualification.get("independent") is True and qualification.get("errors") == 0
            and qualification.get("sample_size", 0) >= 299 and qualification.get("version") == "delivery-1"):
        return "precision_gate"
    if level == 2 and policy != "LIVE":
        return "outside_limited_scope"
    key = operation["insight_key"]
    # Only explicitly mapped identities and independent evidence, never a company alone.
    identity = config.get("identities", {}).get(key, {})
    if (not identity.get("entity") or not identity.get("asset")
            or normal(identity["entity"]) == normal(identity["asset"])
            or (existing and clean(identity.get("page", "")) != clean(existing.page_id))
            or (not existing and identity.get("verified_new") is not True)):
        return "identity_unverified"
    facts = normal(operation["key_facts"])
    day = operation.get("event_date")
    if not facts or not day or (existing and day < existing.last_updated):
        return "chronology"
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return "invalid_date"
    if operation.get("latest_fact_level") != "confirmed_fact":
        return "unconfirmed"
    for a in articles:
        body = normal(a.body)
        if re.search(r"\bacquir(?:es?|ed|ing)|\bacquisition|joint venture|\bjv\b|"
                     r"買収|出資|合弁|売却|統合|分割|訂正|親会社|子会社|\bcancel|\bwithdraw", body):
            return "material_change"
        if (day > a.published_at[:10] or day not in body or facts not in body
                or not all(normal(identity[k]) in body for k in ("entity", "asset"))
                or not numbers(operation.get("what_changed", "")) <= numbers(body)
                or re.search(r"rumou?r|unconfirmed|撤回|報道によると|検討中|否定|中止", body)):
            return "evidence_mismatch"
    return ""


def initialize(queue):
    queue.db.executescript("""
      CREATE TABLE IF NOT EXISTS delivery(
        id TEXT PRIMARY KEY, project TEXT, status TEXT, op TEXT, changed TEXT, run_mode TEXT,
        decided REAL, published REAL, page TEXT);
      CREATE TABLE IF NOT EXISTS runs(
        started REAL PRIMARY KEY, finished REAL, mode TEXT, state TEXT, measures TEXT);
      CREATE TABLE IF NOT EXISTS discovery(source TEXT PRIMARY KEY, day TEXT);
    """)


def begin(queue, operation, policy, expected, hook=lambda _: None):
    """Freeze a decision and all source claims atomically before a network call."""
    refs = sorted(clean(a["page_id"]) for a in operation["article_refs"])
    key = operation["insight_key"]
    changed = expected.get("Last Updated", {}).get("date", {}).get("start")
    event = digest(key, sorted(refs), operation.get("latest_event_type"),
                   operation.get("event_date"), normal(operation["key_facts"]))
    db = queue.db
    db.execute("BEGIN IMMEDIATE")
    try:
        if not refs or any(queue.get(i)["state"] != "running" for i in refs):
            raise RuntimeError("Invalid article claims")
        db.execute("INSERT INTO delivery VALUES(?,?,'decided',?,?,?,?,NULL,NULL)",
                   (event, key, json.dumps(operation, ensure_ascii=False), changed, policy, queue.clock()))
        queue.intent(operation["article_refs"], key, expected)
        for i in refs:
            db.execute("UPDATE inbox SET event=? WHERE article=?", (event, i))
        db.commit()
    except BaseException:
        db.rollback()
        raise
    hook("decided")
    return event


def project_verified(queue, event, page, hook=lambda _: None):
    queue.db.execute("UPDATE delivery SET status='verified',page=? WHERE id=? AND status='decided'",
                     (page, event))
    hook("verified")


def publish(queue, hook=lambda _: None):
    for item in queue.db.execute("SELECT * FROM delivery WHERE status='verified'").fetchall():
        ids = [a["page_id"] for a in json.loads(item["op"])["article_refs"]]
        if ids and all(queue.get(i)["state"] == "done" for i in ids):
            hook("done")
            queue.db.execute("UPDATE delivery SET status='Committed',published=? WHERE id=?",
                             (queue.clock(), item["id"]))
            hook("published")


def export(queue, target, today, start):
    """Reports consume only completed events; confirmations never count as changes."""
    events = []
    for r in queue.db.execute("SELECT * FROM delivery WHERE status='Committed' AND changed BETWEEN ? AND ?",
                              (start, today)):
        op = json.loads(r["op"])
        events.append(dict(status="Committed", project=r["project"], changed=r["changed"],
                           fact_key=digest(r["project"], r["changed"], op.get("latest_event_type"),
                                           normal(op["key_facts"])),
                           sources=[a["page_id"] for a in op["article_refs"]],
                           company=op["company"], country=" / ".join(op["country"]), name=op["insight"],
                           stage=op.get("latest_event_type") or op.get("event_type"),
                           delta=op.get("what_changed") or op["key_facts"],
                           facts=op["key_facts"], hypothesis=op["business_implication"],
                           next=op["watch_items"], action=op["action"], page=r["page"]))
    for event in events:
        # Only use approved, event-specific capacity annotations grounded in one of its sources.
        capacity = getattr(queue, "config", {}).get("capacities", {}).get(event["fact_key"])
        if capacity and capacity.get("source") in event["sources"] and capacity.get("verified") is True:
            event["capacity"] = capacity
    last = queue.db.execute("SELECT * FROM runs ORDER BY started DESC LIMIT 1").fetchone()
    unresolved = queue.db.execute("SELECT 1 FROM delivery WHERE status != 'Committed' LIMIT 1").fetchone()
    complete = bool(not unresolved and last and last["state"] == "ok" and
                    datetime.fromtimestamp(last["finished"], JST).date().isoformat() == today)
    payload = dict(as_of_jst=today, from_jst=start, complete=complete, version="delivery-1",
                   events=events, health=json.loads(last["measures"]) if last else {})
    path = Path(target)
    temp = path.with_suffix(".new")
    temp.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True), "utf8")
    temp.replace(path)
    return payload


def alerts(history, now):
    if not history or now-history[-1]["finished"] > 36*3600:
        return ["missed_run"]
    recent = history[-7:]
    last = recent[-1]
    flags = []
    if last.get("errors"):
        flags.append("processing_failed")
    if last.get("mismatch"):
        flags.append("source_mismatch")
    if last.get("oldest_days", 0) > 7:
        flags.append("stale_queue")
    if len(recent) >= 2 and all(r.get("loaded") == 0 for r in recent[-2:]):
        flags.append("empty_feed")
    if len(recent) >= 2 and all(r.get("candidates", 0) and not r.get("processed") for r in recent[-2:]):
        flags.append("no_progress")
    if len(recent) >= 2 and all(r.get("errors") for r in recent[-2:]):
        flags.append("repeated_error")
    if len(recent) >= 4 and all(b["pending"] > a["pending"] for a, b in zip(recent[-4:], recent[-3:])):
        flags.append("queue_growth")
    if len(recent) == 7 and sum(r.get("candidates", 0) for r in recent) >= 20 and not any(
            r.get("committed") for r in recent):
        flags.append("no_commits")
    costs = [r["cost"] for r in recent[:-1] if r.get("cost")]
    if len(costs) >= 3 and (last.get("cost") or 0) > 3*sum(costs)/len(costs):
        flags.append("cost_spike")
    return flags


def finish_run(queue, stamp, summary, cost=None, mismatch=None):
    db = queue.db
    now = queue.clock()
    pending, oldest = db.execute("""SELECT count(*),min(detected) FROM inbox
        WHERE state NOT IN ('done','screened')""").fetchone()
    errors = len(summary.get("errors", []))
    measures = dict(finished=now, loaded=summary.get("nikkei_loaded", 0)+summary.get("general_loaded", 0),
                    candidates=summary.get("candidate_count", 0), processed=summary.get("analyzed", summary.get("operation_count", 0)),
                    created=summary.get("created", 0), updated=summary.get("updated", 0), errors=errors,
                    committed=db.execute("SELECT count(*) FROM delivery WHERE published>=?", (stamp,)).fetchone()[0],
                    pending=pending, oldest_days=int((now-oldest)/86400) if oldest is not None else 0,
                    retries=db.execute("SELECT count(*) FROM inbox WHERE attempts>1 AND processed>=?", (stamp,)).fetchone()[0],
                    failed=db.execute("SELECT count(*) FROM inbox WHERE state='technical_error'").fetchone()[0],
                    mismatch=mismatch, cost=cost, report="pending")
    prior = [json.loads(r[0]) for r in db.execute(
        "SELECT measures FROM runs WHERE finished IS NOT NULL ORDER BY started DESC LIMIT 6")]
    measures["alerts"] = alerts(prior[::-1]+[measures], now)
    if summary.get("comparison_failed"):
        measures["alerts"].append("comparison_failed")
    if errors and summary.get("applied") is not None:
        measures["alerts"].append("write_or_marker_failed")
    if measures["failed"]:
        measures["alerts"].append("dead_letter")
    db.execute("UPDATE runs SET finished=?,state=?,measures=? WHERE started=?",
               (now, "failed" if errors else "ok", json.dumps(measures), stamp))
    return measures


def anchors(config):
    return [(key, [row["entity"], *row.get("aliases", [])], [row["asset"], *row.get("sites", [])])
            for key, row in config.get("identities", {}).items() if row.get("entity") and row.get("asset")]


def followup(notion, article):
    from src.intelligence_identity import related
    return article.source == "nikkei" and related(article.title, getattr(notion, "tracked", []))


def discovery_filter(tracked, score):
    floor = {"property": "Importance Score", "number": {"greater_than_or_equal_to": score}}
    sites = sorted({s for _, _, sites in tracked for s in sites if len(s.strip()) >= 3})
    if len(sites) > 90:
        # Fall back to client-side filtering. Never silently drop watch targets.
        return {"property": "Title", "title": {"is_not_empty": True}}
    return {"or": [floor] + [{"property": "Title", "title": {"contains": s}} for s in sites]} if sites else floor


def run_cost(stamp, summary):
    if summary.get("candidate_count") == 0:
        return 0
    path = Path("logs/intelligence_generation_attempts.json")
    if not path.exists() or path.stat().st_mtime < stamp:
        return None
    from src.intelligence_budget import charge, MODEL
    try:
        data = json.loads(path.read_text("utf8"))
        if (summary.get("model") != MODEL or not data["attempts"]
                or data["input_hash"] != summary.get("input_hash")):
            return None
        return sum(charge(dict(a, input_tokens_details={"cached_tokens": a["cached_tokens"] or 0}))
                   for a in data["attempts"]) / 1e9
    except (OSError, ValueError, TypeError, KeyError):
        return None
