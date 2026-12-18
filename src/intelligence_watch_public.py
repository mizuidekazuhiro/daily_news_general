"""Durable issuer queue. Uses last successful Notion snapshot as read-only input.
Never writes to the watch DB. No direct publishing, search API or model calls.
"""
import collections
import datetime as dt
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import time
from urllib.parse import urlsplit

from src.intelligence_queue import exclusive
from src.intelligence_watch_discovery import clean, listing, permitted, sha, Fetcher
from src.intelligence_watch_document import extract
from src.intelligence_watch_inquiry import compile_query, locate, matcher, norm, stages

JST=dt.timezone(dt.timedelta(hours=9))
from src.intelligence_watch_inquiry import ISSUER_VERSION as VERSION,issuer_key
SCHEMA="""
CREATE TABLE IF NOT EXISTS source(
 id TEXT PRIMARY KEY, issuer TEXT NOT NULL, url TEXT NOT NULL, kind TEXT, parent TEXT,
 state TEXT, found REAL, due REAL, seen REAL, success REAL, failures INTEGER DEFAULT 0,
 error TEXT, etag TEXT, modified TEXT, raw TEXT, revision TEXT, final_url TEXT,
 UNIQUE(issuer,url));
CREATE INDEX IF NOT EXISTS pending ON source(state,due);
CREATE TABLE IF NOT EXISTS visit(
 id TEXT REFERENCES source, started REAL, status TEXT, code INTEGER, links INTEGER,
 attempt INTEGER, elapsed REAL, raw TEXT, PRIMARY KEY(id,started));
CREATE TABLE IF NOT EXISTS edge(parent TEXT REFERENCES source, child TEXT REFERENCES source,
 first REAL,last REAL, PRIMARY KEY(parent,child));
CREATE TABLE IF NOT EXISTS version(
 id TEXT REFERENCES source, at REAL, revision TEXT, raw TEXT, content TEXT, meta TEXT,
 PRIMARY KEY(id,at));
CREATE INDEX IF NOT EXISTS content_hash ON version(content);
CREATE TABLE IF NOT EXISTS passage(content TEXT PRIMARY KEY, units TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS fulltext USING fts5(content UNINDEXED,body,tokenize='trigram');
CREATE TABLE IF NOT EXISTS answer(
 id TEXT REFERENCES source, at REAL, config TEXT, matches TEXT, PRIMARY KEY(id,at,config));
CREATE TABLE IF NOT EXISTS candidate(entity TEXT,host TEXT,route TEXT,weight INTEGER,
 last REAL, PRIMARY KEY(entity,host,route));
CREATE TABLE IF NOT EXISTS cycle(started REAL PRIMARY KEY,finished REAL,stamp TEXT,summary TEXT);
CREATE TABLE IF NOT EXISTS policy(stamp TEXT PRIMARY KEY, settings TEXT);
"""


def pack(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True)


def install(db):
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(SCHEMA)


def enqueue(db,p,url,kind,now,parent=None):
    url=clean(url)
    uid=sha(p["id"]+"\n"+url)
    state="VERIFIED" if permitted(p,url) else "REVIEW_REQUIRED"
    db.execute("""INSERT INTO source(id,issuer,url,kind,parent,state,found,due)
                  VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING""",
               (uid,p["id"],url,kind,parent,state,now,now))
    if parent:
        db.execute("INSERT INTO edge VALUES(?,?,?,?) ON CONFLICT(parent,child) DO UPDATE SET last=excluded.last",
                   (parent,uid,now,now))
    return uid


