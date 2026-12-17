"""Unpaid research. A recall hit is never a project assertion."""
import json
import re
import unicodedata
from pathlib import Path
from html import escape
from src.intelligence_watch_settings import encode,key_for
from src.intelligence_watch_store import transaction

CONCEPTS=json.loads(Path(__file__).with_name("watch_concepts.json").read_text("utf8"))
SCHEMA="""
CREATE TABLE IF NOT EXISTS rq_source(
 uid TEXT,version TEXT,published TEXT,url TEXT,locator TEXT,title TEXT,body TEXT,
 note TEXT,PRIMARY KEY(uid,version));
CREATE TABLE IF NOT EXISTS rq_priority(uid TEXT PRIMARY KEY,rank INTEGER);
CREATE TABLE IF NOT EXISTS rq_scan(uid TEXT PRIMARY KEY,rev TEXT);
CREATE TABLE IF NOT EXISTS rq_log(at REAL PRIMARY KEY,version TEXT,reason TEXT,scanned INTEGER,config TEXT);
CREATE TABLE IF NOT EXISTS rq_history(topic TEXT,uid TEXT,at REAL,detail TEXT,PRIMARY KEY(topic,uid,at));
CREATE TABLE IF NOT EXISTS rq_hit(topic TEXT,uid TEXT,detail TEXT,PRIMARY KEY(topic,uid));
CREATE INDEX IF NOT EXISTS rq_by_uid ON rq_hit(uid);
"""
def norm(s):
    t=unicodedata.normalize("NFKC",s or "").casefold().replace("&"," and ")
    t=re.sub(r"(?<=\w)[‐‑-]\s*\n(?=\w)","",t)
    return re.sub(r"[\s‐‑–—-]+"," ",t).strip()


def matcher(words):
    vals=sorted(set(filter(None,map(norm,words))),key=len,reverse=True)
    def literal(s):
        v=re.escape(s)
        if s.endswith(("mills","beams","sections","piles")):
            v=v[:-1]+"s?"
        elif s.endswith(("mill","beam","section","pile")):
            v+="s?"
        return (r"(?<![a-z0-9])" if s[0].isascii() else "")+v+(r"(?![a-z0-9])" if s[-1].isascii() else "")
    return re.compile("|".join(map(literal,vals)) or "(?!)")


def glossary(master):
    aliases={}
    for uid,row in (master or {}).get("entity",{}).items():
        names={norm(s) for k in ("Name","Aliases","Former Names") for s in re.split("[|、;\n]",row.get(k) or "") if s.strip()}
        for name in names:
            aliases.setdefault(name,[]).append((uid,names,row))
    return aliases


def interpret(fields,aliases):
    question,query,pro,con,need=fields
    q=norm(question)
    ids=set()
    locations=[]
    linked=set()
    concepts=[k for k,v in CONCEPTS.items() if matcher(v["terms"]).search(q)]
    names=[]
    for name,items in aliases.items():
        if len(items)==1 and name in q and matcher([name]).search(q):
            uid,variants,row=items[0]
            ids.add(uid)
            names.extend(variants)
            for field in ("Parent","Affiliates","JV Partners"):
                linked.update(row.get(field) or [])
    if need=="検索式を確認":
        query=""
    if query:
        raw=[g.split("/") for g in query.split("+")]
    else:
        # Retain unrecognised proper nouns, with no implicit legal-entity promotion.
        tokens=re.findall(r"[A-Z][A-Za-z0-9.]+",question)
        locations=[t for t in tokens if norm(t) not in names and not t.isupper()]
        owners=names+[t for t in tokens if t.isupper()]
        raw=[g for g in (owners,locations) if g]
        raw+=[[CONCEPTS[c]["terms"][0]] for c in concepts if c not in ("orders","start","civil","spec")]
        from src.intelligence_watch_themes import keywords
        extra=[w for w in keywords(question) if not any(norm(w) in norm(v) for g in raw for v in g)
               and not any(norm(w)==norm(v) for c in concepts for v in CONCEPTS[c]["terms"])]
        if extra and len(raw)<2:
            raw.extend([term] for term in extra)
    groups=[]
    fuzzy=[]
    for words in raw:
        strong={norm(s) for s in words if s.strip()}
        weak=set()
        for a in list(strong):
            if len(aliases.get(a,[]))==1:
                uid,syn,_=aliases[a][0]
                strong.update(syn)
                ids.add(uid)
            for k,v in CONCEPTS.items():
                if a in map(norm,v["terms"]):
                    strong.update(v["terms"])
                    weak.update(v.get("weak",[]))
                    for tag in v.get("related",[]):
                        weak.update(CONCEPTS[tag]["terms"])
        if strong:
            groups.append(sorted(strong))
            fuzzy.append(sorted(weak))
    return dict(groups=groups,weak=fuzzy,entities=sorted(ids),related=sorted(linked),sites=locations,
                concepts=concepts,purpose=question,period=re.findall(r"\d{4}年|\d+か月",question) or ["全期間"],
                keywords=extra if not query else [],priority="重点" if "重点" in question else "登録順",frequency="日次差分",next=need or question,
                review=need=="検索式を確認" or not groups or (not query and not (names or locations or concepts)))


