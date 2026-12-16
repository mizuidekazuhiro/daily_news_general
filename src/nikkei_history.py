"""Bounded Notion reads. The archive is queried by issue date, never by creation order."""

import os
import time
from datetime import date, timedelta

import requests

from src.nikkei_editor import POLICY
from src.nikkei_ranking import check, grams, norm


def notion_request(path, payload=None):
    for attempt in range(4):
        try:
            # Keep the integration below the sustained read rate even on fast connections.
            time.sleep(0.35)
            resp = requests.request(
                "POST" if payload is not None else "GET",
                "https://api.notion.com/v1/" + path,
                json=payload,
                timeout=25,
                headers={
                    "Authorization": "Bearer " + os.environ["NOTION_TOKEN"],
                    "Notion-Version": "2022-06-28",
                },
            )
            if resp.ok:
                return resp.json()
            if resp.status_code not in (429, 500, 502, 503, 504):
                raise ValueError("notion_access")
            time.sleep(max(2**attempt, int(resp.headers.get("Retry-After", 1))))
        except requests.RequestException:
            time.sleep(2**attempt)
    raise RuntimeError("notion_unavailable")


def get_body(pid):
    result = notion_request(f"blocks/{pid}/children?page_size=100")
    if result["has_more"]:
        raise ValueError("truncated_body")
    parts = []
    active = False
    for b in result["results"]:
        field = b["type"]
        value = "".join(t["plain_text"] for t in b[field].get("rich_text", []))
        if field == "heading_2":
            active = value == "本文"
        elif active and field == "paragraph":
            parts.append(value)
    return "\n".join(parts)


def library(day, edition, days, scored):
    db = os.getenv("NIKKEI_ARTICLES_DB_ID") or os.environ["NOTION_ARTICLE_DB_ID"]
    start = (date.fromisoformat(day) - timedelta(days=days)).isoformat()
    payload = {
        "filter": {
            "and": [
                {"property": "Issue Date", "date": {op: value}}
                for op, value in [("on_or_after", start), ("on_or_before", day)]
            ]
        },
        "page_size": 100,
    }
    current = []
    old = []
    by_url = {a["url"]: a for a in scored}
    seen = set()
    for _ in range(48):
        res = notion_request("databases/" + db + "/query", payload)
        for row in res["results"]:
            props = row["properties"]
            if (props["Source"]["select"] or {}).get("name") != "Nikkei":
                continue
            ed = (props["Edition"]["select"] or {}).get("name")
            when = props["Issue Date"]["date"]["start"][:10]
            if ed not in ("morning", "evening") or (when, ed == "evening") > (
                day,
                edition == "evening",
            ):
                continue
            url = props["URL"]["url"]
            a = {
                "title": "".join(t["plain_text"] for t in props["Title"]["title"]),
                "url": url,
                "page_id": row["id"],
                "notion_url": row["url"],
                "body": "",
                "edition": ed,
                "date": when,
            }
            check([a])
            if (day, edition) == (when, ed):
                src = by_url.get(url, {})
                if src.get("page_id") and norm_id(src["page_id"]) != norm_id(row["id"]):
                    raise ValueError("notion_page_mismatch")
                if src and a["title"] not in (
                    src.get("title"),
                    src.get("source_title"),
                    src.get("page_title"),
                    src.get("headline"),
                ):
                    raise ValueError("notion_title_mismatch")
                if (props["Full Text Status"]["select"] or {}).get("name") not in (
                    "saved",
                    "existing",
                ):
                    raise ValueError("notion_body_status")
                a["body"] = src.get("text") or get_body(row["id"])
                a["legacy"] = props["Importance Score"]["number"]
                if src and a["legacy"] != src.get("importance_score"):
                    raise ValueError("notion_score_mismatch")
                current.append(a)
            else:
                old.append(a)
        if not res["has_more"]:
            if not by_url or set(by_url) - {a["url"] for a in current}:
                raise ValueError("notion_save_missing")
            return current, old
        cursor = res["next_cursor"]
        if not cursor or cursor in seen:
            raise ValueError("invalid_cursor")
        seen.add(cursor)
        payload["start_cursor"] = cursor
    raise ValueError("notion_page_limit")