def local(db,path,now):
    with sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True) as reader:
        reader.execute("BEGIN")
        record=reader.execute("SELECT report FROM runs WHERE ok=1 ORDER BY started DESC LIMIT 1").fetchone()
        report=json.loads(record[0])
        if report.get("cached"):
            raise RuntimeError("cached master")
        base=json.loads(reader.execute("SELECT value FROM snapshots WHERE id=?",(report["version"],)).fetchone()[0])
        config=json.loads(reader.execute("SELECT config FROM rq_log ORDER BY at DESC LIMIT 1").fetchone()[0])
        by_key={e["EntityKey"]:e for e in base["entities"]}
        domains=collections.Counter()
        proposals=collections.Counter()
        for host,info in reader.execute("SELECT source,info FROM selection"):
            if not valid_host(host):
                continue
            domains[host]+=1
            for key in json.loads(info).get("entities",[]):
                proposals[key,host,"mention"]+=1
        for key,e in by_key.items():
            names=[e["Name"]]+re.split(r"[|、;\n]",e.get("Aliases") or "")
            terms={slug(x) for x in names+[key.split(":")[-1]] if len(slug(x))>=4}
            for host,count in domains.items():
                if any(slug(x) in terms for x in host.split(".")):
                    proposals[key,host,"name"]+=count
            for raw in re.findall(r"https://[a-zA-Z0-9.-]+",e.get("Evidence") or ""):
                proposals[key,urlsplit(raw).hostname,"evidence"]+=1
            for t in base["targets"]:
                if t["Label"] in names and t.get("RSS"):
                    host=urlsplit(t["RSS"]).hostname
                    if valid_host(host):
                        proposals[key,host,"rss"]+=1
        # An article's host is a lead, never an issuer credential.
        if reader.execute("SELECT 1 FROM sqlite_master WHERE name='rq_hit'").fetchone():
            for q,host,n in reader.execute("""SELECT topic,source,count(*) FROM rq_hit
                   JOIN selection USING(uid) WHERE json_extract(detail,'$.weak')=0
                   GROUP BY topic,source"""):
                if q in config[1] and valid_host(host):
                    proposals["",host,"question:"+q]+=n
        if reader.execute("SELECT 1 FROM sqlite_master WHERE name='theme_config'").fetchone():
            latest=reader.execute("SELECT data FROM theme_config ORDER BY t DESC LIMIT 1").fetchone()
            for pid,row in json.loads(latest[0] if latest else "{}").items():
                try:
                    link=urlsplit(row.get("情報源候補") or "")
                    if link.scheme=="https" and valid_host(link.hostname) and not link.username:
                        proposals["",link.hostname,"suggested:"+pid]+=1
                except ValueError:
                    continue
        for q,spec in config[1].items():
            for name in spec.get("entities",[])+spec.get("related",[]):
                key=next((k for k,e in by_key.items() if e["id"]==name),None)
                if key:
                    for host in {h for k,h,v in proposals if k==key}:
                        proposals[key,host,"question:"+q]+=1
        for (key,h,route),count in proposals.items():
            db.execute("INSERT OR REPLACE INTO candidate VALUES(?,?,?,?,?)",(key,h,route,count,now))
    reader.close()
    return by_key,config,report


def valid_host(s):
    return s and re.fullmatch(r"[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}",s)


def slug(name):
    return re.sub("[^a-z0-9]","",norm(name))


def classify(units,plans,exclusions=None):
    # Do not join columns, pages or unrelated headlines. Even a direct hit is a lead.
    groups=collections.defaultdict(list)
    for idx,u in enumerate(units):
        groups[u["page"],u.get("column"),str(u.get("section",""))].append((idx,norm(u["text"])))
    answers=[]
    for (page,col,section),rows in groups.items():
        lines=[norm(section)]+[s for _,s in rows]
        joined=" ".join(lines)
        for q,tests in plans.items():
            if not tests:
                continue
            if not any(a.search(joined) or b.search(joined) for a,b in tests):
                continue
            hit=locate(lines,tests,matcher([]),matcher([]))
            if not hit:
                if sum(bool(a.search(joined) or b.search(joined)) for a,b in tests)<2:
                    continue
                hit=dict(method="partial",weak=True,stage=[],numbers=[],terms=[],evidence=[])
            if exclusions and q in exclusions and exclusions[q].search(joined):
                hit.update(method="excluded",weak=True,stage=[],numbers=[],evidence=[])
            refs=[]
            for n,_,_,_ in hit['evidence']:
                if n:
                    refs.append(rows[n-1][0])
            answers.append(dict(topic=q,page=page,column=col,indices=refs,method=hit['method'],
                       weak=hit['weak'],stage=hit['stage'],numbers=hit['numbers']))
    return answers