STAGES=[
 ("中止・撤回",r"キャンセル|中止|撤回|cancel+ed|withdrawn|abandoned"),
 ("延期",r"延期|先送り|postpon|delay|defer"),
 ("計画変更",r"計画変更|revised plan|縮小"),
 ("発注手続中",r"発注手続|注文手続|ordering process|in the process of ordering"),
 ("発注予定",r"発注予定|注文する予定|will order|plans? to order|to place an order"),
 ("商業稼働",r"商業生産開始|commercial production (?:has )?(?:begun|started)"),
 ("試運転",r"試運転開始|commissioning (?:has )?started"),
 ("据付",r"据付工事|installation underway"),
 ("土木工事",r"civil works? (?:is |are )?(?:underway|in progress)|土木工事進行"),
 ("起工式",r"起工式|groundbreaking|broke ground"),
 ("着工",r"着工した|建設開始|construction (?:has )?(?:begun|started)"),
 ("受注",r"受注した|受注済|won (?:an? )?(?:contract|order)|received an order"),
 ("発注",r"発注済|発注した|注文済|has contracted|placed an order|orders?.{0,55}(?:been )?placed|\bordered\b|awarded .{0,30}contracts?"),
 ("取締役会承認",r"取締役会.{0,10}承認|board approved"),
 ("投資決定",r"投資決定|final investment decision"),
 ("更新",r"設備.{0,5}更新|revamp"),
 ("増設",r"追加設備|増設|expansion|doubl(?:ing|e)"),
 ("増産",r"増産|ramp up"),
 ("検討",r"検討|considering"),("計画",r"計画|plans? |targeted|予定|expected")]
def stages(text):
    out=[]
    for line in re.split(r"。|[.!?]\s+|[；;]",norm(text)):
        if re.search(r"\b(not|no|if|may|could|might|rumou?red|denies|never)\b|未発注|していない|否定|可能性|ならば|見送り|未定|かもしれ|しておらず|発注せず",line):
            out.append("否定・条件要確認")
            continue
        for label,expr in STAGES:
            if re.search(expr,line):
                out.append(("引用・過去候補 " if re.search('以前|昨年|previously|reported|「|“',line) else "")+label)
                break
    return list(dict.fromkeys(out))


def compile_query(spec):
    return [(matcher(g),matcher(w)) for g,w in zip(spec["groups"],spec["weak"])]