def norm_id(pid):
    return pid.replace("-", "").lower()


LINK = (
    POLICY
    + """
資料の各案件に対して、過去の候補が今回と同一の具体的な案件か判定。単なる共通企業・業界・人名・連載は不可。
同一交渉、同一プロジェクト、同一政策や具体的な規制対象について重要な変更を本文で確認できた場合に限り1件を選ぶ。
JSON {"matches":[{"i":今回の番号,"j":候補の番号,"delta":"以前と今回の違いを主体・事実入りの一文65字程度で。報道や検討を明示","old":"過去本文から連続抜粋","new":"今回本文から連続抜粋"}]}。
両抜粋は10字以上。企業名、対象企業、対象地域、施策が異なるもの、社説、同じ統計結果の記事は厳禁。為替や相場は同一通貨・商品で水準変化を対比。報道日時と過去・現在の順序を守り、deltaは以前と今回を両方示す。該当しない場合はmatchesを空にする。別案件、計画が変わっていない場合は掲載しない。"""
)


def candidates(a, old):
    if "社説" in a["title"] or "の動静" in a["title"]:
        return []
    words = grams(a["title"] + a["event"] + a["actor"] + a["body"][:110])

    def similarity(b):
        tokens = grams(b["title"])
        common = words & tokens
        return (
            len(common) / max(1, len(tokens)) ** 0.5
            + 1.2 * bool(len(a["actor"]) >= 3 and a["actor"] in b["title"])
            + 1.1 * bool(b in a["past"])
        )

    rows = sorted(
        ((similarity(b), b["date"], b["title"], b) for b in old),
        key=lambda r: r[:3],
        reverse=True,
    )
    return [b for s, _, _, b in rows[:4] if s >= 1.10]


def watch(editor, leaders, old, *, load=None):
    import re

    from src.nikkei_analysis import UNCERTAIN, supported

    groups = []
    for a in leaders:
        related = candidates(a, old)
        if related:
            groups.append((a, related))
    for start in range(0, len(groups), 5):
        batch = groups[start : start + 5]
        data = []
        for i, (a, rows) in enumerate(batch):
            for b in rows:
                if not b["body"] and load:
                    b["body"] = load(b["page_id"])
            data.append(
                {
                    "i": i,
                    "title": a["title"],
                    "current": a["body"][:700],
                    "old": [
                        {
                            "j": j,
                            "title": b["title"],
                            "date": b["date"],
                            "body": b["body"][:400],
                        }
                        for j, b in enumerate(rows)
                    ],
                }
            )
        key = editor.key("analysis", LINK, data)
        matches = editor.lookup(key)
        if matches is None:
            matches = editor.ask(
                "analysis",
                LINK,
                data,
                1800,
                lambda r: r["matches"] if isinstance(r["matches"], list) else None,
            )
            if matches is not None:
                editor.save(key, matches)
        for m in matches if isinstance(matches, list) else []:
            if not isinstance(m, dict) or not all(
                type(m.get(k)) is int and m[k] >= 0 for k in ("i", "j")
            ):
                continue
            try:
                a, rows = batch[m["i"]]
                b = rows[m["j"]]
            except IndexError:
                continue
            delta = m.get("delta", "")
            if not all(
                isinstance(m.get(k), str) and len(m[k]) >= 10
                for k in ("old", "new", "delta")
            ):
                continue
            if (
                len(
                    grams(a["title"] + a["body"][:200])
                    & grams(b["title"] + b["body"][:200])
                )
                >= 4
                and norm(m["old"]) in norm(b["body"])
                and norm(m["new"]) in norm(a["body"])
                and norm(m["old"]) != norm(m["new"])
                and supported(delta, a["title"] + a["body"] + b["title"] + b["body"])
                and re.search(UNCERTAIN.get(a["stage"], ""), delta)
                and "watch" not in a
            ):
                a["watch"] = {"delta": delta, "prior": b}
                if a["status"] != "UPDATE":
                    a["reason"] += "、過去本文と照合し進展を確認"
                a["status"] = "UPDATE"
                a["past"] = [b]