def preserve(db,uid,now,raw,doc):
    units=doc["units"]
    content=sha(pack(units))
    revision=sha(pack([norm(u["text"]) for u in units]))
    meta={k:v for k,v in doc.items() if k!="units"}
    if db.execute("INSERT OR IGNORE INTO passage VALUES(?,?)",(content,pack(units))).rowcount:
        db.execute("INSERT INTO fulltext VALUES(?,?)",(content,"\n".join(u["text"] for u in units)))
    db.execute("INSERT INTO version VALUES(?,?,?,?,?,?)",(uid,now,revision,raw,content,pack(meta)))
    return revision


class Deferred(RuntimeError):
    """Local time/request budget exhausted. No source failure."""


class TimedFetcher(Fetcher):
    def __init__(self,maximum,deadline):
        super().__init__(maximum)
        self.deadline=deadline

    def get(self,url,headers,limit):
        # Includes robots and each redirect. Respect crawl delay even at cutoff.
        if self.calls>=self.maximum or time.monotonic()>=self.deadline:
            raise Deferred("local_limit")
        return super().get(url,headers,limit)


def deadlines(started):
    # Task Scheduler includes standby and PowerShell manifest checks in PT16M.
    # Never increase the existing 650s collection window.
    now=time.monotonic()
    remaining=960-max(0,time.time()-started)
    return now+min(650,remaining-255),now+remaining-60


def evaluate(db,config,until=None):
    signature=issuer_key(config[1])
    plans={q:compile_query(spec) for q,spec in config[1].items()}
    for row in db.execute("""SELECT id,at,content FROM version v WHERE NOT EXISTS(
        SELECT 1 FROM answer a WHERE v.id=a.id AND v.at=a.at AND a.config=?)""",(signature,)):
        if until is not None and time.monotonic()>=until:
            raise Deferred("analysis_pending")
        units=json.loads(db.execute("SELECT units FROM passage WHERE content=?",(row[2],)).fetchone()[0])
        hits=classify(units,plans,{k:matcher(p["exclude"]) for k,p in config[1].items() if p.get("exclude")})
        with db:
            db.execute("INSERT INTO answer VALUES(?,?,?,?)",(row[0],row[1],signature,pack(hits)))
    return signature


def document(p,url):
    return bool(re.fullmatch(p["document"],urlsplit(url).path,re.I))


def queue_images(folder,raw,data,pages):
    """Off-line review only. The original and its quality assessment remain intact."""
    if not pages or not data.startswith(b"%PDF-"):
        return
    import pypdfium2 as pdf
    out=folder/"ocr"
    out.mkdir(exist_ok=True)
    with pdf.PdfDocument(data) as book:
        for n in pages:
            if shutil.disk_usage(out).free<4*1024**3:
                raise OSError("disk")
            dest=out/(raw+"-"+str(n)+".png")
            if not dest.exists():
                page=book[n-1]
                bitmap=page.render(scale=min(3.3,2900/max(page.get_size())))
                bitmap.to_pil().save(dest.with_suffix(".tmp"),format="PNG")
                dest.with_suffix(".tmp").replace(dest)
                bitmap.close()
                page.close()


