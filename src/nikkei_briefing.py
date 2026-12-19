"""Windows report stage and offline replay use exactly the same composer."""

import json
import os
import time
from datetime import datetime
from pathlib import Path

from src.nikkei_editor import Editor, config
from src.nikkei_history import get_body, library
from src.nikkei_local_state import atomic_json
from src.nikkei_mail import message, render
from src.nikkei_ranking import History, check, grams, ident, rank
from src.nikkei_review import finalize


def compose(items, history, editor, failed=0, load=None):
    check(items)
    day, ed = items[0]["date"], items[0]["edition"]
    if ed not in ("morning", "evening") or any(
        (a["date"], a["edition"]) != (day, ed) for a in items
    ):
        raise ValueError("issue_mismatch")
    past = [
        a
        for a in history
        if (a["date"], a["edition"] == "evening") < (day, ed == "evening")
    ]
    for a in items:
        for key in ("evaluation", "detail", "fallback", "partial", "watch", "reviewed"):
            a.pop(key, None)
    editor.screen(items)
    if load and editor.mode not in ("blocked", "index"):
        # Only same-ID or near-title matches, most recent first. Never scan old bodies.
        from difflib import SequenceMatcher

        index = History(past)
        budget = 12
        for a in items:
            candidates = set(index.by_id[ident(a["url"])])
            for token in grams(a["title"]):
                candidates.update(index.index[token])
            for i in sorted(candidates, key=lambda i: past[i]["date"], reverse=True):
                b = past[i]
                if (
                    budget
                    and not b["body"]
                    and (
                        ident(a["url"]) == ident(b["url"])
                        or SequenceMatcher(None, a["title"], b["title"]).ratio() > 0.8
                    )
                ):
                    b["body"] = load(b["page_id"])
                    budget -= 1
                    break
    top, pool = rank(items, History(past), ed)
    top, other = finalize(editor, items, top, pool)
    html = render(items, top, other, day, ed, failed, editor)

    mail = message(html, editor.cfg["inline_bytes"])
    count = len(items)
    missing = sum(not a["body"] for a in items)
    screened = sum("evaluation" in a for a in items)
    summary = {
        "version": 2,
        "ranking_version": 3,
        "analysis_version": 3,
        "issue_date": day,
        "edition": ed,
        "acquired": count + failed,
        "body": count - missing,
        "body_failed": failed + missing,
        "saved": count,
        "screened": screened,
        "top": len(top),
        "other": len(other),
        "duplicates": sum(a["status"] == "DUPLICATE" for a in items),
        "indexed": count,
        "merged": sum(len(a["group"]) for a in items),
        "unclassified": sum(not a["category"] for a in items),
        "gpt_attempt_count": len(editor.usage),
        "final_report_gpt_success": screened == count and editor.mode == "normal",
        "fallback_used": editor.mode != "normal",
        "mode": editor.mode,
        "analysis_trimmed": editor.trimmed,
        "omitted_passages": editor.rejected,
        "extractive": sum(bool(a.get("partial")) for a in top),
        "by_role": {
            role: {
                k: sum(u.get(k, 0) or 0 for u in editor.usage if u["role"] == role)
                for k in ("inputs", "outputs", "reasoning", "cached", "cost", "seconds")
            }
            for role in ("screen", "analysis")
        },
        "reason": editor.reason or ("output_budget" if editor.trimmed else ""),
        "budget": editor.balance(),
        "unprocessed": count - screened,
        "elapsed_seconds": round(time.monotonic() - editor.started, 3),
        "rescued": editor.rescues,
        "sol_candidates": editor.candidates,
        "summary": editor.conclusions,
        "insights": editor.insights,
        "sources": {a["rank"]: a["page_id"] for a in items},
        "cache_hits": editor.hits,
        "usage": editor.usage,
        "subject": str(mail["Subject"]),
        "html_bytes": len(html.encode()),
        "inline_bytes": len(mail.get_body(("html",)).get_payload(decode=True)),
        "mime_bytes": len(mail.as_bytes()),
        "index_attached": bool(list(mail.iter_attachments())),
    }
    return html, mail, summary