def locate(lines,tests,pro,con):
    # A document-wide match only triggers inspection. Do not bind quantities across rows.
    if not tests:
        return
    joined=" ".join(lines)
    if not all(a.search(joined) or b.search(joined) for a,b in tests):
        if len(tests)>=3 and all(a.search(joined) for a,b in tests[:2]) and re.search(
                r"\d+(?:[.,]\d+)?\s*(?:mtpa|mtpy|mm|万トン|kg/m)|設備仕様",joined):
            return dict(method="specification",stage=[],numbers=[],terms=[],weak=True,evidence=[])
        return
    spans=[]
    for n,line in enumerate(lines):
        if not line:
            continue
        for method,s in [("line",line),("adjacent"," ".join(lines[n:n+2])),("heading",lines[0]+" "+line)]:
            if all(a.search(s) or b.search(s) for a,b in tests):
                strong=all(a.search(s) for a,_ in tests)
                spans.append((method,n,s,strong))
                break
    if not spans:
        # Preserve a weak section hit even if evidence is distributed across multiple lines.
        for n in range(len(lines)):
            s=" ".join(lines[n:n+4])
            if all(a.search(s) or b.search(s) for a,b in tests):
                spans.append(("section",n,s,False))
                break
    if not spans:
        return dict(method="document",evidence=[],stage=[],terms=[],numbers=[],weak=True)
    evidence=[]
    status=[]
    numbers=[]
    terms=[]
    for method,n,s,strong in spans:
        stage=stages(s)
        uncertain=any("要確認" in t for t in stage)
        evidence.append([n,bool(pro.search(s)) and not uncertain,bool(con.search(s)) and not uncertain,key_for(s)])
        if method=="line" and strong:
            status+=stage
            numbers+=re.findall(r"\d+(?:[.,]\d+)*\s*(?:mtpa|mtpy|mm|kg|万トン|億円|年|%)|fy\d+",s)
        terms+=re.findall(r"\b[a-z]+ [a-z]+ (?:mill|caster|furnace|line)\b",s)
    return dict(method=spans[0][0],stage=sorted(set(status)),numbers=sorted(set(numbers)),
                terms=sorted(set(terms)),evidence=evidence,weak=not any(m=="line" and z for m,n,s,z in spans))


