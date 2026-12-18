"""Isolated read models. No transport client or credentials."""
from datetime import datetime
from html import escape
from src.intelligence_watch_settings import key_for


def issue(events, sent, cutoff, channel):
    boundary = datetime.fromisoformat(cutoff)
    if boundary.tzinfo is None:
        raise ValueError("Missing timezone")
    for event in sorted(events,key=lambda r:r["available"]):
        if datetime.fromisoformat(event["available"]) > boundary or channel not in event["channels"]:
            continue
        if not event["sources"] or event["status"]!="Committed" or event.get("early"):
            continue
        marker = (event["project"],event["revision"])
        if marker in sent:
            continue
        sent.add(marker)
        yield {k:escape(event[k]) for k in ("project","previous","change","meaning","next")}


def stage_preview(sink, target, approved, rows):
    """A future publisher must run separately and use a dedicated page-only adapter."""
    if target != approved or getattr(sink,"scope",None)!="fixture":
        raise ValueError("Only isolated preview pages allowed")
    data = {"title":"検証用の見本","entries":list(rows)}
    revision = key_for(data)
    if sink.read(target) != data:
        sink.replace(target,data)
    if sink.read(target)!=data:
        raise RuntimeError("Preview readback failed")
    return revision
