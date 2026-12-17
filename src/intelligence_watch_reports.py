"""Local projections of watch proposals. Never combine these with confirmed volume."""
from collections import Counter
from datetime import timedelta
from html import escape
import json
from urllib.parse import urlsplit
from src.intelligence_watch_local import atomic
from src.intelligence_watch_cases import action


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
                            ("conflict","同名注意"),("co_mentions","共起企業"),("tags","関連語"),
                            ("cases","登録済み照合案件"),("origins","開示・情報源候補")):
            values = [v[0] if isinstance(v,(list,tuple)) else v for v in row[key]]
            yield escape(caption+"　"+(" / ".join(values) or "なし"))+"<br>"
        for item in row["evidence"]:
            yield escape(item["date"] or "")+"　"+link(item)+"<br>"
        yield "</details>"


def publish(root, db, stats, now, cfg, confirmed=None, projects=None):
    projects = projects or {}
    outputs = []
    selection="selection" in stats
    if selection:
        audit_view(root,db,now.date())
        outputs.append("selection.html")
    for label, name, days in (("日次","daily",1),("週次","weekly",7),("月次","monthly",30)):
        start = str(now.date()-timedelta(days=days-1))
        # The daily morning issue includes yesterday's late articles.
        start = str(now.date()-timedelta(days=1)) if days == 1 else start
        if days==30:
            start=str(now.date().replace(day=1))
        rows = db.execute("""SELECT c.*,a.doc,a.result,a.received FROM candidates c JOIN archive a USING(uid)
          WHERE c.state IN ('proposal','legacy','mention') AND a.dirty=0
          AND substr(json_extract(a.doc,'$.published'),1,10) BETWEEN ? AND ?
          ORDER BY a.received DESC""",(start,str(now.date())))
        groups = {}
        keys=dict(db.execute("SELECT uid,grouping FROM selection WHERE day BETWEEN ? AND ?",(start,str(now.date())))) if selection else {}
        for row in rows:
            a, r = json.loads(row["doc"]), json.loads(row["result"])
            groups.setdefault(keys.get(row["uid"],row["uid"]) if selection else row["digest"],[]).append((row,a,r))
        html = ['<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
                '<style>body{max-width:940px;padding:4%;margin:auto;font:16px/1.7 sans-serif;color:#161616}a{color:inherit}h2,article{border-top:1px solid #bbb;padding:10px 0}small{color:#555}article{overflow-wrap:anywhere}</style>',
                '<a href="daily.html">日次</a>　<a href="weekly.html">週次</a>　<a href="monthly.html">月次</a>',
                f'<h1>企業監視　{label}</h1>{start} 〜 {now:%Y-%m-%d %H:%M} JST　保存された公表日基準',
                f'<p>今回の取得差分 {stats["new_articles"]}　新規候補 {stats["added"]}　照合待ち {stats["queue"]}　候補保存 {stats["pending"]}</p>',
                '<p>取得・処理状況　'+escape(str(stats["errors"] + stats["alerts"]) if stats["errors"] or stats["alerts"] else '正常')+'</p>',
                '<p>監視候補と確定イベントを分離。投資額・能力・純増は合計しない。取引関係は未確認。</p>']
        if selection:
            if "platform" in stats:
                html.append(f'<p>共通候補 {stats["platform"]["intake"]}件。上記の候補保存は旧経路。再評価中は期間集計も暫定。</p>')
                html.append('<details><summary>継続調査</summary><pre style="white-space:pre-wrap">'+
                            escape(stats["platform"].get("brief",""))+'</pre></details>')
            html.extend(ranked(db,start,str(now.date()),stats["selection"]))
        states = {x["uid"]:x for x in db.execute("SELECT * FROM worklist")} if "states" in stats else {}
        html.append("<h2>01　優先して確認</h2>")
        featured = []
        details = {k:json.loads(v) for k,v in db.execute("SELECT uid,detail FROM reading")} if "body" in stats else {}
        if "body" in stats:
            b=stats["body"]
            html.append(f"<p>今回の保存ページ読取 {b['fetched']}　失敗 {b['failed']}　待ち {b['pending']}　累計本文検索 {b['searched']}（部分含む）　定時AI精読なし</p>")
        for group in groups.values():
            row,a,r = group[0]
            detail=details.get(row["uid"],{})
            if detail.get("checked") and len(featured)<5:
                key=states[row["uid"]]["project"] or row["uid"]
                if key not in featured:
                    featured.append(key)
                    html.append('<p><a href="#n'+escape(row["uid"])+'">L'+str(detail["level"])+'</a>　'+escape(detail["note"])+'</p>')
        for group in groups.values():
            if len(featured)>=5:
                break
            row,a,r = group[0]
            case = states.get(row["uid"])
            if case and case["state"]=="続報候補":
                p = projects.get(case["project"])
                if p and case["project"] not in featured:
                    featured.append(case["project"])
                    html.append('<a href="#n'+escape(row["uid"])+'">'+escape(p["name"])+"</a>　"+
                                escape(action(r))+"<br>")
            if len(featured)>=5:
                break
        if not featured:
            html.append("障害のため判定保留" if stats["errors"] else "優先表示する続報候補なし")
        html.append(confirmed_section(confirmed,start,str(now.date())))
        if days>1 and "states" in stats:
            prior_end=now.date().replace(day=1) if days==30 else now.date()-timedelta(days=6)
            prior_start=(prior_end-timedelta(days=1)).replace(day=1) if days==30 else prior_end-timedelta(days=7)
            def volume(a,b):
                return db.execute("""SELECT count(distinct digest) FROM archive JOIN worklist USING(uid)
                   WHERE substr(json_extract(doc,'$.published'),1,10) BETWEEN ? AND ?
                   AND state NOT IN ('重複','除外')""",(str(a),str(b))).fetchone()[0]
            html.append("<h2>期間比較</h2>"+("月初来・前月全期間" if days==30 else "直近7日・前の7日")+
                        f'　公表日基準の候補 {volume(start,now.date())} 件 ／ {volume(prior_start,prior_end-timedelta(days=1))} 件。')
            html.append("取得範囲・評価済み履歴に差があるため増減率は算出しません。")
        html.extend(profiles(stats.get("entities", [])))
        html.append("<h2>監視候補・情報源</h2>")
        for key, record in stats["sources"].items():
            label_text = stats.get("feeds",{}).get(key,key)
            result = "間隔内・取得省略" if record.get("skipped") else f'受信 {record["rows"]} / 新着 {record["new"]}'
            html.append(f'<small>{escape(label_text)}　{result}</small>　')
        owners, topics, areas, stages = Counter(), Counter(), Counter(), Counter()
        area = {r["TagName"] for r in cfg.rules if r.get("RuleType")=="country"}
        sections = {}
        for group in groups.values():
            row,a,r = group[0]
            owners.update(cfg.people[k]["Name"] for k in r["entities"] if k in cfg.people)
            topics.update(x for x in r["reasons"] if x in cfg.topics)
            areas.update(area.intersection(r["tags"]))
            if r["stage"]:
                stages[r["stage"]]+=1
            case=states.get(row["uid"])
            if case and case["state"]=="続報候補":
                section="02　既存案件の進捗候補"
            elif row["state"]=="mention":
                section = "重点企業・軽微な言及"
            elif r["decision"]=="check_identity":
                section = "09　同定と確認事項"
            elif r["early"]:
                section = "08　初期兆候・事業化の確認"
            elif r["stage"] in ("中止","延期"):
                section = "06　事業リスクの確認"
            elif "T1" in r["paths"]:
                section = "03　重点企業の動き"
            elif r["links"]:
                section = "既存案件の参考資料"
            elif r["stage"] in ("着工","正式契約候補"):
                section = "04　営業機会の調査"
            elif r["stage"]=="投資決定":
                section = "05　投資・協業の調査"
            elif r["primary"]=="T2":
                section = "重点市場・競合投資の確認"
            elif r["primary"]=="T3":
                section = "07　新規探索・事業主体の確認"
            else:
                section = "旧経路の選定・処理済み"
            info = "　".join([a["published"] or "公表日不明", "/".join(r["paths"]),r["importance"],
                    r["stage"] or "段階未確認",str(a["source"]), "再確認案 "+(r["next_check"] or "未定")])
            tags = " ・ ".join(r["tags"])
            parts = [escape(info),link(a),escape(tags), "旧経路処理済" if row["state"]=="legacy" else "未確定"]
            if case:
                item = details.get(row["uid"],{})
                note = ("L"+str(item["level"])+"　"+item["note"]) if item else "次の確認　"+case["task"]
                parts += [escape(case["state"]+"　"+case["reason"]),escape(note)]
                p=projects.get(case["project"])
                if p:
                    parts.append(link(dict(id=case["project"],title=p["name"])))
                    parts.append("前回記録　"+escape((p["facts"] or "未記録")[:230]))
            for _,other,_ in group[1:]:
                parts.append(link(other))
            sections.setdefault(section,[]).append('<article id="n'+escape(row["uid"])+'">'+"<br>".join(parts)+"</article>")
        html += ["<h2>企業別・重点分野別の記事候補</h2>",
                 escape("　".join(f"{s} {n}" for c in (owners,topics,areas,stages) for s,n in c.most_common())) or "該当なし"]
        if days>1:
            html.append("<p>次の確認　設備契約・稼働時期・競合の対象製品・輸入代替の条件を原文で照合。未確認の商機とリスクは仮説として扱う。</p>")
        if not sections:
            html.append("集計保留" if stats["errors"] else "対象期間の新しい候補なし")
        if days==30:
            html.append("<p>国・製品別の純増と投資額は構造化された根拠が不足し不明。今後3〜12カ月は実出荷、既設ラインの停止、原料の調達港、現地化による代替範囲を確認。</p>")
        for title,items in sorted(sections.items()):
            html.extend([f"<h2>{title}　{len(items)}</h2>",*items])
        html.append("<h2>10　監視状況・全期間</h2>"+escape("　".join(f"{k} {v}" for k,v in stats.get("states",{}).items())))
        html.append("</html>")
        path = root/(name+".html")
        atomic(path,"".join(html))
        outputs.append(path.name)
    return outputs


