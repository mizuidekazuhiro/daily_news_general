"""Offline daily, weekly and monthly reports from a reviewed export. No network."""
import argparse
import hashlib
import html
import json
import os
import sqlite3
from contextlib import closing
from collections import defaultdict
from datetime import datetime, timedelta, timezone, date
from pathlib import Path
from tempfile import NamedTemporaryFile

JST = timezone(timedelta(hours=9))
LABEL = {"daily":"日次", "weekly":"週次", "monthly":"月次"}


def window(kind, today):
    if kind == "daily":
        return today, today
    if kind == "weekly":
        end = today - timedelta(days=today.weekday()+1)
        return end - timedelta(days=6), end
    end = today.replace(day=1) - timedelta(days=1)
    return end.replace(day=1), end


def build(root, kind, today):
    start, end = window(kind, today)
    source = root / "approved.json"
    raw = source.read_bytes()
    snapshot = json.loads(raw)
    if (snapshot["as_of_jst"] != today.isoformat() or snapshot["complete"] is not True
            or date.fromisoformat(snapshot["from_jst"]) > start
            or not snapshot["version"] or not isinstance(snapshot["events"],list)):
        raise ValueError("Missing, stale or incomplete input")
    groups = {}
    for e in snapshot["events"]:
        if e["status"] != "Committed" or not e["project"] or not e["fact_key"] or not e["sources"]:
            raise ValueError("Unverified event")
        if not start <= date.fromisoformat(e["changed"]) <= end:
            continue
        key = e["project"], e["fact_key"]
        content = {k:e[k] for k in ("changed","name","country","company","stage","delta","hypothesis","next")}
        content.update(action=e.get("action",""), facts=e.get("facts",""),
                       capacity=e.get("capacity"), project=e["project"])
        old = groups.setdefault(key, (content, set()))
        if old[0] != content:
            raise ValueError("Conflicting records")
        old[1].update(e["sources"])

    result = ['<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
              '<style>body{font:16px/1.7 sans-serif;max-width:900px;margin:3em auto;padding:0 5%;overflow-wrap:anywhere}article{border-top:1px solid;padding:1em 0}small{color:#555}</style>',
              '<h1>'+LABEL[kind]+'　鉄鋼インテリジェンス</h1>',
              f'<p>{start} — {end}　{len(set(k[0] for k in groups))} 案件　{len(groups)} 事象</p>']
    health=snapshot.get("health",{})
    if health:
        result.append("<p>処理状況　対象 {} ／ 分析 {} ／ 保留 {} ／ エラー {}　{}</p>".format(
            *[html.escape(str(health.get(key,"不明"))) for key in ("candidates","processed","pending","errors","alerts")]))
    if not groups:
        result.append("<p>この期間の確定変化はありません。未確定分は集計対象外です。</p>")
    latest={}
    for item,_ in sorted(groups.values(),key=lambda pair:pair[0]["changed"]):
        old=latest.get(item["project"])
        if old and old["changed"]==item["changed"] and old["capacity"]!=item["capacity"]:
            raise ValueError("Competing capacity revisions")
        latest[item["project"]]=item
    by=defaultdict(set)
    for key,item in latest.items():
        if kind=="daily":
            stage=item["stage"]
            category=("延期・中止" if stage in ("delay","cancellation","cancelled") else
                      "投資決定" if stage=="approved" else "新規案件" if item["action"]=="create" else "進展・更新")
            by[category].add(key)
        elif kind=="weekly":
            by["企業　"+item["company"]].add(key)
            by["地域　"+item["country"]].add(key)
        else:
            by[" ／ ".join((item["country"],item["company"],item["stage"]))].add(key)
    result.append("<h2>"+{"daily":"新規案件と重要変化","weekly":"企業戦略と地域動向","monthly":"地域別投資と供給構造"}[kind]+"</h2>")
    for label,keys in sorted(by.items()):
        result.append("<p>"+html.escape(label)+"　"+str(len(keys))+"件　"+
                      " ／ ".join(html.escape(latest[k]["name"]) for k in sorted(keys))+"</p>")
    if kind!="daily":
        result.append("<h2>生産能力　年産トン</h2>")
        known=0
        for item in latest.values():
            c=item["capacity"]
            if not c or c.get("verified") is not True:
                continue
            if c["after"]-c["before"]!=c["net"] or c["stage"] not in ("計画","決定","建設中","稼働済"):
                raise ValueError("Capacity basis or stage")
            known+=1
            result.append("<p>"+html.escape(" ／ ".join(str(x) for x in (item["country"],item["name"],
                c["product"],c["furnace"],c["stage"],c["startup"],
                f'従前 {c["before"]:,} → 総量 {c["after"]:,}　純増 {c["net"]:+,}')))+"</p>")
        result.append(f"<p>比較可能 {known}件　未集計 {len(latest)-known}件。異なる段階は合算しません。</p>")
    result.append("<h2>"+{"daily":"変化・営業機会・要確認リスク","weekly":"商機、リスクと来週の確認","monthly":"製品需給・輸出入と商流への示唆"}[kind]+"</h2>")
    def order(pair):
        d = pair[0]
        return (d["country"],d["company"],d["stage"]) if kind=="monthly" else (d["changed"],d["company"])
    for data, refs in sorted(groups.values(), key=order, reverse=kind!="monthly"):
        e = {k:html.escape(str(v)) for k,v in data.items()}
        result += [f'<article><small>{e["changed"]}　{e["country"]}　{e["company"]}　{e["stage"]}</small>',
                   f'<h2>{e["name"]}</h2><p>{e["delta"]}</p><p>仮説　{e["hypothesis"]}</p>',
                   f'<p>確認事項　{e["next"]}</p><small>出典 {len(refs)}件　'+html.escape(' / '.join(sorted(refs)))+'</small></article>']
    result.append('<footer>入力照合用 SHA-256　'+hashlib.sha256(raw).hexdigest()+'</footer></html>')
    data = '\n'.join(result).encode()
    dest = root / (kind + "-" + str(end) + ".html")
    if dest.exists():
        if dest.read_bytes() != data:
            raise ValueError("Changed inputs for a published period; review before replacement")
        return dest
    with NamedTemporaryFile(dir=root, delete=False) as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    tmp = Path(f.name)
    try:
        os.link(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return dest


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("period", choices=LABEL)
    args = parser.parse_args()
    root = Path(os.environ["LOCALAPPDATA"]) / "CompanyIntelligence"
    today = datetime.now(JST).date()
    state = root / "queue.db"
    if not state.exists():
        raise RuntimeError("Writer has not run")
    with closing(sqlite3.connect(state, timeout=20)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS reports(period TEXT, day TEXT, state TEXT, at TEXT, PRIMARY KEY(period,day))")
        status = "failed"
        try:
            last = db.execute("SELECT state,finished FROM runs ORDER BY started DESC LIMIT 1").fetchone()
            if not last or last[0] != "ok" or datetime.fromtimestamp(last[1], JST).date()!=today:
                raise RuntimeError("Missed or failed run")
            doc=json.loads((root/"approved.json").read_text("utf8"))
            if doc["health"]["finished"] != last[1]:
                raise RuntimeError("Outdated export")
            print(build(root, args.period, today))
            status = "ok"
        finally:
            db.execute("INSERT OR REPLACE INTO reports VALUES(?,?,?,?)",
                       (args.period, str(today), status, datetime.now(JST).isoformat()))
            db.commit()
