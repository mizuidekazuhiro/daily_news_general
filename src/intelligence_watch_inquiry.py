"""Unpaid research. A recall hit is never a project assertion."""
import json
import re
import unicodedata
from pathlib import Path
from html import escape
from src.intelligence_watch_settings import encode,key_for
from src.intelligence_watch_store import transaction

ISSUER_VERSION="issuer-4"


def issuer_key(plans):
    import hashlib
    return hashlib.sha256(json.dumps([ISSUER_VERSION,plans],ensure_ascii=False,sort_keys=True).encode()).hexdigest()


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
    hints={}
    if query.startswith("scope:"):
        query,hints=json.loads(query[6:])
    scope=" ".join([question,*hints.values()])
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
    from src.intelligence_watch_themes import keywords
    excludes=[]
    raw=[g.split("/") for g in query.split("+")] if query else []
    if not query:
        # Group coordinated proper nouns without guessing their legal identity.
        if names:
            raw.append(sorted(set(names)))
        split=re.split(r"の|における|に対する|について|を|で|向け|と(?=[一-鿿])",question)
        for part in split:
            latin=[t for t in re.findall(r"[A-Za-z][A-Za-z0-9.]+",part)
                   if norm(t) not in names and not any(norm(t)==norm(s) for c in concepts for s in CONCEPTS[c]["terms"])]
            if latin:
                raw.append(latin)
                if "における" in question and part in question.split("における")[0].split("の")[-1]:
                    locations.extend(latin)
        raw+=[[CONCEPTS[c]["terms"][0]] for c in concepts if c not in ("orders","start","civil","spec")]
    for k,part in hints.items():
        for phrase in re.split(r"[;\n；]+",part):
            if re.match(r"^\s*(?:除外[：:]|-)",phrase):
                excludes+=re.split(r"[,、/]+",re.sub(r"^\s*(?:除外[：:]|-)","",phrase))
            else:
                raw.append(re.split(r"[,、/]+",phrase))
    extra=[w for w in keywords(question) if not any(norm(w) in norm(v) for g in raw for v in g)
           and not any(norm(w)==norm(v) for c in concepts for v in CONCEPTS[c]["terms"])]
    # Keep curated search groups stable. All extra terms have a separate retrieval route.
    if not query:
        raw.extend([term] for term in extra if not raw or term not in {
            "ミル","設備発注先","事業投資","設備投資","新規投資","設備","需要","取引機会","年初来","変化","新規事業投資"})
    groups=[]
    fuzzy=[]
    for words in raw:
        strong={norm(s) for s in words if norm(s)}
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
                concepts=concepts,purpose=question,period=re.findall(r"\d{4}年|\d+か月",scope) or ["全期間"],
                keywords=extra,hints=hints,exclude=excludes,priority="重点" if "重点" in question else "登録順",frequency="日次差分",next=need or question,
                review=need=="検索式を確認" or not groups or (not query and not (names or locations or concepts)))


# An order noun and a distant participle are not proof of procurement.
ORDERING = (r"発注手続|注文手続|ordering process|in the process of ordering|"
            r"\bordering(?: of [^.;!?]{1,42}?)? (?:is |was )?(?:in progress|under ?way)\b|"
            r"\borders?\b[^.;!?]*?\bbeing placed\b")
FUTURE_ORDER = (r"発注予定|注文する予定|will order|plans? to order|to place an order|"
                r"\b(?:will|would|shall|to|should|must|might|can)\b[^.;!?]*?\bbe ordered\b|"
                r"\borders?\b[^.;!?]*?\bbe placed\b")
PLACED = (r"\borders? (?:placed|(?:have been|has been|were|was) placed)\b|"
          r"\borders? (?:for|of) [^.;!?]+? (?:have been|has been|were|was) placed\b|"
          r"\b(?:equipment|machinery|mill|was|were|has been|have been) ordered\b|"
          r"\bplaced (?:an |the )?orders?\b")

