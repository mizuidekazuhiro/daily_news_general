"""Local evidence ledger. A mention is not ownership, and an observation is not a decision."""
import json
import re
from src.intelligence_watch_inquiry import scan, summarize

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
            if not fields[0]:
                continue
            if len(fields)>5 or len(fields)>1 and any(not v.strip() for v in re.split("[+/]",fields[1])):
                fields=[fields[0],"","", "", "検索式を確認"]
            questions[b["id"]]=fields+[""]*(5-len(fields))
        if not page['has_more']:
            return questions,feedback
        token=page['next_cursor']
        if not token or token in seen:
            raise ValueError("cursor")
        seen.add(token)
        cursor="?start_cursor="+token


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
        try:
            questions,feedback=definitions(request,owner["research"])
        except (KeyError,ValueError,RuntimeError,TypeError):
            if not owner.get("themes"):
                raise
            questions,feedback={},{}
            stats["alerts"].append("legacy_feedback")
        if owner.get("themes"):
            from src.intelligence_watch_themes import integrate
            questions=integrate(db,request,owner['themes'],questions,stamp)
    except (KeyError,TypeError,ValueError,RuntimeError):
        stats["alerts"].append("research_settings")
        p["brief"]="調査設定を読めません。前回履歴を保持し、今回の更新は保留。"
        return
    plans,hits,mode,count=scan(db,questions,now,master)
    from src.intelligence_watch_inquiry import followups
    p["followups"]=followups(db,plans,hits,now)
    brief=[]
    links=[]
    sources=[]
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
            rows,line,change=summarize(hits[k],json.loads(old[1]) if old else {},fields,plans[k])
            if not old or old[0]!=encode(fields) or old[1]!=encode(rows):
                db.execute("INSERT INTO inquiry VALUES(?,?,?,?)",(k,stamp,encode(fields),encode(rows)))
            number=len(brief)+1
            brief.append((not change,f"{number}. {line}"))
            linked=False
            for uid,hit in hits[k].items():
                if hit.get("url"):
                    sources.append((number,hit["locator"],hit["url"]))
                elif not linked:
                    links.append((number,uid))
                    linked=True
        db.execute("INSERT OR REPLACE INTO platform_control VALUES('active',?)",(encode(list(questions)),))
    brief.sort(key=lambda x:x[0])
    p.update(brief="全期間・資料候補。件数は確度や進捗を表しません。\n"+"\n".join(x[1] for x in brief),
             topics=len(questions),feedback=len(feedback),links=links,references=sources,scan=mode,scanned=count)