def receive(db,fetcher,row,p):
    uid=row['id']
    last=db.execute("SELECT max(started) FROM visit WHERE id=?",(uid,)).fetchone()[0]
    now=max(time.time(),(last or 0)+0.000001)
    url=row['url']
    headers={k:row[v] for k,v in (("If-None-Match","etag"),("If-Modified-Since","modified")) if row[v]}
    # A parser upgrade needs one fresh pass over each index, even on a 304.
    db.execute("CREATE TABLE IF NOT EXISTS index_parser(id TEXT PRIMARY KEY,version INTEGER)")
    refresh=not document(p,url) and not db.execute(
        "SELECT 1 FROM index_parser WHERE id=? AND version=2",(uid,)).fetchone()
    if refresh:
        headers={}
    status="FAILED"
    n=code=None
    before=fetcher.calls
    wait=3600*p["hours"]
    raw=None
    with db:
        db.execute("INSERT INTO visit(id,started,status) VALUES(?,?,'INTERRUPTED')",(uid,now))
        db.execute("UPDATE source SET seen=?,due=? WHERE id=?",(now,now+3600,uid))
    try:
        code,h,data,url=fetcher.fetch(p,url,headers)
        if code==304 and row['raw']:
            status="NOT_MODIFIED"
        elif code in (401,403,451):
            raise PermissionError("http_"+str(code))
        elif code!=200 or not data:
            raise RuntimeError("http_"+str(code))
        else:
            raw=sha(data)
            status="SAME_BYTES"
            with db:
                if raw!=row['raw'] or refresh:
                    status="NEW" if not row["raw"] else "CHANGED"
                    if document(p,url):
                        doc=extract(data,h.get("Content-Type",""),url)
                        if getattr(fetcher,"review_folder",None) and doc.get("ocr"):
                            try:
                                queue_images(fetcher.review_folder,raw,data,doc["ocr"])
                            except Exception as e:
                                doc["render_error"]=type(e).__name__
                        if not doc['units']:
                            raise ValueError(doc['quality'])
                        revision=preserve(db,uid,now,raw,doc)
                        if revision==row["revision"]:
                            status="SAME_TEXT"
                    else:
                        if data.startswith(b"%PDF-"):
                            raise ValueError("format")
                        links=listing(data,url)
                        n=len(links)
                        if not n:
                            raise ValueError("layout")
                        for child,kind in links.items():
                            enqueue(db,p,child,kind,now,uid)
                        db.execute("INSERT OR REPLACE INTO index_parser VALUES(?,2)",(uid,))
                        revision=sha(pack(links))
                        if revision==row["revision"]:
                            status="SAME_INDEX"
                    db.execute("UPDATE source SET revision=?,raw=?,etag=?,modified=?,final_url=? WHERE id=?",
                               (revision,raw,h.get("ETag"),h.get("Last-Modified"),url,uid))
        if document(p,url):
            wait=max(wait,7*86400)
        with db:
            db.execute("""UPDATE source SET state='ACTIVE',success=?,due=?,failures=0,error=NULL WHERE id=?""",
                       (now,now+wait-600,uid))
    except Deferred:
        status="DEFERRED"
        with db:
            db.execute("UPDATE source SET seen=?,due=? WHERE id=?",(row['seen'],row['due'],uid))
    except Exception as error:
        status=str(error) if type(error) in (RuntimeError,ValueError,PermissionError) and re.fullmatch(
                r"[a-zA-Z0-9_]{1,40}",str(error)) else type(error).__name__
        state="RESTRICTED" if isinstance(error,PermissionError) else "TEMPORARILY_UNAVAILABLE"
        if status=="redirect_review":
            state="REVIEW_REQUIRED"
        if code==429 and h.get("Retry-After"):
            delay=h.get("Retry-After")
            if delay.isdigit():
                wait=max(wait,int(delay))
            else:
                from email.utils import parsedate_to_datetime
                try:
                    wait=max(wait,parsedate_to_datetime(delay).timestamp()-now)
                except (ValueError,TypeError):
                    wait=max(wait,86400)
        with db:
            db.execute("UPDATE source SET error=?,failures=failures+1,state=?,due=? WHERE id=?",
                       (status,state,now+max(wait,min(86400*7,3600*2**min(7,row['failures']))),uid))
    with db:
        db.execute("UPDATE visit SET status=?,code=?,links=?,attempt=?,elapsed=?,raw=? WHERE id=? AND started=?",
                   (status,code,n,fetcher.calls-before,time.time()-now,raw,uid,now))
    return status



def order(row,policy,now,plans):
    link=row["url"]
    # Revisit entry points, then interleave exploration and archival processing.
    age=int((now-row["due"])/86400)
    weight=sum(n for pattern,n in policy.get("boost",[]) if re.search(pattern,link,re.I))
    term=norm(link)
    for spec in plans.values():
        weight+=sum(any(norm(x) in term for x in group) for group in spec["groups"])
    years=[int(y) for y in re.findall(r"20[0-9]{2}",link)]
    if years:
        weight+=max(0,8-(dt.datetime.fromtimestamp(now,JST).year-max(years)))*6
    return (row["parent"] is not None,-age*8-weight,row["found"],row["id"])


