"""JST, one OS owner. Commit reservations BEFORE each page access; never recycle on crash."""
import json
import time
from datetime import timedelta
from src.intelligence_watch_store import transaction
from src.intelligence_watch_settings import encode

SLOTS=("09:00","12:52","14:48","18:42")


def install(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS rq_priority(uid TEXT PRIMARY KEY,rank INTEGER);
    CREATE TABLE IF NOT EXISTS allowance(day TEXT,uid TEXT,slot TEXT,run REAL,lane TEXT,
        prior INTEGER,quality TEXT,usable INTEGER,PRIMARY KEY(day,uid));
    CREATE TABLE IF NOT EXISTS fills(run REAL PRIMARY KEY,day TEXT,slot TEXT,finished REAL,
        pending INTEGER,missing INTEGER,oldest TEXT,calls INTEGER,err TEXT,verified INTEGER);
    """)
    columns={r[1] for r in db.execute("PRAGMA table_info(fills)")}
    for name,kind in (("cpu","REAL"),("rate_limited","INTEGER"),("sha","TEXT")):
        if name not in columns:
            db.execute(f"ALTER TABLE fills ADD COLUMN {name} {kind}")
    # Import only trustworthy pre-migration receipts.
    db.execute("""INSERT OR IGNORE INTO allowance(day,uid,slot,run,lane,quality)
        SELECT date(started,'unixepoch','+9 hours'),uid,'09:00',started,lane,outcome FROM platform_batch""")


def window(now,trial):
    start=now.fromisoformat(trial['start'])
    if start.tzinfo is None or not start<=now<start+timedelta(days=7):
        raise RuntimeError("Outside trial")
    slot=max((t for t in SLOTS[1:] if t<=now.strftime("%H:%M")),default=None)
    if not slot or now.hour>=20:
        raise RuntimeError("Outside slot")
    return slot


def available(db,now,slot):
    used,total=db.execute("SELECT sum(slot=?),count(*) FROM allowance WHERE day=?",
                          (slot,now.date().isoformat())).fetchone()
    return max(0,min((96 if slot==SLOTS[0] else 120)-(used or 0),456-total))


def capture(db,request,now,limit,slot,trial=None):
    from src.intelligence_watch_platform import batch
    from src.intelligence_watch_body import drain
    install(db)
    day=now.date().isoformat()
    if slot!=SLOTS[0]:
        if slot!=window(now,trial):
            raise RuntimeError("Wrong slot")
        if db.execute("SELECT count(*) FROM archive WHERE dirty>0").fetchone()[0]>=600:
            raise RuntimeError("Previous batches pending")
        if db.execute("SELECT 1 FROM fills WHERE day=? AND slot<>? AND err IS NOT NULL",(day,SLOTS[0])).fetchone():
            raise RuntimeError("Auxiliary paused for today")
    limit=min(limit,available(db,now,slot))
    if slot!=SLOTS[0] and now.strftime("%H:%M")>slot and not db.execute(
            "SELECT 1 FROM fills WHERE slot<>?",(SLOTS[0],)).fetchone():
        limit=min(limit,36)  # initial manual canary
    ordered,lanes=batch(db,now,limit)
    run=time.time()
    cpu=time.process_time()
    limited=getattr(request,"limited",0)
    db.execute("INSERT INTO fills(run,day,slot) VALUES(?,?,?)",(run,day,slot))
    calls=getattr(request,"calls",0)
    def reserve(uid,lane):
        instant=now.now(now.tzinfo)
        if instant.date()!=now.date() or (slot!=SLOTS[0] and window(instant,trial)!=slot):
            return False
        with transaction(db):
            if not available(db,now,slot):
                return False
            return db.execute("""INSERT OR IGNORE INTO allowance(day,uid,slot,run,lane,prior)
                SELECT ?,?,?,?,?,EXISTS(SELECT 1 FROM body_store WHERE uid=?)""",
                (day,uid,slot,run,lane,uid)).rowcount==1
    err=None
    try:
        result=drain(db,request,limit,ordered=ordered,reserve=reserve)
        if result['failed']:
            err="page failure"
        return dict(result,lanes=lanes,slot=slot,at=now.isoformat(),calls=getattr(request,"calls",0)-calls)
    except Exception as exc:
        err=type(exc).__name__
        raise
    finally:
        db.execute("UPDATE fills SET cpu=?,rate_limited=?,sha=? WHERE run=?",
                   (time.process_time()-cpu,getattr(request,"limited",0)-limited,
                    getattr(request,"release",None),run))
        db.execute("""UPDATE fills SET finished=?,pending=(SELECT count(*) FROM body_queue),
          missing=(SELECT count(*) FROM archive LEFT JOIN body_store USING(uid) WHERE body_store.uid IS NULL),
          oldest=(SELECT min(coalesce(nullif(substr(json_extract(a.doc,'$.published'),1,10),''),date(a.received,'+9 hours'))) FROM body_queue JOIN archive a USING(uid)),
          calls=?,err=?,verified=(SELECT count(*) FROM body_store WHERE quality='FULL_TEXT_VERIFIED') WHERE run=?""",
          (time.time(),getattr(request,"calls",0)-calls,err,run))


def summary(db,now,trial):
    start=now.fromisoformat(trial["start"])
    end=start+timedelta(days=7)
    days=[]
    last=trial["missing"]
    pending=trial.get("pending")
    issues=[]
    metrics=any(r[1]=="rate_limited" for r in db.execute("PRAGMA table_info(fills)"))
    have_runs=db.execute("SELECT 1 FROM sqlite_master WHERE name='runs'").fetchone()
    for i in range(8):
        date=start.date()+timedelta(days=i)
        if date>now.date():
            break
        day=date.isoformat()
        runs=[dict(zip(("run","slot","end","pending","missing","oldest","calls","error","verified"),row)) for row in
              db.execute("SELECT run,slot,finished,pending,missing,oldest,calls,err,verified FROM fills WHERE day=? AND run>=? AND run<? ORDER BY run",(day,start.timestamp(),end.timestamp()))]
        missing=[]
        for slot in SLOTS:
            at=now.fromisoformat(day+'T'+slot+start.strftime('%z'))
            if start<=at<end and at+timedelta(minutes=12)<now and not any(
                    x['slot']==slot and x['run']>=at.timestamp()-5 for x in runs):
                missing.append(slot)
        counts={}
        sources={}
        sql="""SELECT a.origin,x.quality,count(*),sum(x.usable),sum(x.prior=0 AND x.usable),sum(x.lane='F')
               FROM allowance x JOIN archive a USING(uid) WHERE x.day=? AND x.run>=? AND x.run<? GROUP BY 1,2"""
        for source,quality,n,valid,fresh,recheck in db.execute(sql,(day,start.timestamp(),end.timestamp())):
            d=sources.setdefault(source,dict(attempts=0,usable=0,new_text=0,recheck=0))
            d["attempts"]+=n
            d["usable"]+=valid or 0
            d["new_text"]+=fresh or 0
            d["recheck"]+=recheck or 0
            d["rate"]=d["usable"]/d["attempts"]
            key=quality or "interrupted"
            counts[key]=counts.get(key,0)+n
        complete=[r for r in runs if r["end"]]
        after=complete[-1]['missing'] if complete else None
        incoming=db.execute("SELECT count(*) FROM archive WHERE date(received,'+9 hours')=?",(day,)).fetchone()[0]
        # Trial runs span two partial calendar days. Keep full-day intake separate.
        inflow=db.execute("""SELECT count(*) FROM archive WHERE date(received,'+9 hours')=?
            AND julianday(received)>=julianday(?) AND julianday(received)<julianday(?)""",
            (day,start.isoformat(),end.isoformat())).fetchone()[0]
        cpu,limited,old=db.execute("""SELECT sum(cpu),sum(rate_limited),sum(cpu IS NULL)
             FROM fills WHERE day=? AND run>=? AND run<?""",(day,start.timestamp(),end.timestamp())).fetchone() if metrics else (None,None,len(runs))
        observed=None
        if have_runs:
            rec=db.execute("""SELECT report FROM runs WHERE ok=1 AND json_extract(report,'$.day')=?
                ORDER BY started DESC LIMIT 1""",(day,)).fetchone()
            if rec:
                s=json.loads(rec[0])
                observed=dict(last=s.get("upstream"),alerts=[v for v in s.get("alerts",[]) if v.startswith("upstream")])
        after_pending=complete[-1]["pending"] if complete else None
        new_text=sum(d["new_text"] for d in sources.values())
        if missing or any(not r["end"] or r["error"] for r in runs):
            issues.append(day)
        days.append(dict(day=day,attempts=sum(counts.values()),incoming=incoming,quality=counts,sources=sources,trial_inflow=inflow,
                         measured_cpu=cpu,measured_429=limited,runs_without_metrics=old,
                         rechecks=sum(x["recheck"] for x in sources.values()),
                         missing_slots=missing,runs=runs,net=last-after if after is not None else None,
                         impact=observed,added_searchable=new_text,
                         pending_net=pending-after_pending if pending is not None and complete else None,
                         elapsed=sum(round(x["end"]-x["run"],2) for x in complete),
                         calls=sum(r["calls"] or 0 for r in runs),
                         errors=sum(n for q,n in counts.items() if q.startswith("failed:")),
                         verified_reads=counts.get("FULL_TEXT_VERIFIED",0)))
        if complete:
            pending=after_pending
        if after is not None:
            last=after
    return dict(incomplete_days=issues,added_searchable=sum(d["added_searchable"] for d in days),
                pending_net=trial["pending"]-pending if trial.get("pending") is not None else None,
                start=trial['start'],end=end.isoformat(),days=days,usd=0,net=trial['missing']-last,
                verdict="試験中" if now<end else "実行不足" if not any(d['attempts'] for d in days)
                else "未取得減少" if last<trial["missing"] else "未取得横ばい・増加")
