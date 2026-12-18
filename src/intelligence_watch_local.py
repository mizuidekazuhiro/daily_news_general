"""Incremental, local watch projection. This module has no Notion write client."""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import socket
import time
from urllib.parse import urlsplit

from src.intelligence_identity import normalize
from src.intelligence_queue import authorize, exclusive, Inbox
from src.intelligence_watch import Monitor, article, project_index
from src.intelligence_watch_bridge import bind
from src.intelligence_watch_settings import Reader, refresh, key_for, encode, terms
from src.intelligence_watch_run import ReadOnly, public_feed
from src.intelligence_watch_store import transaction, Journal

JST = timezone(timedelta(hours=9))
MODE = "READ_ONLY_LOCAL"


def atomic(path, text):
    tmp = path.with_suffix(path.suffix + ".new")
    tmp.write_text(text, "utf8")
    tmp.replace(path)


def connect(q):
    Journal(q)
    db = q.db
    db.executescript("""
        CREATE TABLE IF NOT EXISTS archive(uid TEXT PRIMARY KEY, origin TEXT, received TEXT,
            doc TEXT, plain TEXT, digest TEXT, dirty INTEGER, result TEXT);
        CREATE INDEX IF NOT EXISTS todo ON archive(dirty DESC,received DESC);
        CREATE TABLE IF NOT EXISTS candidates(uid TEXT PRIMARY KEY,digest TEXT,enter REAL,
            lane TEXT,reason TEXT,state TEXT,version TEXT,updated REAL);
        CREATE INDEX IF NOT EXISTS group_key ON candidates(digest);
        CREATE TABLE IF NOT EXISTS history(uid TEXT,version TEXT,result TEXT,at REAL);
        CREATE TABLE IF NOT EXISTS runs(started REAL PRIMARY KEY,ok INTEGER,report TEXT);
    """)
    return db


def save(db, k, v):
    db.execute("INSERT OR REPLACE INTO cursor_state VALUES (?,?)", (k, encode(v)))


def get(db, k, default=None):
    row = db.execute("SELECT v FROM cursor_state WHERE k=?", (k,)).fetchone()
    return json.loads(row[0]) if row else default


def upsert(db, a, priority=2):
    uid = a["id"]
    from src.intelligence_watch_bounds import preview_text
    clean=preview_text(a["text"])
    previous = db.execute("SELECT doc FROM archive WHERE uid=?", (uid,)).fetchone()
    if previous and json.loads(previous[0]) == a:
        return 0
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='body_store'").fetchone():
        from src.intelligence_watch_body import index, schedule, log_preview
        log_preview(db,a)
        cached=db.execute("SELECT clean FROM body_store WHERE uid=? AND edited IS ?",(uid,a.get("edited"))).fetchone()
        if cached is not None:
            clean=cached[0]
        index(db,uid,normalize(a["title"]+" "+clean))
        if a["source"] in ("general","nikkei"):
            db.execute("DELETE FROM body_queue WHERE uid=?",(uid,))
            schedule(db,a,0 if a.get("processed") else 1)
    doc = encode(a)
    # Group identical reports for display only. Evidence and row identity never collapse.
    digest = key_for([a["published"], normalize(a["title"]) or uid])
    data=(a.get("seen") or a["published"],doc,normalize(a["title"]+" "+clean),digest,priority)
    # SQLite can propagate an outer UPSERT conflict policy to queue triggers.
    # An edit to an already queued article must keep its original queue entry.
    if previous:
        db.execute("UPDATE archive SET received=?,doc=?,plain=?,digest=?,dirty=? WHERE uid=?",(*data,uid))
    else:
        db.execute("INSERT INTO archive VALUES(?,?,?,?,?,?,?,NULL)",(uid,a["source"],*data))
    return int(not previous)