def cycle(db,path,rules,fetcher,deadline,until=None):
    start=time.time()
    cpu=time.process_time()
    install(db)
    with db:
        entities,config,report=local(db,path,start)
        stamp=sha(pack(rules))
        db.execute("INSERT OR IGNORE INTO policy VALUES(?,?)",(stamp,pack(rules)))
        db.execute("INSERT INTO cycle(started,stamp) VALUES(?,?)",(start,stamp))
        policies={}
        for p in rules['issuers']:
            k=p["id"]
            if k in policies or not p["terms"] or p.get("external_ai") is not False:
                raise ValueError("policy")
            if k.startswith("company:") and (k not in entities or entities[k].get("Watch")=="Stop"
                                              or entities[k].get("Status")!="Active"):
                continue
            policies[k]=p
            for url in p["entry"]:
                if not permitted(p,url):
                    raise ValueError("unreviewed")
                enqueue(db,p,url,"root",start)
        for key,uid,url,state in db.execute("SELECT issuer,id,url,state FROM source"):
            if key not in policies or not permitted(policies[key],url):
                if state in ("ACTIVE","VERIFIED","TEMPORARILY_UNAVAILABLE"):
                    db.execute("UPDATE source SET state='INACTIVE' WHERE id=?",(uid,))
            elif state in ("INACTIVE","REVIEW_REQUIRED") and not db.execute(
                    "SELECT error FROM source WHERE id=?",(uid,)).fetchone()[0]:
                db.execute("UPDATE source SET state='VERIFIED' WHERE id=?",(uid,))
    prepared=time.monotonic()
    attempts=collections.Counter()
    while time.monotonic()<deadline and fetcher.calls<fetcher.maximum:
        count=0
        for key,p in policies.items():
            if time.monotonic()>=deadline or fetcher.calls>=fetcher.maximum:
                break
            eligible=[r for r in db.execute("""SELECT * FROM source WHERE issuer=? AND state IN
                ('VERIFIED','ACTIVE','TEMPORARILY_UNAVAILABLE') AND due<=?""",(key,time.time()))
                if urlsplit(r['url']).hostname not in fetcher.blocked]
            if not eligible:
                continue
            row=min(eligible,key=lambda r:order(r,p,start,config[1]))
            status=receive(db,fetcher,row,p)
            if status not in {"NEW","CHANGED","SAME_TEXT","SAME_BYTES","NOT_MODIFIED","SAME_INDEX","robots","redirect_review"}:
                fetcher.blocked.add(urlsplit(row["url"]).hostname)
            attempts[status]+=1
            count+=1
        if not count:
            break
    if until is not None and not attempts and time.monotonic()>=deadline:
        raise Deferred("collection_pending")
    fetched=time.monotonic()
    sig=evaluate(db,config,until)
    if until is not None and time.monotonic()>=until:
        raise Deferred("report_pending")
    result=dict(start=start,seconds=round(time.time()-start,2),cpu=round(time.process_time()-cpu,2),
        collection_s=round(fetched-prepared,3),evaluation_s=round(time.monotonic()-fetched,3),attempts=attempts,calls=fetcher.calls,config=sig,watch=report["version"],watch_day=report["day"],
        states=dict(db.execute("SELECT state,count(*) FROM source GROUP BY state")),
        questions=len(config[1]),usd=0,notion=0,version=VERSION)
    with db:
        db.execute("UPDATE cycle SET finished=?,summary=? WHERE started=?",(time.time(),pack(result),start))
    return result


def describe(db,result):
    sig=result["config"]
    start=result["start"]
    recent=db.execute("""SELECT v.id,v.at,v.revision,s.issuer,v.meta,a.matches,
        (SELECT p.revision FROM version p WHERE p.id=v.id AND p.at<v.at ORDER BY p.at DESC LIMIT 1)
        FROM version v JOIN source s USING(id) JOIN answer a USING(id,at) WHERE a.config=?
        AND s.state='ACTIVE' ORDER BY v.at DESC""",(sig,))
    rows=[]
    seen=set()
    changes=0
    topics=set()
    for uid,at,rev,issuer,meta,hits,previous in recent:
        if uid in seen:
            continue
        seen.add(uid)
        d=json.loads(meta)
        linked=json.loads(hits)
        if at>=start and previous and previous!=rev:
            changes+=1
        topics.update(h["topic"] for h in linked)
        rows.append((issuer,uid,d["pages"],d["processed"],len(d['ocr']),d['quality'],linked))
    today=dt.datetime.fromtimestamp(start,JST).date()
    revised=collections.Counter()
    for at, in db.execute("""WITH history AS (SELECT at,revision,
           lag(revision) OVER(PARTITION BY id ORDER BY at) AS old FROM version)
           SELECT at FROM history WHERE old<>revision"""):
        date=dt.datetime.fromtimestamp(at,JST).date()
        revised["today"]+=int(date==today)
        revised["week"]+=int(0<=(today-date).days<7)
        revised["month"]+=int(date.replace(day=1)==today.replace(day=1))
    return dict(start=start,documents=len(rows),linked=sum(bool(x[-1]) for x in rows),
        today=revised["today"],week=revised["week"],month=revised["month"],
        questions=len(topics),changes=changes,pages=sum(x[2] for x in rows),processed=sum(x[3] for x in rows),
        review=result["states"].get("REVIEW_REQUIRED",0),waiting=result["states"].get("VERIFIED",0),
        failed=sum(result["states"].get(k,0) for k in ("RESTRICTED","TEMPORARILY_UNAVAILABLE")),
        calls=result['calls'])


