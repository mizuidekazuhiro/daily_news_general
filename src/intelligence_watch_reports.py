"""Local projections of watch proposals. Never combine these with confirmed volume."""
from collections import Counter
from datetime import timedelta
from html import escape
import json
from urllib.parse import urlsplit
from src.intelligence_watch_local import atomic


def link(a):
    url = a.get("url") or "https://app.notion.com/p/" + a["id"].replace("-","")
    if urlsplit(url).scheme != "https":
        return escape(a["title"])
    return '<a rel="noreferrer" href="' + escape(url) + '">' + escape(a["title"]) + '</a>'


def confirmed_section(records, start, end):
    if records is None:
        return "<p>確定イベント取得不能。件数不明。</p>"
    unique = {}
    for r in records:
        date = (r.get("EventDate") or "")[:10]
        if (r.get("ProcessingStatus") == "Committed" and r.get("Article") and r.get("Project")
                and r.get("EventId") and start <= date <= end):
            unique.setdefault(r["EventId"],r)
    entries = [escape(r["EventDate"])+"　"+link(dict(id=r["id"],title=r["Name"]))+
               "　"+escape(r.get("FactLevel") or "事実確度不明") for r in unique.values()]
    return "<h2>Notion 確定イベント　"+str(len(entries))+"</h2>事象日基準・案件と記事の紐付けあり<br>"+"<br>".join(entries)


def profiles(entities):
    yield "<h2>企業別の監視設定</h2>併記された企業・検索語は確認候補。資本関係や別名は未確定。"
    for row in entities:
        yield "<details><summary>"+escape(row["watch"]+"　"+row["name"])+"</summary>"
        for key,caption in (("registered_terms","登録名"),("active_queries","既存の検索"),
                            ("query_terms","照合前の語句"),("search_review","検索案・未実行"),
                            ("conflict","同名注意"),("co_mentions","共起企業"),("tags","関連語")):
            values = [v[0] if isinstance(v,(list,tuple)) else v for v in row[key]]
            yield escape(caption+"　"+(" / ".join(values) or "なし"))+"<br>"
        for item in row["evidence"]:
            yield escape(item["date"] or "")+"　"+link(item)+"<br>"
        yield "</details>"


def publish(root, db, stats, now, cfg, confirmed=None):
    outputs = []
    for label, name, days in (("日次","daily",1),("週次","weekly",7),("月次","monthly",30)):
        start = str(now.date()-timedelta(days=days-1))
        # The daily morning issue includes yesterday's late articles.
        start = str(now.date()-timedelta(days=1)) if days == 1 else start
        rows = db.execute("""SELECT c.*,a.doc,a.result,a.received FROM candidates c JOIN archive a USING(uid)
          WHERE c.state IN ('proposal','legacy','mention') AND a.dirty=0
          AND (substr(json_extract(a.doc,'$.published'),1,10)>=? OR substr(a.received,1,10)>=?)
          ORDER BY a.received DESC""",(start,start))
        groups = {}
        for row in rows:
            a, r = json.loads(row["doc"]), json.loads(row["result"])
            groups.setdefault(row["digest"],[]).append((row,a,r))
        html = ['<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
                '<style>body{max-width:940px;padding:4%;margin:auto;font:16px/1.7 sans-serif;color:#161616}a{color:inherit}h2,article{border-top:1px solid #bbb;padding:10px 0}small{color:#555}article{overflow-wrap:anywhere}</style>',
                '<a href="daily.html">日次</a>　<a href="weekly.html">週次</a>　<a href="monthly.html">月次</a>',
                f'<h1>企業監視　{label}</h1>{start} 〜 {now:%Y-%m-%d %H:%M} JST　公表日または保存日',
                f'<p>新着 {stats["new_articles"]}　新規候補 {stats["added"]}　照合待ち {stats["queue"]}　保留累計 {stats["pending"]}</p>',
                '<p>取得・処理状況　'+escape(str(stats["errors"] + stats["alerts"]) if stats["errors"] or stats["alerts"] else '正常')+'</p>',
                '<p>監視候補と確定イベントを分離。投資額・能力・純増は合計しない。取引関係は未確認。</p>']
        html.append(confirmed_section(confirmed,start,str(now.date())))
        html.extend(profiles(stats.get("entities", [])))
        html.append("<h2>監視候補・情報源</h2>")
        for key, record in stats["sources"].items():
            label_text = stats.get("feeds",{}).get(key,key)
            result = "間隔内・取得省略" if record.get("skipped") else f'受信 {record["rows"]} / 新着 {record["new"]}'
            html.append(f'<small>{escape(label_text)}　{result}</small>　')
        owners, topics = Counter(), Counter()
        sections = {}
        for group in groups.values():
            row,a,r = group[0]
            owners.update(cfg.people[k]["Name"] for k in r["entities"] if k in cfg.people)
            topics.update(x for x in r["reasons"] if x in cfg.topics)
            if row["state"]=="mention":
                section = "重点企業・軽微な言及"
            elif r["decision"]=="check_identity":
                section = "企業・案件の同定待ち"
            elif r["early"]:
                section = "初期兆候・事業化の確認"
            elif "T1" in r["paths"]:
                section = "重点企業の動き"
            elif r["links"]:
                section = "既存案件の続報候補"
            elif r["primary"]=="T2":
                section = "重点市場・競合投資の確認"
            elif r["primary"]=="T3":
                section = "新規探索・営業／投資仮説の調査対象"
            else:
                section = "旧経路の選定・処理済み"
            info = "　".join([a["published"] or "公表日不明", "/".join(r["paths"]),r["importance"],
                    r["stage"] or "段階未確認",str(a["source"]), "再確認案 "+(r["next_check"] or "未定")])
            tags = " ・ ".join(r["tags"])
            parts = [escape(info),link(a),escape(tags), "旧経路処理済" if row["state"]=="legacy" else "未確定"]
            for _,other,_ in group[1:]:
                parts.append(link(other))
            sections.setdefault(section,[]).append("<article>"+"<br>".join(parts)+"</article>")
        html += ["<h2>企業別・重点分野別の記事候補</h2>",
                 escape("　".join(f"{s} {n}" for c in (owners,topics) for s,n in c.most_common())) or "該当なし"]
        if days>1:
            html.append("<p>次の確認　設備契約・稼働時期・競合の対象製品・輸入代替の条件を原文で照合。未確認の商機とリスクは仮説として扱う。</p>")
        if not sections:
            html.append("集計保留" if stats["errors"] else "対象期間の新しい候補なし")
        for title,items in sections.items():
            html.extend([f"<h2>{title}　{len(items)}</h2>",*items])
        html.append("</html>")
        path = root/(name+".html")
        atomic(path,"".join(html))
        outputs.append(path.name)
    return outputs