def seed(db, path, expected, since):
    """Interrupted imports replay at most one chunk. No network or historical job flood."""
    if get(db, "bootstrap"):
        return
    h = sha256()
    with path.open("rb") as f:
        for line in f:
            h.update(line)
    if h.hexdigest() != expected:
        raise ValueError("Bad seed hash")
    with path.open("rb") as f:
        f.seek(get(db, "progress", 0))
        while True:
            with transaction(db):
                for _ in range(500):
                    line = f.readline()
                    if not line:
                        save(db, "bootstrap", expected)
                        for key in ("general", "nikkei"):
                            save(db, key, since)
                        return
                    a = json.loads(line)
                    # Only the first monthly issue's local history is screened on bootstrap.
                    start = datetime.fromisoformat(since) - timedelta(days=30)
                    upsert(db, a, 1 if a["seen"] >= start.isoformat() else 0)
                save(db, "progress", f.tell())


def invalidate(db, cfg, projects):
    # Compare the effective business data, not editor timestamps.
    def content(r):
        return {k: v for k, v in r.items() if k not in ("edited","created","UpdatedAt")}
    shared = [cfg.patterns, cfg.topics, {k:v for k,v in cfg.values.items() if k!="recall"}, [content(r) for r in cfg.rules]]
    specs = {k: [sorted(v["entities"]), v["anchors"], v["headline"], v["status"], v["since"]]
             for k,v in projects.items()}
    now = {"entities": {k: content(r) for k, r in cfg.people.items()},
           "shared": key_for(shared), "specs": specs}
    old = get(db, "effective")
    # Upgrade a known empty-anchor snapshot only after proving its full old fingerprint.
    if old and "specs" not in old:
        baseline = [[k, [], [], [], projects[k]["status"]] for k in sorted(projects)]
        if old["shared"] == key_for([*shared,baseline]):
            old.update(shared=now["shared"],specs={})
    with transaction(db):
        if old and old["shared"] != now["shared"]:
            db.execute("UPDATE archive SET dirty=1 WHERE dirty=0")
        elif old:
            changed = set()
            for pid in old["specs"].keys() | specs.keys():
                if old["specs"].get(pid) != specs.get(pid):
                    for snapshot in (old,now):
                        changed.update(snapshot["specs"].get(pid,[[]])[0])
            words = set()
            for k in old["entities"].keys() | now["entities"].keys():
                rows = [s["entities"].get(k) for s in (old,now)]
                if rows[0] != rows[1] or k in changed:
                    words.update(normalize(t) for r in rows if r for t in terms(r))
                    for child, parent, *_ in cfg.links:
                        if k == parent:
                            words.update(normalize(t) for t in terms(cfg.people[child]))
            if words:
                db.create_function("affected",1,lambda s: any(w in s for w in words))
                db.execute("UPDATE archive SET dirty=1 WHERE dirty=0 AND affected(plain)")
                db.create_function("affected",1,None)
        save(db, "effective", now)


def pull(db, source, items, stamp, stats):
    total = fresh = 0
    with transaction(db):
        for a in items:
            total += 1
            changed = db.execute("SELECT doc FROM archive WHERE uid=?",(a["id"],)).fetchone()
            if changed and json.loads(changed[0]) != a:
                stats["updated_articles"] = stats.get("updated_articles",0)+1
            fresh += upsert(db, a)
        db.execute("INSERT INTO status_log VALUES(?,?,1,?,?)", (source, stamp, total, str(fresh)))
        save(db, source, datetime.fromtimestamp(stamp, timezone.utc).isoformat())
    stats["sources"][source] = dict(rows=total, new=fresh, success=stamp)


def read_feed(target, approved):
    url = target["RSS"]
    if url not in approved:
        raise ValueError("Unapproved feed")
    for i in range(3):
        try:
            rows = list(public_feed(url, [urlsplit(url).hostname]))
            if not rows:
                raise ValueError("No usable items")
            return rows
        except Exception:
            if i == 2:
                raise
            time.sleep(2**i)


