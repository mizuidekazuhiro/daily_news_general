"""Local operational receipts. A successful replay does not prove a scheduled run."""
from contextlib import closing
from datetime import datetime,timedelta,timezone
import json
import shutil
import sqlite3

JST=timezone(timedelta(hours=9))


def read(path):
    return json.loads(path.read_text('utf-8-sig'))


def save(path,value):
    temp=path.with_suffix(".next")
    temp.write_text(json.dumps(value,ensure_ascii=False,indent=1),"utf8")
    temp.replace(path)


def connect(p):
    return closing(sqlite3.connect(p.as_uri()+"?mode=ro",uri=True,timeout=6))


def snapshot(root,now,sha):
    # Immutable weekly restore point. Never prune files under an operator's control.
    target=root/"backups"/now.strftime("%G-W%V")
    if (target/"verified.json").exists():
        return read(target/"verified.json")
    files=["watch.db","public/public.db"]
    if shutil.disk_usage(root).free<sum((root/p).stat().st_size for p in files)+4*1024**3:
        raise OSError("disk reserve")
    stage=target.with_suffix(".pending")
    stage.mkdir(parents=True,exist_ok=True)
    result=dict(time=now.isoformat(),sha=sha,counts={})
    for name in files:
        dest=stage/name
        dest.parent.mkdir(exist_ok=True)
        with connect(root/name) as source, closing(sqlite3.connect(dest)) as copy:
            source.backup(copy,pages=512)
            if copy.execute("pragma quick_check").fetchall()!=[("ok",)]:
                raise ValueError("database check")
            for table in (["archive","selection","rq_hit","reference_history","runs"] if name=="watch.db"
                          else ["version","source"]):
                result["counts"][table]=copy.execute("select count(*) from "+table).fetchone()[0]
    for name in ["watch-owner.json","watch-sources.json","public/owner.json","public/origins.json",
                 "bulletin/target.json","bulletin/status.json","watch-run.json","trial-owner.json","checked-notes.json"]:
        if (root/name).is_file():
            (stage/name).parent.mkdir(exist_ok=True)
            shutil.copyfile(root/name,stage/name)
    shutil.copytree(root/"bulletin/bi",stage/"bulletin/bi",dirs_exist_ok=True)
    save(stage/"verified.json",result)
    stage.rename(target)
    return result


def gaps(start,today,days):
    result={}
    for i in range(1,(today-start).days):
        key=str(start+timedelta(days=i))
        missing=[k for k in ("official","watch","publication") if not days.get(key,{}).get(k)]
        if missing:
            result[key]=missing
    return result


