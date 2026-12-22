"""Windows report stage and offline replay use exactly the same composer."""

import hashlib
import json
import os
import re
import sqlite3
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from src.nikkei_analysis import DISRUPTION, INDUSTRY, SAFETY, TRADE_EVENT
from src.nikkei_editor import Editor, config
from src.nikkei_history import delivered, get_body, library
from src.nikkei_local_state import atomic_json
from src.nikkei_mail import message, render
from src.nikkei_ranking import MAJOR, History, check, grams, ident, rank
from src.nikkei_review import finalize


def compose(items, history, editor, failed=0, load=None, *, delivery=False):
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
    start = (date.fromisoformat(day) - timedelta(days=9)).isoformat()
    past = [dict(p) for p in past if start <= p["date"]]
    for a in items:
        for key in (
            "evaluation",
            "detail",
            "fallback",
            "partial",
            "watch",
            "reviewed",
            "screen_origin",
            "screen_spans",
            "review_spans",
            "fact_spans",
            "fact_check",
            "review_reason",
        ):
            a.pop(key, None)
    if delivery and not any(a["body"] for a in items):
        editor.mode, editor.reason = "index", "no_bodies"
    else:
        try:
            editor.screen(items)
        except (ValueError, TypeError, KeyError, sqlite3.Error):
            if not delivery:
                raise
            editor.mode, editor.reason = "blocked", "screen_failure"
    if load and editor.mode not in ("blocked", "index"):
        from difflib import SequenceMatcher

        index = History(past)
        todo = {}
        for a in items:
            same = index.by_id[ident(a["url"])]
            near = set().union(*(index.index[g] for g in grams(a["title"])))
            for i in same | near:
                b = past[i]
                if b["body"] or b.get("origin") or b.get("mutable"):
                    continue
                if (
                    i in same
                    or SequenceMatcher(None, a["title"], b["title"]).ratio() > 0.8
                ):
                    todo[i] = min(todo.get(i, 1), int(i not in same))
        for i in sorted(
            todo,
            key=lambda i: (
                todo[i],
                -date.fromisoformat(past[i]["date"]).toordinal(),
                i,
            ),
        )[:12]:
            past[i]["body"] = load(past[i]["page_id"])
    top, pool = rank(items, History(past), ed)
    try:
        top, other = finalize(editor, items, top, pool)
    except (ValueError, TypeError, KeyError, sqlite3.Error):
        if not delivery:
            raise
        editor.mode, editor.reason = "blocked", "analysis_failure"
        top, other = [], []
    if delivery and editor.mode == "blocked":
        # A report can still be delivered from the confirmed issue even if
        # its editorial analysis failed. Do not reuse rejected commentary.
        editor.conclusions, editor.insights = [], []
        if top and all(a.get("body") and a.get("detail", {}).get("fact") for a in top):
            editor.mode = "simple"
            for a in top + other:
                a["detail"].pop("analysis", None)
        else:
            editor.mode = "index"
            top, other = [], []
            for a in items:
                a["decision"] = "索引"
            editor.trace["final_key"] = []
    html = render(items, top, other, day, ed, failed, editor)

    mail = message(html, editor.cfg["inline_bytes"])
    count = len(items)
    missing = sum(not a["body"] for a in items)
    screened = sum("evaluation" in a for a in items)
    summary = {
        "version": 2,
        "ranking_version": 4,
        "analysis_version": 4,
        "trace": editor.trace,
        "html_sha256": hashlib.sha256(html.encode()).hexdigest(),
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
        "published_at",
        "source_revision",
        "revision",
        "classification",
        "screen_origin",
        "screen_spans",
        "review_spans",
        "major",
        "safety",
        "direct",
        "fact_check",
        "fact_spans",
        "review_reason",
        "comparison",
        "prior_exposure",
        "delta",
    ]
    return {
        a["page_id"]: {
            **{k: a[k] for k in keys if k in a},
            "article_id": ident(a["url"]),
            "exposure": "main" if a["decision"].startswith("TOP") else "index",
            "history": [b["page_id"] for b in a["past"]],
            "previous_issues": [
                [b["date"], b["edition"], ident(b["url"]), b.get("origin")]
                for b in a["past"]
            ],
            "merged_ids": [x["page_id"] for x in a["group"]],
            "body_present": bool(a["body"]),
        }
        for a in items
    }