def evaluate(db, engine, day, stats, limit):
    for _ in range(limit):
        rows = db.execute("""SELECT * FROM archive WHERE dirty>0 ORDER BY
           substr(json_extract(doc,'$.published'),1,10)=? DESC,dirty DESC,received DESC LIMIT 250""",(day,)).fetchall()
        if not rows:
            break
        with transaction(db):
            for row in rows:
                a = json.loads(row["doc"])
                from src.intelligence_watch_body import enriched
                full = enriched(db,a)
                r = engine.route(full, day)
                if full is not a:
                    from src.intelligence_watch_bounds import preview_text
                    baseline = engine.route(dict(a,text=preview_text(a["text"])),day)
                    r["body_quality"] = full["coverage"]
                    # A body-only link must survive a paragraph-level check.
                    additions = set(r["links"])-set(baseline["links"])
                    if additions:
                        supported = set()
                        for line in full["text"].splitlines():
                            passage = engine.route(dict(a,title="",text=line),day)
                            supported.update(passage["links"])
                        if additions-supported or len(r["links"])>1 or full["coverage"]!="FULL_TEXT_VERIFIED":
                            r.update(decision="check_identity",notify=False)
                    if set(baseline["links"])-set(r["links"]):
                        r.update(decision="check_identity",notify=False)
                        r["previous_links"]=baseline["links"]
                uid = row["uid"]
                stats["evaluated"][r["primary"] or "other"] += 1
                reason = r["decision"]
                prior = db.execute("SELECT * FROM candidates WHERE uid=?", (uid,)).fetchone()
                active = reason in ("analyze", "signal", "explore", "check_identity", "discovery")
                # Preserve legacy decisions without equating its marker with confirmation.
                if prior or active or a.get("processed") or r["primary"]=="T1":
                    state = ("legacy" if a.get("processed") else "proposal" if active
                             else "mention" if r["primary"]=="T1" else "retained")
                    if state == "proposal" and (not prior or prior["state"] != state):
                        stats["added"] += 1
                    db.execute("""INSERT INTO candidates VALUES(?,?,?,?,?,?,?,?)
                        ON CONFLICT(uid) DO UPDATE SET digest=excluded.digest,lane=excluded.lane,
                        reason=excluded.reason,state=excluded.state,version=excluded.version,updated=excluded.updated""",
                        (uid,row["digest"],time.time(),r["primary"],reason,state,r["version"],time.time()))
                    if row["result"] != encode(r):
                        db.execute("INSERT INTO history VALUES(?,?,?,?)", (uid,r["version"],encode(r),time.time()))
                db.execute("UPDATE archive SET dirty=0,result=? WHERE uid=?", (encode(r),uid))


def brief(db, cfg, engine, approved):
    proposals = list(cfg.plan())
    for k, r in cfg.people.items():
        if not r.get("Watch") or k in cfg.paused:
            continue
        active = [z["Label"] for z in cfg.targets
                  if k in engine.names.entities(normalize(z["Label"]+" "+(z.get("Query") or "")))]
        urls = [z["RSS"] for z in cfg.feeds if z["RSS"] in approved]
        matches, peers, tags = [], Counter(), Counter()
        for term in terms(r):
            for row in db.execute("""SELECT uid,doc FROM archive WHERE instr(plain,?)>0
                                    ORDER BY received DESC LIMIT 15""",(normalize(term),)):
                from src.intelligence_watch_body import enriched
                a = enriched(db,json.loads(row["doc"]))
                names = engine.names.entities(normalize(a["title"]+" "+a["text"]))
                if k in names and row["uid"] not in [m["id"] for m in matches]:
                    peers.update(cfg.people[z]["Name"] for z in names-{k} if z not in cfg.paused)
                    tags.update(engine.tags.find(normalize(a["title"]+" "+a["text"])))
                    matches.append({"id":row["uid"],"date":a["published"],"title":a["title"],"url":a.get("url")})
        matches.sort(key=lambda m:m["date"] or "",reverse=True)
        query_terms = {t for z in cfg.targets if z["Label"] in active
                       for t in (z.get("Query") or "").replace("、",",").split(",")
                       if t.strip() and normalize(t) not in engine.known}
        candidates = {z.get("RSS") for z in cfg.raw["targets"] if z.get("RSS") and
                      k in engine.names.entities(normalize(z["Label"]+" "+(z.get("Query") or "")))}
        if r.get("Evidence"):
            candidates.add(r["Evidence"])
        yield dict(entity=k,name=r["Name"],watch=r["Watch"],approved_feeds=urls,
                   cases=[p["name"] for p in engine.projects.values() if k in p["entities"]],
                   origins=sorted(z for z in candidates if z.startswith("https://")),
                   co_mentions=peers.most_common(8),tags=tags.most_common(12),
                   query_terms=sorted(query_terms),registered_terms=terms(r),
                   active_queries=active,search_review=[z["query"] for z in proposals if z["entity"]==k],
                   conflict=[s for s,v in cfg.conflicts.items() if k in v],evidence=matches[:15],
                   verified_relations=[v for v in cfg.links if k in v[:2] and v[3] and v[4]])