def scan(db,questions,now,master):
    db.executescript(SCHEMA)
    aliases=glossary(master)
    plans={k:interpret(v,aliases) for k,v in questions.items()}
    # Project references supply a separate, weak route. No authority to assert a match.
    references={}
    for pid,row in (master or {}).get("project",{}).items():
        hint=" ".join(str(row.get(k) or "") for k in ("Company","Insight","Watch Anchors","Aliases"))
        for field in ("General Sources","Nikkei Sources"):
            for uid in row.get(field) or []:
                references.setdefault(uid,[]).append((pid,hint))
    tests={k:(compile_query(z),matcher(questions[k][2].split("/")),matcher(questions[k][3].split("/"))) for k,z in plans.items()}
    refs=db.execute("""SELECT uid,version,published,url,locator,title,body,note FROM rq_source
                      WHERE rowid IN (SELECT max(rowid) FROM rq_source GROUP BY uid)""").fetchall()
    config=encode([questions,plans,CONCEPTS,[(r[0],r[1]) for r in refs],references,"17.1"])
    version=key_for(config)
    last=db.execute("SELECT version,at FROM rq_log ORDER BY at DESC LIMIT 1").fetchone()
    stamp=now.timestamp()
    local=now.fromtimestamp(last[1],now.tzinfo) if last else None
    reason=("configuration" if not last or last[0]!=version else
            "monthly" if local.strftime("%Y%m")!=now.strftime("%Y%m") else
            "weekly" if local.isocalendar()[:2]!=now.isocalendar()[:2] else "delta")
    out={k:{} for k in plans}
    changed_only=None
    if reason=="configuration" and last:
        old_config=json.loads(db.execute("SELECT config FROM rq_log WHERE at=?",(last[1],)).fetchone()[0])
        if old_config[2:]==json.loads(config)[2:]:
            changed_only={k for k,v in plans.items() if old_config[1].get(k)!=v or old_config[0].get(k)!=questions[k]}
    old={(k,u):d for k,u,d in db.execute("SELECT * FROM rq_hit")}
    changes={}
    seen=set()
    seeds={}
    for k,z in plans.items():
        if z["groups"]:
            first=z["groups"][0]+z["weak"][0]
            seeds[k]=tuple({norm(s).split()[0].rstrip('s') for s in first})
    partial_scan=set()
    def visit(uid,rev,day,title,body,preview,meta,same=False):
        seen.add(uid)
        if same and changed_only is not None:
            partial_scan.add(uid)
        lines=[norm(title)]+[norm(x) for x in (body or "").splitlines()]
        joined=" ".join(lines)
        from src.intelligence_watch_body import partition
        held=partition(preview) if preview and not body else {}
        hint=norm(" ".join(v for i,v in enumerate((preview or "").splitlines()) if i not in held)) if not body else ""
        history=references.get(uid,[])
        rank=0
        for k,keys in seeds.items():
            if uid in partial_scan and k not in changed_only:
                continue
            hit=locate(lines,*tests[k]) if any(a in joined for a in keys) else None
            if not hit and hint and any(a in hint for a in keys):
                hit=locate([lines[0],hint],*tests[k])
                if hit:
                    hit.update(weak=True,method="preview",stage=[],numbers=[],evidence=[])
            if not hit and not questions[k][1] and len(tests[k][0])>=2:
                # Two independent anchors may occur far apart. Retain as a lead only.
                if sum(bool(a.search(joined) or a.search(hint)) for a,_ in tests[k][0])>=min(2,len(tests[k][0])-1):
                    hit=dict(method="partial",weak=True,stage=[],numbers=[],terms=[],evidence=[])
            if not hit:
                for pid,context in history:
                    if locate([norm(context)],*tests[k]):
                        hit=dict(method="existing-source",project=pid,weak=True,stage=[],numbers=[],terms=[],evidence=[])
                        break
            if not hit:
                continue
            rank=max(rank,2 if len(plans[k]["groups"])>=3 else 1)
            if not meta and len(plans[k]["groups"])>1:
                # No legal owner inferred for ordinary media. Identify separate sites to check.
                hit["attribution"]="unconfirmed"
            hit.update(day=day or "",revision=rev,**meta)
            changes[k,uid]=encode(hit)
        if not meta:
            db.execute("INSERT OR REPLACE INTO rq_scan VALUES(?,?)",(uid,rev))
            db.execute("INSERT OR REPLACE INTO rq_priority VALUES(?,?)",(uid,rank))
    with transaction(db):
        rows=db.execute("""SELECT s.uid,s.revision,s.day,json_extract(a.doc,'$.title'),b.clean,
            json_extract(a.doc,'$.text'),i.rev IS s.revision FROM selection s JOIN archive a USING(uid)
            LEFT JOIN body_store b ON b.uid=s.uid AND b.edited IS json_extract(a.doc,'$.edited')
            LEFT JOIN rq_scan i ON i.uid=s.uid WHERE a.dirty=0 AND NOT EXISTS
            (SELECT 1 FROM selection_queue q WHERE q.uid=s.uid) AND (? OR i.rev IS NOT s.revision)""",
            (reason!="delta",))
        for row in rows:
            visit(*row[:-1],{},row[-1])
        for uid,rev,day,url,loc,title,body,note in refs:
            visit(uid,rev,day,title,body,"",dict(url=url,locator=loc,note=note))
        for (k,u),d in old.items():
            if k not in plans or (u in seen and (k,u) not in changes and (u not in partial_scan or k in changed_only)):
                db.execute("DELETE FROM rq_hit WHERE topic=? AND uid=?",(k,u))
                db.execute("INSERT INTO rq_history VALUES(?,?,?,NULL)",(k,u,stamp))
        for (k,u),d in changes.items():
            if old.get((k,u))!=d:
                db.execute("INSERT OR REPLACE INTO rq_hit VALUES(?,?,?)",(k,u,d))
                db.execute("INSERT INTO rq_history VALUES(?,?,?,?)",(k,u,stamp,d))
        if partial_scan:
            ranks={}
            for topic,u in db.execute("SELECT topic,uid FROM rq_hit"):
                if u in partial_scan:
                    ranks[u]=max(ranks.get(u,0),1+int(len(plans[topic]["groups"])>=3))
            db.executemany("UPDATE rq_priority SET rank=? WHERE uid=?",((v,k) for k,v in ranks.items()))
        db.execute("INSERT OR REPLACE INTO rq_log VALUES(?,?,?,?,?)",(stamp,version,reason,len(seen),config))
        for k,u,d in db.execute("SELECT * FROM rq_hit ORDER BY json_extract(detail,'$.day') DESC,uid"):
            out[k][u]=json.loads(d)
    return plans,out,reason,len(seen)


