"""Local-only orchestration. Selection already includes the legacy rescue route."""
from collections import defaultdict, deque
from datetime import timedelta
import json
import time

from src.intelligence_watch_settings import encode


def install(db):
    from src.intelligence_watch_allowance import install as budget
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS body_proof(uid TEXT PRIMARY KEY,edited TEXT,meta TEXT);
    CREATE VIEW IF NOT EXISTS platform_intake AS
      SELECT s.uid,s.grouping digest,a.doc,s.info result,s.updated enter,s.day,s.revision
      FROM selection s JOIN archive a USING(uid)
      WHERE s.selected=1 AND a.dirty=0 AND NOT EXISTS
      (SELECT 1 FROM selection_queue q WHERE q.uid=s.uid);
    CREATE TABLE IF NOT EXISTS platform_batch(
      started REAL,uid TEXT,lane TEXT,attempt INTEGER,outcome TEXT,PRIMARY KEY(started,uid));
    CREATE TABLE IF NOT EXISTS platform_quality(
      uid TEXT PRIMARY KEY,edited TEXT,checked REAL);
    CREATE TABLE IF NOT EXISTS platform_control(name TEXT PRIMARY KEY,value TEXT);
    """)
    budget(db)


def decision(value):
    x=json.loads(value)
    # A possible link remains in selection, never in a project's fact baseline.
    links=[p['project'] for p in x['projects'] if p['status']=='EXACT_MATCH' and p['role']=='subject']
    tentative=[p['project'] for p in x['projects'] if p['status']=='LIKELY_MATCH' and p['role']=='subject']
    return encode(dict(links=links,comparison=tentative if len(x['projects'])==1 and not x['review'] else [],
                       decision="check_identity" if x['review'] else "analyze",
                       early=x['early'],notify=x['critical'],primary=x['primary'],
                       body_quality=x['coverage'],version=x['version'],config=x['config']))


def prepare(db,now):
    """Use existing Notion page IDs only. Never request a publisher URL."""
    stamp=now.timestamp()
    for name, in db.execute("SELECT name FROM platform_control WHERE name LIKE 'review:%'").fetchall():
        db.execute("INSERT OR IGNORE INTO selection_queue VALUES(?,?,'evidence')",(name[7:],stamp))
        db.execute("DELETE FROM platform_control WHERE name=?",(name,))
    db.execute("""INSERT OR IGNORE INTO body_queue
      SELECT a.uid,3,0,0,NULL,? FROM archive a LEFT JOIN body_store b USING(uid)
      WHERE a.origin IN ('general','nikkei') AND
      (b.uid IS NULL OR b.edited IS NOT json_extract(a.doc,'$.edited'))""",(stamp,))
    # One quality recheck per source edit. A paywall is not a retry instruction.
    db.execute("""INSERT OR IGNORE INTO body_queue
      SELECT b.uid,4,0,0,NULL,? FROM body_store b JOIN archive a USING(uid)
      LEFT JOIN platform_quality p USING(uid)
      WHERE a.origin IN ('general','nikkei') AND b.quality IN ('BOILERPLATE','EMPTY')
      AND (p.uid IS NULL OR p.edited IS NOT b.edited) AND b.fetched<?""",(stamp,stamp-86400))
    db.execute("""INSERT OR REPLACE INTO platform_quality
      SELECT b.uid,b.edited,? FROM body_store b JOIN body_queue q USING(uid) WHERE q.priority=4""",(stamp,))


def batch(db,now,limit):
    lanes=defaultdict(deque)
    rows=db.execute("""SELECT q.uid,q.attempts,CASE
      WHEN q.attempts>0 THEN 'E' WHEN q.priority=4 THEN 'F'
      WHEN r.uid IS NOT NULL OR instr(s.info,'"R08"') THEN 'C'
      WHEN p.rank>0 THEN 'B'
      WHEN instr(s.info,'"R01"') THEN 'B'
      WHEN q.priority<2 OR s.day>=? THEN 'A'
      WHEN s.urgent THEN 'B'
      WHEN g.uid IS NOT NULL THEN 'G' ELSE 'D' END lane,
      CASE WHEN instr(s.info,'"R01"') THEN 'priority'
           WHEN p.rank>0 THEN 'question' ELSE 'standard' END queue_kind,q.entered
      FROM body_queue q JOIN archive a USING(uid) LEFT JOIN selection s USING(uid)
      LEFT JOIN rq_priority p USING(uid) LEFT JOIN selection_refs r USING(uid) LEFT JOIN (SELECT DISTINCT uid FROM selection_sample) g USING(uid)
      WHERE q.attempts<3 AND q.due<=? AND a.origin IN ('general','nikkei')
      AND NOT EXISTS (SELECT 1 FROM allowance x WHERE x.day=? AND x.uid=q.uid)
      ORDER BY r.uid IS NULL,CASE WHEN instr(s.info,'"R01"') THEN 0 ELSE coalesce(p.rank,0) END DESC,instr(s.info,'"R01"')>0 DESC,CASE WHEN instr(s.info,'"R01"') THEN
        row_number() OVER(PARTITION BY instr(s.info,'"R01"')>0,json_extract(s.info,'$.entities[0]') ORDER BY json_array_length(s.info,'$.entities'),q.entered,s.score DESC,q.uid)
        ELSE 0 END,q.entered,s.selected DESC,s.score DESC,a.received DESC,q.uid""",
      ((now.date()-timedelta(days=1)).isoformat(),now.timestamp(),now.date().isoformat()))
    focus={k:deque() for k in ("priority","question","standard")}
    oldest={}
    for uid,attempt,lane,kind,entered in rows:
        if entered<now.timestamp()-7*86400 and (lane not in oldest or entered<oldest[lane][0]):
            oldest[lane]=(entered,uid,attempt)
        (focus[kind] if lane=="B" else lanes[lane]).append((uid,attempt))
    while any(focus.values()):
        for q in focus.values():
            if q:
                lanes["B"].append(q.popleft())
    # The longest overdue item in each non-empty lane gets a turn even
    # when a higher-scoring topic is continually replenished.
    for lane,(_,uid,tries) in oldest.items():
        lanes[lane].remove((uid,tries))
        lanes[lane].appendleft((uid,tries))
    sizes={k:len(v) for k,v in lanes.items()}
    order="ACDBAEGFABAC"
    offset=int(now.timestamp()//86400)%len(order)
    result=[]
    while len(result)<limit and any(lanes.values()):
        for k in order[offset:]+order[:offset]:
            if lanes[k] and len(result)<limit:
                uid,attempt=lanes[k].popleft()
                doc=db.execute("SELECT doc FROM archive WHERE uid=?",(uid,)).fetchone()[0]
                result.append((uid,doc,attempt,k))
    return result,sizes


def schedule_day(db,today,version):
    previous=db.execute("SELECT version FROM selection_version WHERE id=1").fetchone()
    if not previous or previous[0]!=version:
        db.execute("INSERT OR IGNORE INTO selection_queue SELECT uid,?,'rules' FROM archive",(time.time(),))
    db.execute("""UPDATE selection_queue SET entered=0 WHERE uid IN
      (SELECT uid FROM archive WHERE substr(json_extract(doc,'$.published'),1,10)=?)""",(today,))


def status(db,today):
    pending,current=db.execute("""SELECT count(*),coalesce(sum(
       coalesce(nullif(substr(json_extract(a.doc,'$.published'),1,10),''),
                date(a.received,'+9 hours'),?)>=?),0)
       FROM archive a LEFT JOIN selection_queue q USING(uid)
       WHERE a.dirty>0 OR q.uid IS NOT NULL""",(today,today)).fetchone()
    return dict(current=current,history=pending-current,
                intake=db.execute("SELECT count(*) FROM platform_intake").fetchone()[0])


def remaining(db,now,limit):
    # A restart must not reopen the entire morning request allowance.
    start=now.replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
    count=db.execute("SELECT count(*) FROM platform_batch WHERE started>=?",(start,)).fetchone()[0]
    return max(0,min(120,limit)-count)


def backfill(db,request,now,limit=120):
    """Optional separate invocation. Morning job rechecks committed blocks before publishing."""
    from src.intelligence_watch_body import drain
    limit=min(120,max(0,limit))
    if db.execute("SELECT count(*) FROM archive WHERE dirty>0").fetchone()[0]>=600:
        raise RuntimeError("Finish previous batches first")
    ordered,lanes=batch(db,now,limit)
    result=drain(db,request,limit,ordered=ordered)
    return dict(result,lanes=lanes,at=now.isoformat())


def retain(db,engine,today):
    """Keep weak leads without importing preview entities or numbers."""
    # Keep historical rescue leads only for review. Clean entities and numbers win.
    rows=db.execute("""SELECT s.uid,s.info,s.revision FROM selection s
        JOIN (SELECT DISTINCT uid FROM selection_log WHERE selected=1 AND reason IN
           ('RESCUE','OPERATING_RISK_REVIEW','PARAGRAPH')) h USING(uid)
        JOIN archive USING(uid) WHERE NOT s.selected AND NOT dirty
        AND json_extract(s.info,'$.reason') IN ('WEAK','NO_SIGNAL')
        AND NOT EXISTS (SELECT 1 FROM selection_queue q WHERE q.uid=s.uid)""").fetchall()
    for uid,raw,revision in rows:
        x=json.loads(raw)
        x.update(selected=True,reason="HISTORY_REVIEW",provisional=True)
        db.execute("UPDATE selection SET selected=1,info=?,directive='review' WHERE uid=?",(encode(x),uid))
        db.execute("INSERT INTO selection_log VALUES(?,?,?,?,?,?)",(uid,revision,time.time(),1,x["reason"],x["score"]))
    from src.intelligence_watch_selection import Selector
    selector=Selector(engine)
    rows=db.execute("""SELECT s.uid,s.info,a.doc,s.revision FROM selection s JOIN archive a USING(uid)
      JOIN body_store b USING(uid) WHERE NOT s.selected AND NOT a.dirty
      AND b.edited IS json_extract(a.doc,'$.edited') AND b.quality!='FULL_TEXT_VERIFIED'
      AND NOT EXISTS (SELECT 1 FROM selection_queue q WHERE q.uid=a.uid)""").fetchall()
    for uid,info,doc,rev in rows:
        a,x=json.loads(doc),json.loads(info)
        if x['reason']=='STOP' or not a.get("text") or not selector.select(a,today)["selected"]:
            continue
        x.update(selected=True,reason="UNVERIFIED_LEAD",provisional=True,
                 paths=sorted(set(x["paths"])|{"PREVIEW"}))
        db.execute("UPDATE selection SET selected=1,info=?,directive='review' WHERE uid=?",(encode(x),uid))
        db.execute("INSERT INTO selection_log VALUES(?,?,?,?,?,?)",(uid,rev,time.time(),1,x["reason"],x["score"]))


def retain_operating_risks(db):
    """A facility disruption needs review even outside known sectors.

    Keep the original score and the full selection log. No new entity,
    project, quantity or fact is inferred from these document-level signals.
    The caller owns the transaction, as for the preview rescue route.
    """
    import re
    pending=db.execute("""SELECT s.uid,s.info,s.revision,json_extract(a.doc,'$.title')
        FROM selection s JOIN archive a USING(uid)
        WHERE NOT s.selected AND NOT a.dirty AND instr(s.info,'"plant"')
        AND NOT EXISTS (SELECT 1 FROM selection_queue q WHERE q.uid=s.uid)""").fetchall()
    rescued=[]
    for uid,raw,revision,title in pending:
        x=json.loads(raw)
        terms=set(x.get("terms",()))
        if x.get("reason")!="WEAK" or "plant" not in terms:
            continue
        if "risk" not in terms and not re.search(r"閉鎖|生産移管|shutdown|plant closing",title or "",re.I):
            continue
        x.update(selected=True,reason="OPERATING_RISK_REVIEW",review=True,provisional=True,
                 paths=sorted(set(x["paths"])|{"R05"}))
        db.execute("UPDATE selection SET selected=1,info=?,directive='review',updated=? WHERE uid=?",
                   (encode(x),time.time(),uid))
        db.execute("INSERT INTO selection_log VALUES(?,?,?,?,?,?)",
                   (uid,revision,time.time(),1,x["reason"],x["score"]))
        rescued.append(uid)
    return rescued