def run(root, reader, owner, db, stats, now):
    cfg, stale, stamp = refresh(db, reader.config)
    stats.update(version=cfg.version, cached=stale, fetched=stamp)
    if stale:
        raise RuntimeError("Settings unavailable")
    originals = list(reader.rows("projects"))
    projects = project_index(bind(originals,cfg))
    engine = Monitor(cfg, projects)
    body_limit = owner.get("body_limit",0)
    if body_limit:
        from src.intelligence_watch_body import initialize, drain, schedule
        initialize(db)
        from src.intelligence_watch_body import review_previews
        with transaction(db):
            stats["preview_review"]=review_previews(db)
    invalidate(db, cfg, projects)
    day = now.date().isoformat()
    for source in ("general","nikkei"):
        started = time.time()
        try:
            checkpoint = get(db, source)
            if not checkpoint:
                raise RuntimeError("Need bootstrap")
            since = (datetime.fromisoformat(checkpoint)-timedelta(minutes=5)).isoformat()
            where = {"timestamp":"last_edited_time","last_edited_time":{"on_or_after":since}}
            def docs():
                for row in reader.rows(source,where):
                    doc = article(row,source)
                    if body_limit:
                        doc.update({k:row.get(k) for k in ("Full Text Status","Text Length","BodyHash","Edition","Source")})
                        try:
                            doc["host"] = urlsplit(row.get("URL") or row.get("Url") or "").hostname
                        except ValueError:
                            doc["host"] = None
                    yield doc
            pull(db,source,docs(),started,stats)
        except Exception as error:
            failure(db, source, started, stats, error)
    for target in cfg.feeds:
        key = "rss:"+target["id"]
        started = time.time()
        try:
            hours = target["Watch Hours"]
            if not hours or hours <= 0:
                raise ValueError("Invalid feed interval")
            last = get(db,key)
            if last and started-datetime.fromisoformat(last).timestamp() < hours*3600:
                stats["sources"][key] = {"skipped":True,"last":last}
                continue
            pull(db,key,read_feed(target,owner["feeds"]),started,stats)
        except Exception as error:
            failure(db,key,started,stats,error)
    if body_limit:
        screening = None
        if owner.get("selection"):
            from src.intelligence_watch_selection import Selector
            screening=Selector(engine)
        with transaction(db):
            for uid,doc in db.execute("""SELECT a.uid,a.doc FROM archive a JOIN candidates c USING(uid)
                   LEFT JOIN body_store b USING(uid) WHERE c.state='proposal' AND a.origin IN ('general','nikkei')
                   AND (b.uid IS NULL OR b.edited IS NOT json_extract(a.doc,'$.edited') OR b.origin='prior_excerpt')"""):
                schedule(db,json.loads(doc),2)
            # New entity hits and existing-project terms precede routine page reads.
            for uid,doc in db.execute("""SELECT q.uid,a.doc FROM body_queue q JOIN archive a USING(uid)
                                         WHERE q.priority=1 ORDER BY a.received DESC LIMIT 500"""):
                doc=json.loads(doc)
                first=engine.route(doc,day)
                if first["links"] or first["notify"] or "T1" in first["paths"] or (
                        screening and screening.select(doc,day,first)["critical"]):
                    schedule(db,doc,0)
        if screening and owner.get("platform"):
            from src import intelligence_watch_platform as platform
            from src.intelligence_watch_selection import install
            install(db)
            platform.install(db)
            with transaction(db):
                platform.prepare(db,now)
            from src.intelligence_watch_allowance import capture
            stats["body"]=capture(db,reader.request,now,min(body_limit,96),"09:00")
        else:
            stats["body"] = drain(db,reader.request,min(120,body_limit))
        from src.intelligence_watch_body import refresh_boundaries
        with transaction(db):
            stats["body"]["rechecked"] = refresh_boundaries(db)
        stats["body"]["boundary_pending"] = db.execute("SELECT count(*) FROM boundary_queue").fetchone()[0]
        stats["body"]["quarantined"] = db.execute(
            "SELECT count(*) FROM body_guard WHERE reasons!='{}'").fetchone()[0]
        if stats["body"]["boundary_pending"]:
            stats["alerts"].append("boundary_queue")
        if stats["body"]["failed"] or (stats["body"]["oldest_days"]>=3 and not owner.get("platform")):
            stats["alerts"].append("body_queue")
    evaluate(db, engine, day, stats, owner["chunks"])
    stats["entities"] = list(brief(db,cfg,engine,owner["feeds"]))
    stats["feeds"] = {"rss:"+r["id"]:r["Label"] for r in cfg.feeds}
    try:
        confirmed = list(reader.rows("events", {"property":"ProcessingStatus","select":{"equals":"Committed"}}))
    except Exception as exc:
        stats["errors"].append(["events",type(exc).__name__])
        confirmed = None
    metrics(db, stats, now)
    from src.intelligence_watch_cases import assess
    if body_limit and owner.get("selection"):
        from src.intelligence_watch_selection import refresh_selection
        if owner.get("platform"):
            with transaction(db):
                platform.schedule_day(db,day,screening.version)
        stats["selection"]=refresh_selection(db,engine,day,originals=originals)
        if owner.get("platform"):
            with transaction(db):
                platform.retain(db,engine,day)
                stats["selection"]["operating_review"]=len(platform.retain_operating_risks(db))
            stats["platform"]=platform.status(db,day)
        if stats["selection"]["pending"]:
            stats["alerts"].append("selection_pending")
    if body_limit and db.execute("SELECT 1 FROM sqlite_master WHERE name='assessment'").fetchone():
        with transaction(db):
            assess(db,stats,now,originals)
    else:
        assess(db,stats,now,originals)
    if body_limit:
        from src.intelligence_watch_reading import annotate
        cards_path = root/"checked-notes.json"
        cards = {}
        if cards_path.exists() and sha256(cards_path.read_bytes()).hexdigest()==owner.get("notes_sha"):
            cards=json.loads(cards_path.read_text("utf8"))
        with transaction(db):
            annotate(db,projects,cards,"platform" in stats)
            if "selection" in stats:
                checked={}
                for uid,card in cards.items():
                    if card.get("project"):
                        continue
                    bodies={uid:card["hash"],**card.get("dependencies",{})}
                    if all(db.execute("""SELECT 1 FROM body_store b JOIN archive a USING(uid)
                        WHERE b.uid=? AND b.hash=? AND b.edited IS json_extract(a.doc,'$.edited')""",
                        (k,h)).fetchone() for k,h in bodies.items()):
                        checked[uid]=card["note"]
                stats["selection"]["notes"]=checked
        if "platform" in stats:
            from src.intelligence_watch_research import update
            update(db,reader.request,owner,now,stats,{
                "entity":{r["id"]:r for r in cfg.raw["entities"]},
                "project":{r["id"]:r for r in originals}})
            from src.intelligence_watch_reading import basic_review
            with transaction(db):
                stats["basic"]=basic_review(db,now.timestamp())
            from src.intelligence_watch_inquiry import report
            content=report(db)
            if content:
                atomic(root/"research.html",content)
        stats["body"].update(dict(db.execute("SELECT quality,count(*) FROM body_store GROUP BY quality")))
        stats["body"]["searched"] = db.execute("""SELECT count(*) FROM archive a JOIN body_store b USING(uid)
            WHERE a.dirty=0 AND b.clean<>'' AND b.edited IS json_extract(a.doc,'$.edited')""").fetchone()[0]
    stats["alerts"] = [a for a in stats["alerts"] if a not in ("review_age","backlog_growth")]
    def backlog(s):
        return sum(s.get("states",{}).get(k,0) for k in ("人間確認","企業確認待ち","処理失敗","再試行"))
    history = [json.loads(x[0]) for x in db.execute(
        "SELECT report FROM runs WHERE ok=1 AND json_extract(report,'$.day')<? ORDER BY started DESC",
        (stats["day"],))]
    daily = {}
    for day_stats in history:
        if "states" in day_stats:
            daily.setdefault(day_stats["day"],backlog(day_stats))
    if len(daily)>=2 and backlog(stats)>list(daily.values())[0]>list(daily.values())[1]:
        stats["alerts"].append("backlog_growth")
    if backlog(stats) and stats["waiting_days"]>=7:
        stats["alerts"].append("review_age")
    from src.intelligence_watch_reports import publish
    stats["reports"] = publish(root, db, stats, now, cfg, confirmed, projects)
    stats["report_time"] = datetime.now(JST).isoformat()
    save(db, "last_reports", stats["reports"])