def ranked(db,start,end,s):
    rows=db.execute("""SELECT s.*,a.doc FROM selection s JOIN archive a USING(uid)
        WHERE a.dirty=0 AND s.day BETWEEN ? AND ? AND s.selected
        AND NOT EXISTS (SELECT 1 FROM selection_queue q WHERE q.uid=s.uid)
        ORDER BY s.score DESC,s.urgent DESC,s.day DESC,s.uid""",(start,end)).fetchall()
    yield f'<h2>選定結果　{len(rows)}記事</h2><p>旧条件外から追加 {sum(not r["legacy"] for r in rows)}　再評価待ち {s["pending"]}　<a href="selection.html">見逃し監査・保留一覧</a></p>'
    yield '<p>点数 → 優先区分 → 公表日 → ID順。上位5組の後に全候補を収録。以下の従来集計とは重複あり。</p>'
    groups={}
    for row in rows:
        groups.setdefault(row["grouping"],[]).append(row)
    for i,group in enumerate(groups.values()):
        if i==5:
            yield '<details><summary>残りの候補をすべて表示</summary>'
        r=group[0]
        x=json.loads(r["info"])
        yield '<article>'+escape(f'{r["day"]}　{r["score"]}点　{x["match"]}　{x["coverage"]}')+'<br>'
        for item in group:
            yield link(json.loads(item["doc"]))+'<br>'
            if item["uid"] in s.get("notes",{}):
                yield '<strong>個別検証　</strong>'+escape(s["notes"][item["uid"]])+'<br>'
        yield '<small>'+escape('・'.join(x["paths"])+'　'+' / '.join(x["words"][:10]))+'</small>'
        for e in x["events"]:
            if e["site"]:
                yield '<div>'+escape(f'段落 {e["paragraph"]}　{e["site"]}　{e["role"]}　'+
                    ('共通記述・数値帰属保留' if e["shared"] else " / ".join(e["values"])))+'</div>'
        for p in x["projects"]:
            yield '<div><a href="https://app.notion.com/p/'+escape(p["project"].replace("-",""))+'">'+escape(f'案件候補　{p["status"]}　{p["role"]}　段落 {p["paragraph"]}')+'</a></div>'
        yield '</article>'
    if len(groups)>5:
        yield '</details>'


