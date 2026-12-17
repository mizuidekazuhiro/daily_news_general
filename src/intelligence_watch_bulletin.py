"""One managed report block. Never expose a Notion credential to the report builder."""
from contextlib import closing
from datetime import datetime, timezone, timedelta
import hashlib
import html
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
from uuid import UUID

from src.intelligence_queue import exclusive

JST = timezone(timedelta(hours=9))


def text(value, uid=None, bold=False):
    body = {"content": value}
    if uid:
        body["link"] = {"url": "https://app.notion.com/p/" + UUID(uid).hex}
    return {"type": "text", "text": body, "annotations": {"bold": bold}}


def digest(parts):
    if any(x["type"] != "text" for x in parts):
        raise ValueError("Unexpected block content")
    # Notion can coalesce or split adjacent runs with equal formatting.
    values = []
    for part in parts:
        styles = {k:v for k,v in part.get("annotations",{}).items() if v and v != "default"}
        key = (part["text"].get("link") or None, styles)
        if not values or values[-1][1] != key:
            values.append(["", key])
        values[-1][0] += part["text"]["content"]
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def render(stats, records, today):
    finished = datetime.fromisoformat(stats["finished"]).astimezone(JST)
    if (finished.date() != today or not stats["ok"] or stats["errors"] or stats["cached"]
            or stats["unprocessed"] or stats["mode"] != "READ_ONLY_LOCAL"):
        raise ValueError("Require fresh complete scan")
    result = [text(f"{finished:%Y年%m月%d日 %H:%M} JST　未確定の監視候補\n", bold=True)]
    alerts = len(stats.get("alerts", []))
    result.append(text(f"新着 {stats['new_articles']}記事　企業確認 {stats['states'].get('企業確認待ち',0)}件"
                       f"　注意 {alerts}件\n公表日基準。設備能力・投資額は未集計。"))
    items = []
    used = set()
    order = {"続報候補": 0, "分析済み": 1, "一次判定済み":1, "追加根拠待ち": 2}
    if "body" in stats:
        b=stats["body"]
        result.append(text(f"\n保存本文検索 {b['searched']}件（一部取得を含む累計）　今回取得 {b['fetched']}件　"
                           f"取得待ち {b['pending']}件　失敗 {b['failed']}件　外部AI精読 0件"))
    for row in records:
        if row["state"] not in order or not re.fullmatch(r"[0-9a-fA-F-]{32,36}", row["uid"]):
            continue
        article, verdict = json.loads(row["doc"]), json.loads(row["result"])
        date = (article.get("published") or "")[:10]
        if not date or date > str(today) or not article["title"]:
            continue
        if verdict["decision"] in ("outside", "suppressed", "check_identity"):
            continue
        key = (row["project"] or row["digest"])
        detail = json.loads(row["detail"] or "{}") if "detail" in row.keys() else {}
        rank = (not detail.get("checked",False),order[row["state"]], row["priority"], -int(date.replace("-", "")), row["uid"])
        items.append((rank, date, key, row, article, verdict))
    for label, start in [("日次", today-timedelta(days=1)), ("週次", today-timedelta(days=6)),
                         ("月初来", today.replace(day=1))]:
        subset = [r for r in sorted(items) if r[1] >= str(start)]
        projects = {r[3]["project"] for r in subset if r[3]["state"] == "続報候補"}
        signals = {r[3]["digest"] for r in subset if r[5]["early"]}
        result.append(text(f"\n\n{label}　{start:%m/%d} 〜 {today:%m/%d}\n", bold=True))
        result.append(text(f"続報 {len(projects)}案件　初期兆候 {len(signals)}記事　候補 {len({x[2] for x in subset})}組\n"))
        count = 0
        featured = set()
        for _, date, key, row, article, verdict in subset:
            entities = set(verdict.get("entities", []))
            if key in used or (not row["project"] and featured.intersection(entities)):
                continue
            featured.update(entities)
            used.add(key)
            group = "初期兆候" if verdict["early"] else ("続報" if row["project"] else verdict["primary"] or "確認")
            title = " ".join(re.sub(r"</?(?:b|strong|em)>", "", html.unescape(article["title"]), flags=re.I).split())[:112]
            result.append(text(f"\n{date[5:]}　{group}　", bold=True))
            result.append(text(title, row["uid"]))
            if row["project"]:
                result.append(text("　前回の記録", row["project"]))
            detail = json.loads(row["detail"] or "{}") if "detail" in row.keys() else {}
            task = ("L"+str(detail["level"])+("・個別検証　" if detail.get("checked") else "・機械抽出　")+detail["note"]) if detail else row["task"]
            if detail.get("previous"):
                result.append(text("　先行記事",detail["previous"]))
            result.append(text("\n"+task+"\n"))
            count += 1
            if count >= 4:
                break
        if not count:
            result.append(text("上記以外の候補なし" if subset else "期間内の対象なし"))
    result.append(text("\n同じ案件・同日同表題はまとめ、各期間最大4組を抜粋。初期兆候を含む。"))
    return result