def checkpoint(folder,started,phase):
    tmp=folder/"progress.next"
    tmp.write_text(pack(dict(launched=started,at=time.time(),phase=phase)),encoding="utf8")
    tmp.replace(folder/"progress.json")


def published(folder,latest):
    try:
        status=json.loads((folder/"status.json").read_text("utf8"))
        return status["result"]["start"]==latest and (folder/"research.html").is_file()
    except (OSError,ValueError,KeyError,TypeError):
        return False


def main():
    if os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"):
        raise RuntimeError("local only")
    logging.disable(logging.CRITICAL)
    folder=Path(os.environ["LOCALAPPDATA"])/"CompanyIntelligence"/"watch"/"public"
    from contextlib import closing
    with exclusive(folder):
        if shutil.disk_usage(folder).free<3*1024**3:
            raise RuntimeError("space")
        launch=float(os.environ.get("WATCH_PUBLIC_STARTED",time.time()))
        deadline,until=deadlines(launch)
        checkpoint(folder,launch,"startup")
        if time.monotonic()>=deadline:
            checkpoint(folder,launch,"startup_pending")
            raise Deferred("startup_pending")
        rules=json.loads((folder/"origins.json").read_text("utf8"))
        with closing(sqlite3.connect(folder/"public.db")) as db:
            db.row_factory=sqlite3.Row
            if db.execute("PRAGMA quick_check").fetchone()[0]!="ok":
                raise RuntimeError("integrity")
            last=db.execute("SELECT 1 FROM sqlite_master WHERE name='cycle'").fetchone()
            if last:
                latest=db.execute("SELECT max(started) FROM cycle WHERE finished IS NOT NULL").fetchone()[0]
                if latest and time.time()-latest<6*3600 and published(folder,latest):
                    checkpoint(folder,launch,"recent")
                    print("Recent run; no network access")
                    return
            fetcher=TimedFetcher(min(48,rules["limit"]),deadline)
            fetcher.review_folder=folder
            checkpoint(folder,launch,"collecting")
            try:
                result=cycle(db,folder.parent/"watch.db",rules,fetcher,deadline,until)
            except Deferred as exc:
                checkpoint(folder,launch,str(exc))
                raise
            checkpoint(folder,launch,"reporting")
            result["sha"]=Path(__file__).resolve().parents[1].name
            brief=describe(db,result)
            from src.intelligence_watch_public_report import report_html
            report=folder/"research.next"
            report.write_text(report_html(db,folder.parent/"watch.db",result,brief),encoding="utf8")
            report.replace(folder/"research.html")
            tmp=folder/"status.next"
            tmp.write_text(pack(dict(summary=brief,result=result)),encoding="utf8")
            tmp.replace(folder/"status.json")
            checkpoint(folder,launch,"published")
            if (folder/"ocr").is_dir() and time.monotonic()+80<until:
                import subprocess
                exe=Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
                command=Path(__file__).resolve().parents[1]/"scripts/watch_ocr.ps1"
                try:
                    subprocess.run([str(exe),"-NoProfile","-NonInteractive","-File",str(command),
                                    "-Folder",str(folder/"ocr")],timeout=80,check=True,creationflags=subprocess.CREATE_NO_WINDOW)
                    state="completed"
                except (OSError,subprocess.SubprocessError) as e:
                    state=type(e).__name__
                (folder/"ocr-status.json").write_text(pack(dict(time=time.time(),state=state)),encoding="utf8")
            print(pack(brief))


if __name__=="__main__":
    main()