def summarize(results,previous,fields,plan):
    rows={uid:[x["day"],x["revision"],x["evidence"]] for uid,x in results.items()}
    changed=[u for u in rows.keys() & previous.keys() if previous[u][2]!=rows[u][2]]
    new=rows.keys()-previous.keys()
    existing={e[3] for _,_,ls in previous.values() for e in ls}
    unique={e[3] for uid in new for e in rows[uid][2]}-existing
    notes=[r["note"] for r in results.values() if r.get("note")]
    signals={v for r in results.values() for v in r["stage"]}
    conflict=bool(signals.intersection({"中止・撤回","延期"}) and signals.intersection({"発注","受注","着工","商業稼働"}))
    label="設定確認待ち" if plan["review"] else "候補のみ・未確定"
    if notes and len(plan["groups"])>=3:
        label=" / ".join(dict.fromkeys(notes))
    elif notes:
        label="確認資料あり。拠点・法人別の問いを参照"
    if conflict:
        label+="　逆方向の記述あり・時点と対象を要照合"
    delta=f'新規根拠行 {len(unique)}　改訂候補 {len(changed)}' if previous and (unique or changed) else ""
    return rows, f'{fields[0][:72]}　{len(rows)}件 {delta}\n{label}', bool(delta)


def report(db):
    row=db.execute("SELECT config FROM rq_log ORDER BY at DESC LIMIT 1").fetchone()
    if not row:
        return ""
    questions,plans=json.loads(row[0])[:2]
    parts=['<!doctype html><html lang="ja"><meta charset=utf-8><meta name=viewport content="width=device-width, initial-scale=1">',
           '<style>body{font:16px/1.7 system-ui;margin:auto;padding:4%;max-width:880px;overflow-wrap:anywhere}a{color:#222}details{border-top:1px solid;padding:1em 0}summary{cursor:pointer;font-weight:bold}small{color:#555}</style>',
           '<h1>継続調査</h1><p>全期間 ・ 根拠候補は未確定。弱い一致は本文、法人、拠点を再確認。</p>']
    for key,fields in questions.items():
        hits=db.execute("SELECT uid,detail FROM rq_hit WHERE topic=? ORDER BY json_extract(detail,'$.day') DESC,uid",(key,)).fetchall()
        plan=plans[key]
        parts.append(f'<details><summary>{escape(fields[0])}　{len(hits)}件</summary>')
        parts.append('<p>次の確認　'+escape(plan["next"])+'</p>')
        if plan["review"]:
            parts.append("<p>解釈保留。質問に対象の名称か検索式を補ってください。</p>")
        for uid,data in hits:
            x=json.loads(data)
            url=x.get("url") or ("https://app.notion.com/p/"+uid.replace("-","") if re.fullmatch("[a-f0-9-]{32,36}",uid) else "")
            label=x.get("locator") or uid
            status=x.get("note") or ("帰属確認待ち" if x["weak"] else "、".join(x["stage"]) or "段階不明")
            link=escape(label)
            if url.startswith("https://"):
                link=f'<a href="{escape(url)}">{link}</a>'
            parts.append(f'<p>{escape(x["day"] or "日付不明")}　{link}　{escape(status)} <small>{escape(x["method"])}</small></p>')
        parts.append("</details>")
    return "".join(parts)+"</html>"
