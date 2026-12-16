"""Connect a reviewed intake to the owner's existing queue. No Notion mutations."""
from datetime import date
import json
from src.intelligence_watch_settings import entity_id, key_for


def bind(projects, cfg):
    by_page = {r["id"]: entity_id(r) for r in cfg.people.values()}
    for project in projects:
        ids = project.get("Watch Entities", [])
        yield dict(project, **{"Watch Entities": [by_page.get(i, i) for i in ids]})


def offer(journal, writer, cfg, approved):
    """Called by the designated process inside its lock. No second marker owner."""
    if not approved or journal.db is writer.db:
        raise ValueError("Explicit staging and separate owner required")
    state = journal.db.execute("SELECT state,version FROM refreshes ORDER BY seq DESC LIMIT 1").fetchone()
    if not state or tuple(state) != ("fresh", cfg.version):
        raise ValueError("Settings are not current")
    offered = 0
    for content in approved:
        row = journal.q.get(content)
        if not row or row["state"] != "review":
            continue
        item = json.loads(row["payload"])
        last = journal.db.execute("SELECT result FROM screening WHERE article=? ORDER BY rowid DESC LIMIT 1",
                                  (item["id"],)).fetchone()
        result = json.loads(last[0])
        if (result["version"] != cfg.version or result["decision"] != "analyze"
                or result["early"] or item.get("processed") or item["source"] not in ("general", "nikkei")
                or writer.get(item["id"]) or result["article"] != item["id"]):
            continue
        current = journal.db.execute("SELECT input FROM screening WHERE article=? ORDER BY rowid DESC LIMIT 1",
                                     (item["id"],)).fetchone()
        if current[0] != content:
            continue
        writer.add(item["id"], item["source"], event=content, reason="watch_followup")
        offered += 1
    return offered


def suggestions(cfg, registered, decision, prior=None):
    """Suggest changes only on new evidence. Silence is never a demotion trigger."""
    tier = decision.get("primary")
    if not tier or decision["decision"] not in ("analyze", "discovery", "signal"):
        return None
    choice = registered or tier
    if choice == prior:
        return None
    return {"from": prior, "to": choice, "source": decision["article"],
            "manual": bool(registered) or "T1" in (choice, prior),
            "reason": decision["reasons"], "version": cfg.version}


def channels(events, after, through, previous=()):
    """Use recorded timestamps, not a newspaper's score, for the morning/evening boundary."""
    seen = set(previous)
    accepted, signals, review = [], [], []
    for e in sorted(events, key=lambda x: x["recorded"]):
        if not after < e["recorded"] <= through or not e.get("sources"):
            continue
        if e["id"] in seen:
            continue
        seen.add(e["id"])
        if e.get("early"):
            signals.append(e)
        elif e.get("status") == "Committed":
            accepted.append(e)
        else:
            review.append(e)
    return dict(confirmed=accepted, signals=signals, review=review)


def exchange(events):
    """Versioned projection with stable fact and project keys for read-only consumers."""
    for event in events:
        if not event["sources"] or not event["project"] or not event["id"]:
            raise ValueError("Missing provenance")
        date.fromisoformat(event["occurred"])
        yield {"schema_version": 1, "project_id": event["project"], "event_id": event["id"],
               "entities": event.get("entities", []), "event_date": event["occurred"],
               "recorded_utc": event["recorded"], "sources": event["sources"],
               "tier": event.get("primary"), "routes": event.get("paths", []),
               "level": event["level"], "stage": event["stage"], "status": event.get("status"),
               "confidence": event.get("confidence"), "early": event["early"],
               "configuration": event.get("version"), "revision": key_for(event)}