def failure(db, key, stamp, stats, error):
    msg = type(error).__name__
    stats["errors"].append([key,msg])
    db.execute("INSERT INTO status_log VALUES(?,?,0,0,?)",(key,stamp,msg))


def metrics(db, stats, now):
    stats["queue"] = db.execute("SELECT count(*) FROM archive WHERE dirty>0").fetchone()[0]
    total,groups,oldest = db.execute("""SELECT count(*),count(DISTINCT c.digest),min(c.enter)
        FROM candidates c JOIN archive a USING(uid) WHERE c.state='proposal' AND a.dirty=0""").fetchone()
    stats.update(pending=total, duplicates=total-groups, oldest_days=int((time.time()-oldest)/86400) if oldest else 0)
    stats["followups"] = db.execute("""SELECT count(*) FROM archive a JOIN candidates c USING(uid)
        WHERE a.dirty=0 AND c.state='proposal' AND json_array_length(a.result,'$.links')>0""").fetchone()[0]
    stats["articles"] = sum(x.get("rows",0) for x in stats["sources"].values())
    stats["new_articles"] = sum(x.get("new",0) for x in stats["sources"].values())
    previous = [json.loads(r[0]) for r in db.execute("SELECT report FROM runs ORDER BY started DESC LIMIT 5")]
    alerts = stats["alerts"]
    if previous and now.timestamp()-previous[0]["started"]>36*3600:
        alerts.append("schedule_gap")
    if len(previous)>=2 and stats["pending"]>previous[0].get("pending",0)>previous[1].get("pending",0):
        alerts.append("backlog_growth")
    if stats["new_articles"] and not stats["added"] and sum(bool(r.get("added")) for r in previous)>=3:
        alerts.append("zero_candidates")
    if stats["errors"] and previous and previous[0]["errors"]==stats["errors"]:
        alerts.append("repeat_failure")
    if stats["queue"]:
        alerts.append("replay_pending")
    if stats["oldest_days"] >= 7:
        alerts.append("review_age")
    for row in stats["entities"]:
        if row["watch"]=="T1" and not row["active_queries"]:
            alerts.append("check_source:"+row["entity"])
    # A missing owner completion is distinct from a successful day with no news.
    for key,loc in stats.pop("health",{}).items():
        try:
            path = Path(os.environ["LOCALAPPDATA"])/loc["file"]
            recent = path.read_text("utf-8-sig").splitlines()[-300:]
            events = [json.loads(x) for x in recent if x]
            success = [r for r in events if r.get("job")==key and r.get("reason")=="completed"
                       and r.get("state")=="succeeded"]
            last = max(datetime.fromisoformat(z["at"].replace("Z","+00:00")) for z in success)
            stats["upstream"][key] = last.astimezone(JST).isoformat()
            if now-last>timedelta(hours=loc["hours"]):
                alerts.append("upstream_late:"+key)
        except Exception:
            alerts.append("upstream_unknown:"+key)