def reconcile(items, scored, links, inventory, failures, fetch, pre_excluded=()):
    """Join by normalized paper identity. Raw counters may include a reuse + backfill."""
    day, ed = items[0]["date"], items[0]["edition"]

    def key(row):
        if (
            str(row.get("issue_date", day)).replace("-", "") != day.replace("-", "")
            or row.get("edition", ed) != ed
        ):
            raise ValueError("foreign_issue")
        url = row["url"]
        paper = re.search(r"/paper/(\d{8})([^/]+)/", url)
        if paper and (
            paper[1] != day.replace("-", "")
            or paper[2] not in (("M101",) if ed == "morning" else ("E101", "M201"))
        ):
            raise ValueError("paper_issue_mismatch")
        return ident(url)

    found = {}
    repeated = []
    for row in links:
        k = key(row)
        if k in found:
            repeated.append(k)
        else:
            found[k] = row
    removed = {key(x) for x in pre_excluded}
    if removed.intersection(found):
        raise ValueError("conflicting_pre_exclusion")
    saved = {key(x): x for x in items}
    if removed.intersection(saved):
        raise ValueError("excluded_saved")
    for row in scored:
        k = key(row)
        if k not in saved or row["url"] != saved[k]["url"]:
            raise ValueError("scored_mismatch")
    ok = {"existing_in_notion", "fetched_new", "backfilled_existing"}
    stages = {}
    errors = {}
    failed_backfills = set()
    excluded = set()
    seen_rows = set()
    repeated_stage = set()
    for row in inventory:
        k = key(row)
        if k in repeated_stage:
            raise ValueError("duplicate_inventory")
        if k in seen_rows and not (
            k in stages
            and {stages[k], row.get("status")}
            == {"existing_in_notion", "backfilled_existing"}
        ):
            raise ValueError("duplicate_inventory")
        if k in seen_rows:
            repeated_stage.add(k)
        seen_rows.add(k)
        status = row.get("status", "")
        if status in ok:
            if k not in saved or row["url"] != saved[k]["url"]:
                raise ValueError("inventory_mismatch")
            if (
                row.get("page_id")
                and row["page_id"].replace("-", "").lower()
                != saved[k]["page_id"].replace("-", "").lower()
            ):
                raise ValueError("inventory_page_mismatch")
            if k in stages:
                if {stages[k], status} != {"existing_in_notion", "backfilled_existing"}:
                    raise ValueError("duplicate_inventory")
                status = "backfilled_existing"
            stages[k] = status
            # The Windows fetcher retains the saved page on a failed body refill.
            # Count the failed attempt but do not create a second article.
            if row.get("source") == "fetch_failed":
                if (
                    status != "existing_in_notion"
                    or not row.get("page_id")
                    or not row.get("fetch_status", "").startswith("failed_")
                    or saved[k]["body"]
                ):
                    raise ValueError("ambiguous_attempt")
                failed_backfills.add(k)
                errors[k] = row
        elif (
            row.get("source") == "fetch_failed"
            or status.startswith("failed")
            or row.get("failure_reason")
        ):
            errors[k] = row
        elif status == "excluded":
            excluded.add(k)
    if not inventory or not {key(x) for x in scored} <= set(stages):
        raise ValueError("missing_inventory")
    if set(stages) != set(saved):
        raise ValueError("inventory_mismatch")
    for row in failures:
        if not row.get("url"):
            continue
        k = key(row)
        if row.get("status") == "excluded":
            excluded.add(k)
        elif (
            row.get("status") == "failed"
            or row.get("failure_reason")
            or row.get("source") == "fetch_failed"
        ):
            if (
                k in failed_backfills
                and row.get("page_id")
                and row["page_id"].replace("-", "").lower()
                != saved[k]["page_id"].replace("-", "").lower()
            ):
                raise ValueError("inventory_page_mismatch")
            errors[k] = {**errors.get(k, {}), **row}
    if found and not (set(stages) | set(errors) | excluded) <= set(found):
        raise ValueError("links_mismatch")
    total = fetch["fetch_failed_count"]
    from_inventory = sum(x.get("source") == "fetch_failed" for x in inventory)
    if from_inventory and from_inventory != total:
        raise ValueError("fetch_count_mismatch")
    if links and fetch.get("raw_article_count", len(links)) != len(links):
        raise ValueError("raw_count_mismatch")
    if type(total) != int or total < 0 or (errors and len(errors) != total):
        raise ValueError("fetch_count_mismatch")
    if (set(errors) & set(saved)) != failed_backfills or excluded & (
        set(errors) | set(saved)
    ):
        raise ValueError("ambiguous_attempt")
    remainder = set(found) - set(stages) - set(errors) - excluded
    untried = fetch.get("remaining_unattempted_count")
    if untried is not None and (
        type(untried) != int or untried < 0 or (found and untried > len(remainder))
    ):
        raise ValueError("unattempted_count")
    known_untried = sorted(remainder) if len(remainder) == untried else []
    gaps = []
    for k in sorted(set(errors) | remainder):
        x = errors.get(k, {})
        row = found.get(k, x)
        title = row.get("title") or x.get("source_title") or x.get("title") or ""
        code = (
            x.get("failure_reason")
            or x.get("reason")
            or x.get("fetch_status")
            or x.get("status", "")
        )
        if code.startswith("failed_"):
            code = code[7:]
        why = {
            "empty_body": "本文なし",
            "too_short": "本文不足",
            "timeout": "時間切れ",
            "TimeoutError": "時間切れ",
            "login_wall": "認証が必要",
            "paid_wall": "閲覧制限",
            "access_denied": "アクセス制限",
        }.get(
            code,
            "取得失敗・理由不明"
            if k in errors
            else "未試行"
            if k in known_untried
            else "取得状況不明",
        )
        verified = row.get("url", "") if k in found or k in errors else ""
        gaps.append(
            dict(
                title=title,
                url=verified,
                reason=("保存済み・本文補完失敗・" if k in failed_backfills else "")
                + why,
                important=bool(
                    re.search(
                        MAJOR
                        + "|"
                        + INDUSTRY
                        + "|"
                        + TRADE_EVENT
                        + "|"
                        + DISRUPTION
                        + "|"
                        + SAFETY,
                        title,
                    )
                ),
            )
        )
    if total and not errors:
        gaps.append(
            dict(
                title="",
                url="",
                reason=f"取得失敗{total}件・個別明細なし",
                important=False,
            )
        )
    if untried and not known_untried:
        gaps.append(
            dict(
                title="",
                url="",
                reason=f"未試行{untried}件・個別対応不明",
                important=False,
            )
        )
    for k, x in saved.items():
        if not x["body"] and k not in failed_backfills:
            gaps.append(
                dict(
                    title=x["title"],
                    url="",
                    reason="保存済み・本文棄却",
                    important=False,
                )
            )
    trace = dict(
        links=list(found),
        pre_excluded=sorted(removed),
        gaps=gaps,
        link_duplicates=repeated,
        excluded=sorted(excluded),
        stages=stages,
        reused=[k for k, v in stages.items() if v == "existing_in_notion"],
        backfilled=[k for k, v in stages.items() if v == "backfilled_existing"],
        failed=list(errors),
        failed_backfills=sorted(failed_backfills),
        unattempted=known_untried,
        unresolved=sorted(remainder - set(known_untried)),
        counts={
            k: fetch.get(k)
            for k in (
                "raw_article_count",
                "pre_excluded_count",
                "existing_url_skip_count",
                "attempted_count",
                "remaining_unattempted_count",
                "fetch_failed_count",
            )
        },
    )
    return trace, gaps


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

    def optional(name):
        return read(name) if (logs / name).exists() else []

    fetch = read("nikkei_fetch_summary.json")
    failed = fetch["fetch_failed_count"]
    capture, editor.gaps = reconcile(
        items,
        scored,
        optional("nikkei_issue_article_links.json"),
        read("nikkei_issue_run_inventory.json"),
        optional("nikkei_articles_failed.json"),
        fetch,
        optional("nikkei_issue_excluded_links.json"),
    )
    past, coverage = delivered(state, day, ed, past)
    unsaved = failed - len(capture["failed_backfills"])
    html, _mail, summary = compose(items, past, editor, unsaved, load=get_body, delivery=True)
    capture.update(
        evaluated=[ident(a["url"]) for a in items if a.get("evaluation") and a["body"]],
        title_only=[
            ident(a["url"]) for a in items if a.get("evaluation") and not a["body"]
        ],
        main=[ident(a["url"]) for a in items if a["decision"].startswith("TOP")],
        index=[ident(a["url"]) for a in items],
        rejected=[ident(a["url"]) for a in items if not a["body"]],
    )
    summary.update(capture=capture, history_coverage=coverage,
                   verified_reduction=summary["mode"] in ("simple", "index"))
    private = state / "briefing" / f"{ed}-{stamp}.json"
    atomic_json(private, {"summary": summary, "articles": audit(items)})
    (logs / "nikkei_final_report.html").write_bytes(html.encode())
    atomic_json(logs / "nikkei_final_report_summary.json", summary)
    return 0