def audit_view(root,db,today):
    view=['<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
          '<style>body{font:16px/1.6 sans-serif;max-width:940px;margin:auto;padding:4%;overflow-wrap:anywhere}a{color:inherit}p{border-top:1px solid #bbb;padding:10px 0}</style>',
          '<a href="daily.html">日次</a>　<a href="weekly.html">週次</a>　<a href="monthly.html">月次</a>',
          f'<h1>選定監査　{today}</h1>判定は重要性の正解を示さない。全記事の判定履歴は watch.db の selection と selection_log に保存。']
    for k,n in db.execute("SELECT directive,count(*) FROM selection GROUP BY directive"):
        view.append("　"+escape(k)+f" {n}")
    for label,clause in [("今日の保留・要確認","s.day=? AND (s.selected=0 OR s.directive='review')"),
                         ("高リスク・層別無作為抽出","t.day IS NOT NULL")]:
        view.append('<h2>'+label+'</h2>')
        for r in db.execute("""SELECT s.*,a.doc,t.kind,t.population,t.weight,t.after FROM selection s JOIN archive a USING(uid)
           LEFT JOIN selection_sample t ON s.uid=t.uid AND t.day=? WHERE """+clause+" ORDER BY s.score DESC,s.uid",
           (str(today),str(today)) if '?' in clause else (str(today),)):
            x=json.loads(r["info"])
            info=f'{r["day"]}　{r["source"]}　{r["score"]}点　{x["legacy"]} → {x["reason"]}　'+' '.join(x["paths"]+x["terms"])
            if r["kind"]:
                info+=f'　{r["kind"]}　母数 {r["population"]}　{r["after"]}'
                if r["kind"]=="random":
                    info+=f'　抽出確率 {r["weight"]:.3%}'
            view.append('<p>'+link(json.loads(r["doc"]))+'<br>'+escape(info)+'</p>')
    atomic(root/'selection.html',''.join(view)+"</html>")
