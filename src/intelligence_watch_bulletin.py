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


def question_links(p):
    # One Notion text run per distinct article, including all question numbers.
    groups={}
    for number,uid in p.get("links",[]):
        if re.fullmatch("[a-f0-9-]{32,36}",uid):
            groups.setdefault(uid,[]).append(str(number))
    return [text("　問"+",".join(numbers)+"の資料候補",uid)
            for uid,numbers in groups.items() if len(",".join(numbers))<1800]


def publication_url(url):
    # The block API returns query-space as %20. Preserve literal plus in paths
    # and percent-encoded plus in parameters. Never normalize manual edits.
    path, sep, rest = url.partition("?")
    query, fragment, tail = rest.partition("#")
    return path + sep + query.replace("+", "%20") + fragment + tail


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
            or stats["unprocessed"]> (stats.get("queue",0) if "platform" in stats else 0)
            or stats.get("platform",{}).get("current",0) or stats["mode"] != "READ_ONLY_LOCAL"):
        raise ValueError("Require fresh complete scan")
    if "selection" in stats:
        return selection_report(stats, records, today)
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


def public_summary(root, today):
    """Only typed counters from the separate publisher job may enter the managed paragraph."""
    path=root/"public"/"status.json"
    if not path.exists():
        return ""
    try:
        if path.stat().st_size>64000:
            raise ValueError("size")
        info=json.loads(path.read_text("utf8"))["summary"]
        stamp=datetime.fromtimestamp(info["start"],JST)
        if not 0<=(today-stamp.date()).days<=1:
            return "\n公式資料　定期処理の結果が古いため、稼働履歴を確認。"
        for key in ("documents","linked","questions","changes","waiting","failed","today","week","month"):
            if type(info[key])!=int or not 0<=info[key]<10**9:
                raise ValueError("count")
        return (f'\n公式資料　{stamp:%m/%d %H:%M}時点　本文抽出{info["documents"]}件、'
                f'調査候補{info["linked"]}件／{info["questions"]}テーマ。取得待ち{info["waiting"]}件、'
                f'制限・障害{info["failed"]}件。\n資料の本文改訂候補　当日{info["today"]}件・'
                f'直近7日{info["week"]}件・月初来{info["month"]}件。過去資料の初回収録は除外。'
                '事業進捗は未確定。監視PCの public › research.html に出典と差分。')
    except (ValueError,TypeError,KeyError,OverflowError,OSError):
        return "\n公式資料　集計を確認できません。"