STAGES=[
 ("中止・撤回",r"キャンセル|中止|撤回|cancel+ed|withdrawn|abandoned"),
 ("延期",r"延期|先送り|postpon|delay|defer"),
 ("計画変更",r"計画変更|revised plan|縮小"),
 ("発注手続中",ORDERING),
 ("発注予定",FUTURE_ORDER),
 ("商業稼働",r"商業生産開始|commercial production (?:has )?(?:begun|started)"),
 ("試運転",r"試運転開始|commissioning (?:has )?started"),
 ("据付",r"据付工事|installation underway"),
 ("土木工事",r"civil works? (?:is |are )?(?:underway|in progress)|土木工事進行"),
 ("起工式",r"起工式|groundbreaking|broke ground"),
 ("着工",r"着工した|建設開始|construction (?:has )?(?:begun|started)"),
 ("受注",r"受注した|受注済|won (?:an? )?(?:contract|order)|received an order"),
 ("発注",r"発注済|発注した|注文済|has contracted|awarded .{0,30}contracts?|"+PLACED),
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
    # A strong statement in the body outranks an earlier adjacent match
    # constructed from the headline. Keep every original position.
    direct=any(m=="line" and z for m,n,s,z in spans)
    return dict(method="line" if direct else spans[0][0],stage=sorted(set(status)),numbers=sorted(set(numbers)),
                terms=sorted(set(terms)),evidence=evidence,weak=not direct)


# These terms expand retrieval only. The direct-evidence gates in watch_intents
# continue to require the more specific original claim and product context.
LEAD_CUES = {
    "価格転嫁": r"販価|値上げ|値下げ|価格改定|建値|成約単価|契約価格|販売価格|円(?:上げ|引き上げ)|原材料費|原価上昇|價格|調漲|selling price|price (?:hike|rise|increase|cut)|cost inflation",
    "需要動向": r"受注残|受注増|着工|建設許可|再申請|延期|公共工事|港湾工事|河川改修|復旧工事|出荷|backlog|building permits?|construction starts?|groundbreaking|postponed|cancelled|withdrawal|power supply",
    "供給余力": r"国内販売|生産量|出荷|在庫|仕向地|輸出先|設備休止|国内消費|domestic sales|output|inventory|utilisation|exports?",
    "協業": r"株主|資本参加|資本政策|合弁|借入|業務提携|shareholders?|net debt|equity stake|strategic alliance|\bjv\b",
    "取引機会": r"通商|関税|運賃|着値|納期|tariffs?|freight rates?|lead time",
    "投資": r"設備能力|稼働率|資金調達|国内販売|plant capacity|financing|utili[sz]ation",
    "物流実績": r"輸送実績|輸送トン|貨物量|積載率|欠航|tonnage|cargo traffic",
    "貿易量": r"関税|輸入規制|輸出規制|輸入枠|trade restrictions?|duties|tariffs?",
    "個別調査": r"進出|拠点開設|参入|業績|契約|新設|opening|launch|expansion|market entry",
}


def lead_rules(plans, master, questions=None):
    intents=json.loads(Path(__file__).with_name("watch_intents.json").read_text("utf8"))
    rules={}
    for k,plan in plans.items():
        _,intent,cue,need=next(row for row in intents if re.search(row[0],plan["purpose"]))
        # Do not use the entire free-form question as an indicator.
        request=plan.get("next")
        terms=[norm(s) for s in re.split(r"[、・と／\s]+",request) if len(s)>1] if (
            request and request not in (plan["purpose"],"検索式を確認")) else []
        gates=[cue,*map(re.escape,terms)]
        direct=re.compile("|".join(gates),re.I)
        if intent in LEAD_CUES:
            gates.append(LEAD_CUES[intent])
        groups=plan["groups"]
        actors=set()
        if intent=="協業":
            countries={norm(s) for g in groups for s in g}
            for row in (master or {}).get("entity",{}).values():
                name=norm(row.get("Name"))
                if name and row.get("Status")=="Active" and norm(row.get("Country")) in countries:
                    actors.add(name)
        # A missing other group can be recovered as a lead only when a
        # product or industry term is actually present. A geographic word
        # such as 'domestic' is not a product. Unknown subjects retain their
        # existing keyword, scope and all-group retrieval routes.
        subjects=set()
        query=questions[k][1] if questions else ""
        if query.startswith("scope:"):
            query=json.loads(query[6:])[0]
        explicit={norm(s) for s in re.split("[+/]",query) if s}
        for c in plan.get("concepts",[]):
            if c.startswith("region") or c in ("capital","transfer","trade","import","export","ytd","orders","start","civil","spec","viet","archipelago"):
                continue
            terms={norm(s) for s in CONCEPTS[c]["terms"]}
            if any(terms.intersection(map(norm,g)) for g in groups):
                subjects.update((terms & explicit) or terms)
        # Scope groups that do not express an indicator constrain new leads,
        # not the established wider recall routes.
        scope=[]
        gate=re.compile("|".join(gates),re.I)
        for group in groups:
            if subjects.intersection(map(norm,group)):
                continue
            if any(gate.search(norm(s)) for s in group):
                continue
            scope.append(matcher(group))
        # Literal prefilter mirrors matcher() singular / plural behavior.
        seeds=tuple(sorted({s.rstrip("s") for s in subjects}|actors))
        rules[k]=(need,gate,matcher(subjects),sorted(actors),matcher(actors),scope,seeds,direct)
    return rules


def lead_word(rule,text,title):
    """Return acquisition signals, never claim text. Avoid combining distant cards."""
    _,gate,subject,actors,actor,scope,_,_=rule
    if actors and actor.search(title):
        match=gate.search(title)
        if match:
            return "企業別資料・"+match[0]
    for anchor in subject.finditer(text):
        excerpt=text[max(0,anchor.start()-120):anchor.end()+120]
        if not all(t.search(excerpt) for t in scope):
            continue
        match=gate.search(excerpt)
        if match:
            return match[0]
    return ""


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
    rules=lead_rules(plans,master,questions)
    policy={k:[r[1].pattern,r[3]] for k,r in rules.items()}
    config=encode([questions,plans,CONCEPTS,[(r[0],r[1]) for r in refs],references,"102.2",policy])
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
            seeds[k]=tuple({norm(s).split()[0].rstrip('s') for s in first if norm(s)})
    anchors={k:tuple({norm(s).split()[0].rstrip("s") for group in z["groups"] for s in group if norm(s)}) for k,z in plans.items()}
    # Cheap per-group literal checks before costly Unicode boundary expressions.
    anchor_groups={k:[tuple({norm(s).split()[0].rstrip("s") for s in g if norm(s)}) for g in z["groups"]] for k,z in plans.items()}
    extra_words={k:tuple(norm(s) for s in z["keywords"]) for k,z in plans.items()}
    extra={k:matcher(z["keywords"]) for k,z in plans.items() if z["keywords"]}
    filters={k:matcher(z["exclude"]) for k,z in plans.items() if z["exclude"]}
    lead_seeds={k:r[6] for k,r in rules.items() if r[6]}
    partial_scan=set()
    def visit(uid,rev,day,title,body,preview,meta,same=False):
        seen.add(uid)
        if same and changed_only is not None:
            partial_scan.add(uid)
        lines=[norm(title)]+[norm(x) for x in (body or "").splitlines()]
        joined=" ".join(lines)
        from src.intelligence_watch_bounds import preview_text
        hint=norm(preview_text(preview)) if not body else ""
        text=joined+" "+hint
        lead_text=joined+" "+re.split(r"購読料|購読申込|会員登録|monthly subscription",hint,1)[0]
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
            if not hit:
                if (not questions[k][1] or plans[k]["hints"] or len(tests[k][0])>=3) and any(t in text for t in anchors[k]):
                    count=sum(any(t in text for t in group) and bool(a.search(text)) for group,(a,_) in zip(anchor_groups[k],tests[k][0]))
                    if count>=2 or (count and len(tests[k][0])>=2 and (not questions[k][1] or plans[k]["hints"])):
                        hit=dict(method="partial",weak=True,stage=[],numbers=[],terms=[],evidence=[])
                if not hit and k in extra and any(normed in text for normed in extra_words[k]) and extra[k].search(text) and (not questions[k][1] or any(t in text for t in anchors[k])):
                    hit=dict(method="keyword",weak=True,stage=[],numbers=[],terms=[],evidence=[])
            if not hit:
                for pid,context in history:
                    if locate([norm(context)],*tests[k]):
                        hit=dict(method="existing-source",project=pid,weak=True,stage=[],numbers=[],terms=[],evidence=[])
                        break
            # Search all stored articles, including unselected sources. A
            # nearby signal or a registered issuer's own transaction is a
            # retrieval lead only and cannot award factual status.
            if not meta and k in lead_seeds and any(t in lead_text for t in lead_seeds[k]):
                signal=lead_word(rules[k],lead_text,lines[0])
                if signal:
                    if not hit:
                        hit=dict(method="lead",weak=True,stage=[],numbers=[],terms=[],evidence=[])
                    hit["lead"]=signal
            if not hit:
                continue
            if k in filters and filters[k].search(text):
                hit.update(weak=True,method="excluded",stage=[],numbers=[],evidence=[])
            rank=max(rank,1 if hit["weak"] else 2)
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
                    ranks[u]=max(ranks.get(u,0),1+int(not json.loads(changes.get((topic,u),old.get((topic,u),"{}"))).get("weak",True)))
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


def followups(db,plans,hits,now):
    """Promote missing evidence via the existing quota-controlled queue only."""
    table=lambda n: db.execute("SELECT 1 FROM sqlite_master WHERE name=?",(n,)).fetchone()
    if not table("body_queue") or not table("selection"):
        return {}
    rules=lead_rules(plans,None)
    db.execute("""CREATE TABLE IF NOT EXISTS rq_followup(
        topic TEXT,uid TEXT,need TEXT,matched TEXT,rank INTEGER,created REAL,
        PRIMARY KEY(topic,uid))""")
    # The queue is keyed by topic, while priority restoration looks up each
    # article across all topics. Avoid rescanning the whole ledger per lead.
    db.execute("CREATE INDEX IF NOT EXISTS followup_by_article ON rq_followup(uid,rank)")
    db.execute("CREATE INDEX IF NOT EXISTS hits_by_article ON rq_hit(uid)")
    todo={}
    for topic,plan in plans.items():
        rule=rules[topic]
        need,pattern=rule[0],rule[7] if rule[6] else rule[1]
        for uid,hit in hits[topic].items():
            if hit.get("url") or hit.get("method")=="excluded":
                continue
            row=db.execute("""SELECT json_extract(doc,'$.title'),json_extract(doc,'$.text')
                FROM body_queue JOIN archive USING(uid) JOIN selection USING(uid)
                WHERE uid=? AND NOT dirty AND attempts<3 AND json_extract(info,'$.reason') IS NOT 'STOP'""",(uid,)).fetchone()
            if not row:
                continue
            from src.intelligence_watch_bounds import preview_text
            evidence=norm((row[0] or "")+" "+preview_text(row[1]))
            # A generic primary keyword alone (e.g. “domestic”) must not
            # move unrelated candidates ahead of specific material.
            match=pattern.search(evidence) if hit.get("method") not in ("keyword","partial","lead") else None
            word=hit.get("lead") or (match[0] if match else "")
            # Weak routes are acquisition leads. They cannot become factual support here.
            score=1+int(not hit["weak"])+2*bool(word)+int(plan.get("priority")=="高")
            todo[topic,uid]=(need,word,score)
    with transaction(db):
        previous={(q,u):t for q,u,t in db.execute("SELECT topic,uid,created FROM rq_followup")}
        db.execute("DELETE FROM rq_followup")
        for (q,u),(need,word,score) in todo.items():
            db.execute("INSERT INTO rq_followup VALUES(?,?,?,?,?,?)",
                       (q,u,need,word,score,previous.get((q,u),now.timestamp())))
        # Restore the normal hit rank after a pause, removal, or successful acquisition.
        for u in {uid for _,uid in set(previous)|set(todo)}:
            db.execute("""UPDATE rq_priority SET rank=max(
                coalesce((SELECT max(rank) FROM rq_followup WHERE uid=?),0),
                coalesce((SELECT max(2-json_extract(detail,'$.weak')) FROM rq_hit WHERE uid=?),0))
                WHERE uid=?""",(u,u,u))
    return {q:sum(1 for t,u in todo if t==q) for q in plans}