def snapshot(root, today):
    with closing(sqlite3.connect((root/"watch.db").as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        stats = json.loads(db.execute("SELECT report FROM runs ORDER BY started DESC LIMIT 1").fetchone()[0])
        if stats["started"] != json.loads((root/"watch-run.json").read_text("utf8"))["started"]:
            raise RuntimeError("Run changed")
        extra = "d.detail" if "body" in stats else "NULL"
        join = "LEFT JOIN reading d USING(uid)" if "body" in stats else ""
        rows = db.execute(f"""SELECT w.uid, w.project, w.state, w.priority, w.task, a.digest, a.doc, a.result,{extra} AS detail
                          FROM worklist w JOIN archive a USING(uid) {join}
                          WHERE substr(json_extract(a.doc,'$.published'),1,10)>=?""",
                          (str(min(today.replace(day=1),today-timedelta(days=6))),))
        return render(stats, rows, today)


def save(path, value):
    tmp = path.with_suffix(".next")
    tmp.write_text(json.dumps(value, ensure_ascii=False), "utf8")
    tmp.replace(path)


def sync(path, target, desired, read, write):
    prior = json.loads(path.read_text("utf8"))
    if prior["block"] != target["block"]:
        raise RuntimeError("Wrong destination")
    def current():
        b = read()
        if (b["id"] != target["block"] or b["parent"].get("page_id") != target["page"]
                or b["type"] != "paragraph" or b.get("archived") or b.get("in_trash")
                or b.get("has_children")):
            raise ValueError("Unmanaged block")
        return digest(b["paragraph"]["rich_text"])
    live, after = current(), digest(desired)
    if live not in (prior["last"], prior.get("pending")):
        raise RuntimeError("Manual edit")
    changed = live != after
    if changed:
        old = read()["paragraph"]["rich_text"]
        if digest(old)!=live:
            raise RuntimeError("Changed while saving")
        history = path.parent/"history"
        history.mkdir(exist_ok=True)
        save(history/(live+".json"), old)
        save(path, dict(block=target["block"], last=live, pending=after))
        try:
            write(desired)
        except Exception:
            if current() != after:
                raise
        if current() != after:
            raise RuntimeError("Failed read-back")
    save(path, dict(block=target["block"], last=after))
    return changed


def main():
    import requests
    root = Path(os.environ["LOCALAPPDATA"])/"CompanyIntelligence"/"watch"
    folder = root/"bulletin"
    conf = json.loads((folder/"target.json").read_text("utf8"))
    if (os.name != "nt" or conf["host"] != socket.gethostname() or os.getenv("CI")
            or os.getenv("GITHUB_ACTIONS")):
        raise ValueError("Wrong host")
    token = os.environ.pop("WATCH_PUBLISH_KEY")
    path = "https://api.notion.com/v1/blocks/" + str(UUID(conf["block"]))
    def request(data=None):
        result = requests.request("GET" if data is None else "PATCH", path,
                                  headers={"Authorization":"Bearer "+token, "Notion-Version":"2025-09-03"},
                                  json=None if data is None else {"paragraph":{"rich_text":data}},
                                  timeout=30, allow_redirects=False)
        if result.status_code != 200:
            raise RuntimeError("Report transport")
        return result.json()
    with exclusive(folder):
        now = datetime.now(JST)
        record = {"time":now.isoformat(), "ok":False}
        try:
            parts = snapshot(root, now.date())
            record["changed"] = sync(folder/"status.json", conf, parts, request, request)
            record["ok"] = True
        except Exception as exc:
            record["error"] = type(exc).__name__
        with (folder/"runs.jsonl").open("a",encoding="utf8") as log:
            log.write(json.dumps(record)+"\n")
        return 0 if record["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