def snapshot(root, today):
    with closing(sqlite3.connect((root/"watch.db").as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        stats = json.loads(db.execute("SELECT report FROM runs ORDER BY started DESC LIMIT 1").fetchone()[0])
        if stats["started"] != json.loads((root/"watch-run.json").read_text("utf8"))["started"]:
            raise RuntimeError("Run changed")
        if "selection" in stats:
            rows=db.execute("""SELECT s.*,a.doc,d.detail FROM selection s JOIN archive a USING(uid)
                LEFT JOIN reading d USING(uid) WHERE a.dirty=0 AND s.day BETWEEN ? AND ?
                AND NOT EXISTS (SELECT 1 FROM selection_queue q WHERE q.uid=s.uid)
                ORDER BY s.score DESC,s.urgent DESC,s.day DESC,s.uid""",
                (str(min(today.replace(day=1),today-timedelta(days=6))),str(today)))
            parts=render(stats,rows,today)
            message=public_summary(root,today)
            if message:
                for part in parts:
                    if part["text"]["content"].startswith("今回の取得 "):
                        part["text"]["content"]+=message
            return parts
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
        from src.intelligence_watch_ops import observe,finish
        record = {"time":now.isoformat(), "ok":False,"sha":conf["release"]}
        try:
            parts = snapshot(root, now.date())
            try:
                note=observe(root,now,conf["release"])
                if len(parts)<100:
                    parts.append(text(note))
            except Exception as exc:
                record["monitor"]=type(exc).__name__
            record["changed"] = sync(folder/"status.json", conf, parts, request, request)
            if conf.get("digest_enabled"):
                from src.intelligence_watch_digest import publish
                record["digest"]=publish(root,token,now)
            record["ok"] = not record.get("digest",{}).get("errors")
        except Exception as exc:
            record["error"] = type(exc).__name__
        try:
            finish(root,now,conf["release"],record)
        except Exception as exc:
            record["maintenance"]=type(exc).__name__
        record["elapsed"]=(datetime.now(JST)-now).total_seconds()
        with (folder/"runs.jsonl").open("a",encoding="utf8") as log:
            log.write(json.dumps(record)+"\n")
        return 0 if record["ok"] else 2




def selection_report(stats,records,today):
    """The target is one managed paragraph. Bound its size, never the underlying selection."""
    if stats["selection"]["pending"] and stats.get("platform",{}).get("current")!=0:
        raise ValueError("Selection is incomplete")
    from collections import Counter
    rows=list(records)
    current=[r for r in rows if r["day"]==str(today)]
    selected=[r for r in rows if r["selected"]]
    daily=[r for r in current if r["selected"]]
    meta={r["uid"]:json.loads(r["info"]) for r in rows}
    notes=stats["selection"].get("notes",{})
    def rank(row):
        x=meta[row["uid"]]
        return (row["uid"] not in notes,not ("focus" in x["headline"] or "R01" in x["paths"]),
                -row["score"],-row["urgent"],-int(row["day"].replace("-","")),row["uid"])
    selected.sort(key=rank)
    # Collapse repeated reports only for the digest. A different day, a different
    # monetary figure or a different project is a separate entry.
    clusters={}
    for row in selected:
        x=meta[row["uid"]]
        money=[v for e in x["events"] if e["paragraph"] for v in e["values"]
               if re.search(r"[$€₹]|ドル|ユーロ|ルピー",v)]
        key=row["grouping"]
        if len(x["projects"])==1 and money:
            key=(row["day"],x["projects"][0]["project"],tuple(sorted(set(money))),x["early"])
        clusters.setdefault(key,[]).append(row)
    siblings={r["uid"]:cluster for cluster in clusters.values() for r in cluster}
    used=set()
    parts=[]
    def heading(label):
        parts.append(text("\n"+label+"\n",bold=True))
    def show(r):
        a=json.loads(r["doc"])
        uid=r["uid"]
        if not re.fullmatch(r"[0-9a-fA-F]{8}(?:-?[0-9a-fA-F]{4}){3}-?[0-9a-fA-F]{12}",uid):
            return
        x=meta[uid]
        title=" ".join(re.sub(r"</?(?:b|strong|em)>","",html.unescape(a["title"]),flags=re.I).split())[:112]
        if not title:
            return
        parts.append(text(f'{r["day"][5:]}　{r["score"]}点　{title}\n',uid))
        reports=siblings[uid]
        used.update(v["grouping"] for v in reports)
        if len(reports)>1:
            parts.append(text(f'同一報道の可能性　{len(reports)}出典。内訳は全候補に保存。\n'))
        detail=json.loads(r["detail"] or "{}")
        if uid in notes or detail.get("checked") and detail.get("note"):
            parts.append(text("個別検証　"+(notes.get(uid) or detail["note"])[:350]+"\n"))
        elif x["events"]:
            facts=[]
            for e in x["events"]:
                if e["role"]=="background" or e["shared"] or not e["values"] or not e["paragraph"]:
                    continue
                v=" ".join(e["values"][:3])
                if not facts or e["site"]:
                    facts.append((e["site"]+" "+v).strip())
            if facts:
                parts.append(text("本文の数値候補　"+" ／ ".join(dict.fromkeys(facts))[:210]+"\n"))
    research=stats.get("platform",{})
    links=question_links(research)
    sources=len({r[2] for r in research.get("references",[])})
    chunks_needed=(len(research.get("brief",""))+899)//900
    # Share the 100-run display budget. The underlying selection is unaffected.
    section_budget=max(20,min(68,78-len(links)-sources-chunks_needed)) if "platform" in stats else 80
    def section(label,predicate,limit):
        heading(label)
        before=len(used)
        for r in selected:
            if len(used)-before>=limit or len(parts)>=section_budget:
                break
            if r["grouping"] not in used and predicate(r,meta[r["uid"]]):
                show(r)
        if len(used)==before:
            parts.append(text("追加表示なし\n"))
    parts.append(text(f'{today:%Y年%m月%d日}　監視候補・未確定　公表日基準\n',bold=True))
    parts.append(text(f'本日 {len(current)}記事　候補 {len(daily)}　旧条件外から {sum(not r["legacy"] for r in daily)}　'
                      f'要照合 {sum(r["directive"]=="review" for r in daily)}\n'))
    recent=str(today-timedelta(days=1))
    section("01　今日の最重要情報",lambda r,x:r["day"]==str(today) and (r["uid"] in notes or x["band"]>=3),5)
    section("02　重要な続報",lambda r,x:r["day"]>=recent and x["projects"],5)
    section("03　営業・投資の手掛かり",lambda r,x:r["day"]>=recent and (x["investment"] or "R07" in x["paths"]),5)
    section("04　リスク・初期兆候",lambda r,x:r["day"]>=recent and ("risk" in x["terms"] or x["early"]),5)
    section("05　その他の関連情報",lambda r,x:r["day"]==str(today),14)
    for label,start in (("直近7日",today-timedelta(days=6)),("月初来",today.replace(day=1))):
        period=[r for r in selected if r["day"]>=str(start)]
        topics=Counter(k for r in period for k in meta[r["uid"]]["paths"])
        projects=Counter(k["project"] for r in period for k in meta[r["uid"]]["projects"])
        heading(f'{label}　候補 {len(period)}記事　続報先候補 {len(projects)}案件')
        parts.append(text(f'重点製品 {topics["R03"]}　設備・操業 {topics["R05"]}　価格・需給等 {topics["R06"]}　資本・提携 {topics["R07"]}（重複あり）\n'))
        if projects:
            k,n=projects.most_common(1)[0]
            if re.fullmatch(r"[0-9a-f-]{32,36}",k):
                parts.append(text(f'関連報道が多い案件候補　{n}記事\n',k))
    heading("06　全候補")
    parts.append(text("監視PCの CompanyIntelligence › watch › daily.html から期間別の全件へ。個別検証、重点見出し・企業、点数、優先区分、公表日、記事ID順。\n"))
    heading("07　除外・確認待ち")
    parts.append(text(f'本日保留・対象外 {len(current)-len(daily)}　抽出監査 {stats["selection"]["samples"]}件（全期間）　監視PCの selection.html を参照。\n'))
    heading("08　本文の取得状況")
    b=stats["body"]
    parts.append(text(f'今回の取得 {b["fetched"]}　検索済み累計 {b["searched"]}（部分含む）　待ち {b["pending"]}　失敗 {b["failed"]}　AI精読なし。金額・能力は合算対象外。'))
    if "platform" in stats:
        p=stats["platform"]
        if p["history"]:
            parts.insert(1,text(f'過去 {p["history"]}件を再評価中。期間集計は処理済み分のみの暫定値です。\n'))
        heading("09　継続調査 ｜ 根拠候補")
        value=p.get("brief","集計未完了")
        chunks=[value[i:i+900] for i in range(0,len(value),900)]
        if len(parts)+len(chunks)>98:
            chunks=[f"調査 {p.get('topics',0)} 件。掲載枠を超えたため監視PCの research.html で全件を参照。"]
        parts.extend(text(chunk) for chunk in chunks)
        grouped={}
        for number,label,url in p.get("references",[]):
            if re.fullmatch(r"https://[A-Za-z0-9.-]+/[^\s]{1,1700}",url):
                grouped.setdefault((label,url),[]).append(str(number))
        for (label,url),numbers in grouped.items():
            if len(parts)<100:
                ref=text("\n問"+",".join(numbers)+"　"+label)
                ref["text"]["link"]={"url":publication_url(url)}
                parts.append(ref)
        if len(parts)+len(links)>100 and len(parts)<100:
            parts.append(text("\n全テーマの出典は監視PCの research.html に掲載。"))
        parts.extend(links[:max(0,100-len(parts))])
    if len(parts)>100:
        raise ValueError("Block budget exceeded")
    return parts


if __name__ == "__main__":
    raise SystemExit(main())
