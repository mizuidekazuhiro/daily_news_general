"""Bounded Notion reads. The archive is queried by issue date, never by creation order."""

import os
import time
from datetime import date, timedelta

import requests

from src.nikkei_ranking import check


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
                status = (props["Full Text Status"]["select"] or {}).get("name")
                if status == "rejected_navigation_text":
                    # The saver intentionally rejected this body. Never resurrect the
                    # scraped navigation text from the scoring input or Notion.
                    a["body"] = ""
                elif status in ("saved", "existing"):
                    a["body"] = src.get("text") or get_body(row["id"])
                else:
                    raise ValueError("notion_body_status")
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