def observe(root,now,sha):
    path=root/"operations.json"
    data=read(path) if path.is_file() else {"releases":{}}
    run=data["releases"].setdefault(sha,dict(start=str(now.date()),days={}))
    day=run["days"].setdefault(str(now.date()),{})
    stats=read(root/"watch-run.json")
    official=read(root/"public/status.json")["result"]
    start=datetime.fromisoformat(run["start"]).date()
    run["missing"]=gaps(start,now.date(),run["days"])
    run["review"]={str(n):str(start+timedelta(days=n+1)) for n in (3,7,30)}
    with connect(root/"watch.db") as db:
        def count(table):
            return db.execute("select count(*) from "+table).fetchone()[0]
        day.update(archive=count("archive"),pending=count("body_queue"),linked=count("rq_hit"),
                   selected=count("selection where selected"),sample=count("selection_sample"),
                   verified=count("body_store where quality='FULL_TEXT_VERIFIED'"),
                   unprocessed=count("archive where dirty"))
        if count("sqlite_master WHERE name='current_body_review'"):
            day["basic_current"]=count("""current_body_review c JOIN body_review d USING(uid,signature)
                JOIN body_store b USING(uid) JOIN archive a USING(uid) WHERE b.hash=d.body_hash
                AND b.clean<>'' AND b.edited IS json_extract(a.doc,'$.edited') AND a.dirty=0""")
        day["feeds"]=dict(db.execute("select source,count(*) from selection where day=? group by source",(str(now.date()),)))
        day["absent_review"]=[r[0] for r in db.execute("""select source from selection
            where day between ? and ? group by source having count(distinct day)>=8""",
            (str(now.date()-timedelta(days=14)),str(now.date()-timedelta(days=1)))) if r[0] not in day["feeds"]]
        day["body_status"]=dict(db.execute("SELECT quality,count(*) FROM body_store GROUP BY quality"))
        day["dirty_since"]=db.execute("""SELECT min(fetched) FROM archive JOIN body_store USING(uid)
            WHERE dirty>0 AND edited IS json_extract(doc,'$.edited')""").fetchone()[0]
        day["full_pending"]=count("""body_store b JOIN selection s USING(uid) JOIN archive a USING(uid)
            LEFT JOIN reading r USING(uid) WHERE b.quality='FULL_TEXT_VERIFIED' AND b.edited IS json_extract(a.doc,'$.edited')
            AND (a.dirty OR r.hash IS NOT b.hash)""")
        day["theme_pending"]=count("selection s LEFT JOIN rq_scan i USING(uid) WHERE i.rev IS NOT s.revision")
        day["ingested"]=db.execute("SELECT count(*) FROM archive WHERE date(received,'+9 hours')=?",(str(now.date()),)).fetchone()[0]
        day["boilerplate"]=dict(db.execute("""SELECT source,count(*) FROM selection JOIN body_store USING(uid)
            WHERE quality='BOILERPLATE' GROUP BY source"""))
        day["alerts"]=[]
        if count("sqlite_master WHERE name='rq_followup'"):
            day["followups"]=dict(db.execute("SELECT topic,count(*) FROM rq_followup GROUP BY topic"))
            day["preview_review"]=count("preview_review") if count("sqlite_master WHERE name='preview_review'") else None
        if "basic_current" in day:
            day["basic_pending"]=count("""body_store b JOIN archive a USING(uid) WHERE
                b.clean<>'' AND b.edited IS json_extract(a.doc,'$.edited')""")-day["basic_current"]
            if day["basic_pending"]>day["unprocessed"] and stats["sha"]==sha and stats["ok"]:
                day["alerts"].append("basic_review_gap")
        if day["dirty_since"] and now.timestamp()-day["dirty_since"]>48*3600:
            day["alerts"].append("body_recheck_over_48h")
        days=sorted((k,v)for k,v in run["days"].items()if k<str(now.date()) and "full_pending"in v)
        if len(days)>=2 and day["full_pending"] and all(day["full_pending"]>=v["full_pending"]>0 for _,v in days[-2:]):
            day["alerts"].append("full_analysis_backlog")
        if days:
            prior=days[-1][1].get("boilerplate",{})
            day["alerts"].extend("quality:"+k for k,v in day["boilerplate"].items()
                                 if v-prior.get(k,0)>=max(5,prior.get(k,0)))
        run["trial"]=[list(r) for r in db.execute("select day,slot,finished,calls,err from fills where day>=? order by run",(str(start),))]
    collected=datetime.fromtimestamp(official["start"],JST)
    day.update(official=official.get("sha")==sha and collected.date()==now.date() and bool(official["attempts"]),
               watch=stats["sha"]==sha and stats["ok"] and str(now.date())==stats["day"],
               asof=stats["finished"],official_start=collected.isoformat(),free_gb=round(shutil.disk_usage(root).free/1e9,1))
    save(path,data)
    return (f"\n運用記録　公式巡回 {collected:%m/%d %H:%M}　記事照合 {stats['finished'][:16]}　"
            f"全文確認 {day['verified']}　取得待ち {day['pending']}　再処理待ち {day['unprocessed']}　"
            f"前日までの未確認 {len(run['missing'])}日　直近の週次保存 {data.get('backup','未確認')}　"
            f"媒体別ゼロ要確認 {len(day['absent_review'])}（休刊を含む可能性）")


def finish(root,now,sha,record):
    path=root/"operations.json"
    data=read(path)
    day=data["releases"][sha]["days"][str(now.date())]
    day["last_attempt"]=record
    if record.get("ok") and record.get("digest"):
        day["publication"]=record["time"]
        if isinstance(record["digest"],dict) and record["digest"].get("quality"):
            day["quality"]=record["digest"]["quality"]
    save(path,data)
    if record.get("ok"):
        data["backup"]=snapshot(root,now,sha)["time"][:10]
        save(path,data)