def main():
    root = Path(os.environ["LOCALAPPDATA"])/"CompanyIntelligence"/"watch"
    owner = json.loads((root/"watch-owner.json").read_text("utf-8-sig"))
    catalog = json.loads((root/"watch-sources.json").read_text("utf-8-sig"))
    authorize(owner,catalog["projects"]["database"],socket.gethostname())
    now = datetime.now(JST)
    if os.name != "nt" or owner.get("mode") != MODE or 4 <= now.hour < 8:
        raise RuntimeError("Not in companion window")
    started = time.time()
    client = ReadOnly(os.environ.pop("NOTION_TOKEN"))
    stats = dict(mode=MODE,started=started,day=now.date().isoformat(),errors=[],alerts=[],sources={},
                 added=0,evaluated=Counter(),openai=0,usd=0,upstream={},health=owner.get("health",{}),
                 sha=owner["sha"])
    client.release=owner["sha"]
    with exclusive(root), closing(Inbox(root/"watch.db")) as q:
        db = connect(q)
        import sys
        if sys.argv[1:]==["--backfill"]:
            from src.intelligence_watch_allowance import capture,window,summary
            if not owner.get("backfill_enabled") or not owner.get("platform") or not 12<=now.hour<20:
                raise RuntimeError("Backfill disabled or outside window")
            trial=owner["trial"]
            if now>=datetime.fromisoformat(trial["start"])+timedelta(days=7):
                atomic(root/"trial-summary.json",encode(summary(db,now,trial)))
                return 0
            result=capture(db,client,now,120,window(now,trial),trial)
            atomic(root/"trial-summary.json",encode(summary(db,now,trial)))
            atomic(root/"backfill.json",encode(result))
            return 2 if result["failed"] else 0
        try:
            seed(db,root/"articles.jsonl",owner["digest"],owner["since"])
            run(root,Reader(client,catalog),owner,db,stats,now)
            if owner.get("trial"):
                from src.intelligence_watch_allowance import summary
                try:
                    atomic(root/"trial-summary.json",encode(summary(db,now,owner["trial"])))
                except Exception:
                    stats["alerts"].append("trial_summary")
        except Exception as exc:
            stats["errors"].append(["cycle",type(exc).__name__])
        stats.pop("health",None)
        stats.update(notion=client.calls,seconds=round(time.time()-started,2),ok=not stats["errors"],
                     finished=datetime.now(JST).isoformat(),db_bytes=(root/"watch.db").stat().st_size)
        if stats["ok"]:
            save(db,"last_ok",datetime.now(JST).isoformat())
        stats["last_success"]=get(db,"last_ok")
        db.execute("INSERT INTO runs VALUES(?,?,?)",(started,stats["ok"],encode(stats)))
        atomic(root/"watch-run.json",encode(stats))
        with (root/"runs.jsonl").open("a",encoding="utf8") as f:
            public={k:v for k,v in stats.items() if k!="entities"}
            if "selection" in public:
                public["selection"]={k:v for k,v in public["selection"].items() if k!="notes"}
            if "platform" in public:
                public["platform"]={k:v for k,v in public["platform"].items() if k not in ("brief","references")}
            f.write(encode(public)+"\n")
        return 0 if stats["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