def audit(items):
    # The page key keeps the 100 point scale separate from downstream legacy filters.
    keys = [
        "title",
        "url",
        "notion_url",
        "category",
        "label",
        "actor",
        "region",
        "event",
        "stage",
        "status",
        "rank",
        "points",
        "score",
        "reason",
        "decision",
        "selection",
        "evaluation",
        "detail",
        "fallback",
        "partial",
        "reviewed",
    ]
    return {
        a["page_id"]: {
            **{k: a[k] for k in keys if k in a},
            "history": [b["page_id"] for b in a["past"]],
            "merged_ids": [x["page_id"] for x in a["group"]],
            "body_present": bool(a["body"]),
        }
        for a in items
    }


def run_stage(logs, scored):
    from src.nikkei_local_state import resolve_issue

    ed, stamp = resolve_issue(
        os.environ["NIKKEI_EDITION"], os.environ["NIKKEI_TARGET_DATE"]
    )
    day = datetime.strptime(stamp, "%Y%m%d").date().isoformat()
    cfg = config()
    if not cfg["enabled"] or os.getenv("NIKKEI_SEND_FINAL_REPORT_MAIL") != "false":
        raise ValueError("adapter_required")
    state = Path(os.environ["NIKKEI_LOCAL_STATE"])
    if not state.is_absolute() or not (state.parent / ".migration-private").is_file():
        raise ValueError("private_state_required")
    editor = Editor(
        state / "briefing",
        cfg,
        offline=os.getenv("NIKKEI_ENABLE_FINAL_REPORT_GPT", "true").lower() != "true",
    )
    if any(
        str(a["issue_date"]).replace("-", "") != stamp or a["edition"] != ed
        for a in scored
    ):
        raise ValueError("scored_issue")
    items, past = library(day, ed, cfg["history_days"], scored)

    def read(name):
        return json.loads((logs / name).read_text(encoding="utf8"))

    failed = read("nikkei_fetch_summary.json")["fetch_failed_count"]
    inventory = read("nikkei_issue_run_inventory.json")
    saved = {a["url"]: a for a in items}
    for row in inventory:
        if (
            row["status"]
            in ("fetched_new", "backfilled_existing", "existing_in_notion")
            and row["url"] not in saved
        ):
            raise ValueError("inventory_mismatch")
    if (
        any(x.get("source") == "fetch_failed" for x in inventory)
        and sum(x.get("source") == "fetch_failed" for x in inventory) != failed
    ):
        raise ValueError("fetch_count_mismatch")
    if not inventory or not {a["url"] for a in scored}.issubset(
        {r["url"] for r in inventory}
    ):
        raise ValueError("missing_inventory")
    if len({row["url"] for row in inventory}) != len(inventory):
        raise ValueError("duplicate_inventory")
    for row in inventory:
        if (
            row["url"] in saved
            and row.get("page_id")
            and row["page_id"].replace("-", "").lower()
            != saved[row["url"]]["page_id"].replace("-", "").lower()
        ):
            raise ValueError("inventory_page_mismatch")
    if set(saved) != {
        r["url"]
        for r in inventory
        if r["status"] in ("fetched_new", "backfilled_existing", "existing_in_notion")
    }:
        raise ValueError("inventory_mismatch")
    if failed < 0 or failed > max(2, len(items) // 8):
        raise ValueError("excessive_fetch_failures")
    if not any(a["body"] for a in items):
        raise ValueError("no_bodies")
    html, _mail, summary = compose(items, past, editor, failed, load=get_body)
    private = state / "briefing" / f"{ed}-{stamp}.json"
    atomic_json(private, {"summary": summary, "articles": audit(items)})
    if summary["mode"] == "blocked":
        raise ValueError(summary["reason"])
    if summary["mode"] != "index" and (
        not summary["screened"]
        or summary["unclassified"]
        or summary["screened"] < 0.9 * len(items)
    ):
        raise ValueError("coverage_failed")
    if any(not a.get("body") and a["decision"] == "TOP" for a in items):
        raise ValueError("top_body_unavailable")
    if summary["body_failed"] > max(2, len(items) // 8):
        raise ValueError("insufficient_bodies")
    summary["verified_reduction"] = summary["mode"] in ("simple", "index")
    (logs / "nikkei_final_report.html").write_bytes(html.encode())
    atomic_json(logs / "nikkei_final_report_summary.json", summary)
    return 0
