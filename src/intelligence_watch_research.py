"""Local evidence ledger. A mention is not ownership, and an observation is not a decision."""
import json
import re
import unicodedata
from datetime import timedelta

from src.intelligence_watch_settings import key_for, encode
from src.intelligence_watch_store import transaction
from src.intelligence_watch_reading import extract

LABELS=set("重要 継続監視 営業機会 調達機会 事業投資機会 リスク 不要 誤判定 見逃し 企業誤認 案件誤認".split())


def install(db):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS observation(
        id TEXT PRIMARY KEY,uid TEXT REFERENCES archive(uid),revision TEXT,seen REAL,
        published TEXT,received TEXT,quality TEXT,body_hash TEXT,active INTEGER);
      CREATE INDEX IF NOT EXISTS observation_at ON observation(uid,seen DESC);
      CREATE TABLE IF NOT EXISTS event_record(
        id TEXT PRIMARY KEY,edition TEXT REFERENCES observation(id),paragraph INTEGER,
        evidence TEXT,role TEXT,site_hint TEXT,project_id TEXT,mentions TEXT,terms TEXT);
      CREATE INDEX IF NOT EXISTS events_by_doc ON event_record(edition);
      CREATE TABLE IF NOT EXISTS assertion(
        id TEXT PRIMARY KEY,event TEXT REFERENCES event_record(id),kind TEXT,raw TEXT,
        value TEXT,unit TEXT,factor TEXT,confidence TEXT,occurred TEXT,valid_from TEXT,
        valid_to TEXT,method TEXT,supersedes TEXT REFERENCES assertion(id));
      CREATE INDEX IF NOT EXISTS assertions_by_event ON assertion(event);
      CREATE TABLE IF NOT EXISTS inquiry(
        id TEXT,recorded REAL,definition TEXT,result TEXT,PRIMARY KEY(id,recorded));
      CREATE TABLE IF NOT EXISTS signal(
        id TEXT,recorded REAL,uid TEXT REFERENCES archive(uid),label TEXT,
        PRIMARY KEY(id,recorded));
      CREATE TABLE IF NOT EXISTS reference_history(
        namespace TEXT,id TEXT,recorded REAL,attributes TEXT,PRIMARY KEY(namespace,id,recorded));
      CREATE VIEW IF NOT EXISTS current_observation AS
        SELECT o.* FROM observation o WHERE o.active AND o.seen=(
          SELECT max(t.seen) FROM observation t WHERE t.uid=o.uid);
    """)


def record(db,stamp):
    # Missing selection during replay is not a retraction. Close only after completed re-screening.
    for uid,prev in db.execute("""SELECT uid,id FROM current_observation JOIN selection USING(uid)
        WHERE selected=0 AND uid NOT IN (SELECT uid FROM selection_queue)""").fetchall():
        db.execute("INSERT INTO observation(id,uid,seen,active) VALUES(?,?,?,0)",(key_for([prev,'end']),uid,stamp))
    rows=db.execute("""SELECT i.uid,i.revision,i.day,i.result,a.received,b.clean,b.hash,b.quality
      FROM platform_intake i JOIN archive a USING(uid) LEFT JOIN body_store b
      ON b.uid=i.uid AND b.edited IS json_extract(a.doc,'$.edited')
      WHERE i.revision IS NOT (SELECT revision FROM observation o WHERE o.uid=i.uid
      ORDER BY o.seen DESC LIMIT 1)""")
    for uid,rev,pub,info,received,clean,h,quality in rows:
        edition=key_for([uid,rev,stamp])
        db.execute("INSERT INTO observation VALUES(?,?,?,?,?,?,?,?,1)",
                   (edition,uid,rev,stamp,pub,received,quality,h))
        if not clean:
            continue
        x=json.loads(info)
        lines=re.split(r"[\r\n]+",clean)
        sections={}
        for e in x["events"]:
            if e["paragraph"]:
                sections.setdefault(e["paragraph"],[]).append(e)
        for item in extract("\n".join(lines)):
            n=item["paragraph"]
            related=sections.get(n,[])
            event=related[0] if len(related)==1 and not related[0]["shared"] else {}
            project=[p["project"] for p in x["projects"] if p["paragraph"]==n
                     and p["status"]=="EXACT_MATCH" and p["role"]=="subject"]
            pid=project[0] if len(project)==1 and event and not x['review'] else None
            eid=key_for([edition,n,item["hash"]])
            db.execute("INSERT INTO event_record VALUES(?,?,?,?,?,?,?,?,?)",
                       (eid,edition,n,item["hash"],event.get("role","unresolved"),event.get("site"),
                        pid,encode(event.get("mentions",[])),encode(item["terms"])))
            claims=[("quantity",v) for v in item["values"]]
            if item["stage"]!="UNKNOWN":
                claims.append(("stage",dict(value=item["stage"])))
            for j,(kind,v) in enumerate(claims):
                db.execute("""INSERT INTO assertion(id,event,kind,raw,value,unit,factor,confidence,method)
                              VALUES(?,?,?,?,?,?,?,?,?)""",
                           (key_for([eid,j]),eid,kind,v.get("raw"),v["value"],v.get("unit"),v.get("factor"),
                            "candidate" if event else "unresolved","local-rules-v1"))


def definitions(request,block):
    cursor=""
    questions={}
    feedback={}
    seen=set()
    while True:
        page=request("blocks/"+block+"/children"+cursor,None)
        for b in page['results']:
            if b["type"]!="bulleted_list_item":
                continue
            line="".join(v["plain_text"] for v in b[b["type"]]["rich_text"])
            fields=[s.strip() for s in line.split("｜")]
            if fields[0]=="停止":
                continue
            if fields[0]=="評価":
                if len(fields)!=3 or fields[2] not in LABELS:
                    raise ValueError("feedback")
                feedback[b["id"]]=fields[1:]
                continue
            if not 2<=len(fields)<=5 or not fields[0] or len(line)>600 or len(questions)>=100:
                raise ValueError("topic")
            if any(not v.strip() for v in re.split("[+/]",fields[1])):
                raise ValueError("empty query")
            questions[b["id"]]=fields+[""]*(5-len(fields))
        if not page['has_more']:
            return questions,feedback
        token=page['next_cursor']
        if not token or token in seen or len(seen)>10:
            raise ValueError("cursor")
        seen.add(token)
        cursor="?start_cursor="+token


def normal(s):
    return unicodedata.normalize("NFKC",s).casefold()


def pattern(values):
    def word(v):
        v=normal(v.strip())
        return (r"(?<![a-z0-9])" if v[:1].isascii() else "")+re.escape(v)+(r"(?![a-z0-9])" if v[-1:].isascii() else "")
    return re.compile("|".join(word(v) for v in values.split("/") if v.strip()) or r"(?!)")


def research(db,questions,today):
    queries={k:([pattern(g) for g in v[1].split("+")],pattern(v[2]),pattern(v[3])) for k,v in questions.items()}
    hits={k:{} for k in queries}
    seeds={k:[normal(a.strip()) for a in v[1].split("+")[0].split("/")] for k,v in questions.items()}
    rows=db.execute("""SELECT s.uid,s.day,s.grouping,json_extract(a.doc,'$.title'),b.clean
        FROM selection s JOIN archive a USING(uid) LEFT JOIN body_store b ON b.uid=a.uid
        AND b.edited IS json_extract(a.doc,'$.edited')
        WHERE a.dirty=0 AND s.day BETWEEN ? AND ? AND NOT EXISTS
        (SELECT 1 FROM selection_queue q WHERE q.uid=a.uid) ORDER BY s.day DESC,s.uid""",
        ((today-timedelta(days=364)).isoformat(),today.isoformat()))
    for uid,day,group,title,body in rows:
        text=normal(title+"\n"+(body or ""))
        for k,(groups,yes,no) in queries.items():
            if not any(a in text for a in seeds[k]) or not all(g.search(text) for g in groups):
                continue
            # Never combine a mention in a heading with an unrelated sign at the end.
            evidence=[]
            for n,line in enumerate(text.splitlines()):
                if all(g.search(line) for g in groups):
                    evidence.append([n,bool(yes.search(line)),bool(no.search(line)),key_for(line)])
            if evidence:
                hits[k][uid]=[day,group,evidence]
    return hits


def conclusion(rows):
    pro={h for _,_,ls in rows.values() for _,y,_,h in ls if y}
    con={h for _,_,ls in rows.values() for _,_,n,h in ls if n}
    return ("両方向の材料" if pro and con else "支持候補のみ" if pro else
            "反対候補のみ" if con else "判断材料不足")


def update(db,request,owner,now,stats,master=None):
    install(db)
    p=stats["platform"]
    stamp=now.timestamp()
    with transaction(db):
        record(db,stamp)
        for namespace,items in (master or {}).items():
            for uid,obj in items.items():
                prior=db.execute("""SELECT attributes FROM reference_history WHERE namespace=? AND id=?
                                    ORDER BY recorded DESC LIMIT 1""",(namespace,uid)).fetchone()
                data=encode(obj)
                if not prior or prior[0]!=data:
                    db.execute("INSERT INTO reference_history VALUES(?,?,?,?)",(namespace,uid,stamp,data))
    try:
        questions,feedback=definitions(request,owner["research"])
    except (KeyError,TypeError,ValueError,RuntimeError):
        stats["alerts"].append("research_settings")
        p["brief"]="調査設定を読めません。前回履歴を保持し、今回の更新は保留。"
        return
    hits=research(db,questions,now.date())
    brief=[]
    links=[]
    with transaction(db):
        for k,(uid,label) in feedback.items():
            ref=db.execute("SELECT uid FROM archive WHERE replace(uid,'-','')=?",(uid.replace('-','').lower(),)).fetchone()
            if not ref:
                stats["alerts"].append("feedback_reference")
                continue
            old=db.execute("SELECT uid,label FROM signal WHERE id=? ORDER BY recorded DESC LIMIT 1",(k,)).fetchone()
            if not old or list(old)!=[ref[0],label]:
                db.execute("INSERT INTO signal VALUES(?,?,?,?)",(k,stamp,ref[0],label))
                if label in ("見逃し","企業誤認","案件誤認"):
                    db.execute("INSERT OR REPLACE INTO platform_control VALUES(?,?)",("review:"+ref[0],label))
        for k,fields in questions.items():
            old=db.execute("SELECT definition,result FROM inquiry WHERE id=? ORDER BY recorded DESC LIMIT 1",(k,)).fetchone()
            rows=hits[k]
            new=len(set(rows)-set(json.loads(old[1]))) if old else None
            if not old or old[0]!=encode(fields) or old[1]!=encode(rows):
                db.execute("INSERT INTO inquiry VALUES(?,?,?,?)",(k,stamp,encode(fields),encode(rows)))
            change=f" 差分+{new}" if new else ""
            brief.append(f"{fields[0][:42]}　{len(rows)}件{change}　{conclusion(rows)}")
            if rows and len(brief)<=10:
                links.append((len(brief),next(iter(rows))))
        db.execute("INSERT OR REPLACE INTO platform_control VALUES('active',?)",(encode(list(questions)),))
    p.update(brief="直近365日の同一行一致。方向は語句による仮判定。件数は確度を示しません。\n"+"\n".join(brief[:10]),
             topics=len(questions),feedback=len(feedback),links=links)
