"""Local candidate union. The strict monitor stays available for comparison.
No result from this module is a write instruction or an AI entitlement.
"""
from collections import defaultdict
from pathlib import Path
import json
import re
import time
from urllib.parse import urlsplit

from src.intelligence_identity import normalize
from src.intelligence_watch import Lexicon
from src.intelligence_watch_body import DIGEST, enriched, schedule
from src.intelligence_watch_reading import quantities
from src.intelligence_watch_settings import encode, key_for
from src.intelligence_watch_store import transaction

ACTIVE = frozenset(("analyze","signal","check_identity","explore","discovery"))
DASH = re.compile(r"[-‐‑‒–—−/]+")
PLACE = re.compile(r"\b(?:at|near|in|for)\s+([A-Z][\w&.-]*(?:\s+[A-Z][\w&.-]*){0,4})")
MULTI = re.compile(r"\b(?:plants|mills|sites|facilities)\s+(?:in|at)\s+([A-Z][\w-]+)\s+and\s+([A-Z][\w-]+)")
AMOUNT = re.compile(r"(?:[$₹€¥]\s*[\d.,]+|\d[\d.,]*\s*(?:%|億|万|円|トン|mtpa|tpa|ktpa|million|billion|crore|lakh|tonnes?|tons?|t/y))")
CJK = re.compile(r"[一-鿿ぁ-ヿ]")
BLOCK = re.compile(r"[\r\n]+")
ROLE = re.compile(r"\b(?:supplier|equipment maker|contractor|supplied by|awarded to)\b|設備供給者|受注者",re.I)


def canon(value):
    return " ".join(DASH.sub(" ",normalize(value)).split())


def groups(words):
    # Inflections apply only to complete ASCII tokens, never inside another word.
    for word in words:
        word = canon(word)
        yield word
        if word.isascii() and len(word)>2 and word[-1:].isalpha():
            yield word+"s"
            if word.endswith("y"):
                yield word[:-1]+"ies"


def input_key(a):
    # Punctuation, signs, currency and paragraph order matter.
    content = a.get("text") or ""
    if content and a["coverage"]=="FULL_TEXT_VERIFIED":
        return key_for(["body",content])
    return key_for(["article",a["id"],a["title"],content,a.get("edited")])


def origin_hash(value):
    try:
        u=urlsplit(value or "")
        if u.scheme not in ("https","http") or not u.hostname:
            return ""
        args=sorted(k for k in u.query.split("&") if k and not k.lower().startswith(("utm_","fbclid=","gclid=")))
        return key_for([u.hostname,u.path,args])
    except ValueError:
        return ""


class Selector:
    def __init__(self, engine, policy=None, references=None):
        self.base = engine
        self.cfg = engine.cfg
        self.projects = engine.projects
        self.references=references or {}
        self.policy = policy or json.loads(Path(__file__).with_name("watch_selection.json").read_text("utf8"))
        self.policy = dict(self.policy)
        override=self.cfg.values.get("recall",{})
        if set(override)-{"weights","bands","extra"}:
            raise ValueError("Unknown selection override")
        self.policy.update({k:v for k,v in override.items() if k!="extra"})
        self.weights = self.policy["weights"]
        if (set(self.weights)!={"fit","strategy","market","change","opportunity","specificity"}
                or sum(self.weights.values())!=100 or any(type(x)!=int or x<0 for x in self.weights.values())
                or self.policy["bands"]!=sorted(set(self.policy["bands"]),reverse=True)
                or len(self.policy["bands"])!=4 or any(type(x)!=int or not 0<=x<=100 for x in self.policy["bands"])):
            raise ValueError("invalid ranking policy")
        extra=override.get("extra",{})
        if set(extra)-self.policy["terms"].keys() or any(not isinstance(xs,list)
                or any(not isinstance(x,str) or not x.strip() for x in xs) for xs in extra.values()):
            raise ValueError("Unknown theme or empty term")
        self.lex = Lexicon({k:list(groups(v+extra.get(k,[]))) for k,v in self.policy["terms"].items()})
        self.version = key_for([self.policy,extra,DIGEST(Path(__file__).read_text("utf8"))])
        self.region = set(self.policy["routes"]["region"])
        self.sector = set(self.policy["routes"]["sector"])
        self.change = set(self.policy["routes"]["change"])

    def passages(self,a,as_of):
        """Return evidence units. Never join an issuer at the top to a site at the bottom."""
        rows = [a["title"],*BLOCK.split(a["text"])]
        head = self.base.headline.find(normalize(rows[0]))
        events, matches, seen = [], {}, set()
        caption = None
        for num,raw in enumerate(rows):
            if not raw.strip():
                continue
            line=normalize(raw)
            names = self.base.names.entities(line)-self.cfg.paused
            tags=self.lex.find(canon(line))
            places=PLACE.findall(raw)
            label = (0<num<len(rows)-1 and len(raw)<100 and not re.search(r"[。！？!?]$",raw)
                     and places and not AMOUNT.search(line)
                     and tags.intersection({"capital","focus","plant","contract","strategy"}))
            if label:
                caption=(num,raw,places[-1].rstrip("."))
            background="background" in tags
            ids=[]
            nearby = caption and 0<num-caption[0]<=1 and not background
            scope=normalize(caption[1]+" "+raw) if nearby else line
            owners=self.base.names.entities(scope)-self.cfg.paused
            anchors=self.base.asset.find(scope)
            projects={k for k,_ in anchors} | self.base.headline.find(scope)
            for k in sorted(projects):
                p=self.projects[k]
                if p["since"]>as_of or p["status"]!=self.base.c["tracking"] or not p["entities"]:
                    continue
                actor=p["entities"] & owners
                if not actor:
                    continue
                n=sum((k,i) in anchors for i in range(len(p["anchors"])))
                local_head=k in self.base.headline.find(scope)
                if not n and not local_head:
                    continue
                # A shared secondary word is a reason to retain the article,
                # not a reason to name every site owned by the same company.
                if (k,0) not in anchors and not local_head:
                    continue
                # A generic asset alone is weak. An issuer plus a specific site is useful
                # even if the headline was silent. Never authorize a project update here.
                all_groups=bool(n and n==len(p["anchors"]))
                exact=(all_groups and (not p["headline"] or k in head) and not background
                       and not ROLE.search(scope) and len(owners)==1 and n>=2
                       and sum((pid,0) in anchors for pid in projects)==1
                       and (num==0 or a["coverage"]=="FULL_TEXT_VERIFIED"))
                state=("EXACT_MATCH" if exact else "LIKELY_MATCH" if all_groups or local_head and n
                       else "POSSIBLE_MATCH")
                if background or ROLE.search(scope):
                    state="POSSIBLE_MATCH"
                score=(not background,local_head,n,k in head,-num)
                if k not in matches or score>matches[k][0]:
                    matches[k]=(score,dict(project=k,status=state,paragraph=num,groups=n,
                        headline=k in head,role="background" if background else "subject"))
                ids.append(k)
            multiple=MULTI.search(raw)
            sites=list(multiple.groups()) if multiple else ([caption[2]] if nearby else [])
            if label and not ids:
                continue
            if not sites and not ids and not tags.intersection({"risk","contract","deal","trade","price","supply","capital","early"}):
                continue
            if not sites and len(places)==1 and tags.intersection({"plant","contract","capital"}) and (
                    not any(places[0].casefold() in self.cfg.people[k]["Name"].casefold() for k in owners)):
                sites=[places[-1].rstrip(".")]
            values=[x["raw"] for x in quantities(raw)]
            for site in sites or [""]:
                role=("background" if background else "subject" if num<=1 or nearby or multiple else "additional")
                identity=key_for([a["id"],normalize(raw),site])
                if identity in seen:
                    continue
                seen.add(identity)
                local_ids=ids
                if multiple:
                    local_ids=[k for k in ids if any(normalize(site)==normalize(word)
                               for group in self.projects[k]["anchors"] for word in group)]
                events.append(dict(event=identity,paragraph=num,heading=caption[0] if nearby else None,
                     site=site,role=role,mentions=sorted(names),projects=sorted(local_ids),
                     terms=sorted(tags),values=values,shared=bool(multiple or len(places)>1)))
        ordered=[v[1] for k,v in sorted(matches.items(),key=lambda x:x[1][0],reverse=True)]
        return ordered, events

    def select(self,a,as_of,baseline=None,preview=None):
        r=baseline if baseline is not None else self.base.route(a,as_of)
        c=self.base.c
        old=r["decision"] in ACTIVE
        tags=set(r["tags"])
        paths=set()
        direct=set(r["entities"])-self.cfg.paused
        related=set(r["related"])-self.cfg.paused
        t1=any(self.cfg.people[k].get("Watch")=="T1" for k in direct|related)
        if t1: paths.add("R01")
        if direct or related: paths.add("R02")
        hits=set()
        tokens=set()
        has_amount=False
        stopped=False
        context=False
        local=set()
        headline=set()
        for pos,raw in enumerate([a["title"],*BLOCK.split(a.get("text",""))]):
            if not raw:
                continue
            line=canon(raw)
            words=list(self.lex.hits(line))
            bits=set().union(*(self.lex.lookup[w] for w in words))
            if self.cfg.paused:
                actors=self.base.names.entities(normalize(raw))
                if actors and actors<=self.cfg.paused:
                    stopped=True
                    if not ("focus" in bits and bits & {"price","supply","trade"}):
                        continue
            hits.update(bits)
            if not pos:
                headline.update(bits)
            tokens.update(words)
            amount=bool(AMOUNT.search(line))
            has_amount |= amount
            metal=bool(bits & {"industry","focus","raw"})
            specific=metal or bool(direct or related) or bool({"capital","plant"}<=bits)
            context |= metal
            if "focus" in bits or ("weak" in bits and metal):paths.add("R03")
            if bits & {"capital","contract","plant","risk"} and (specific or
                    "capital" in bits and amount and bits & {"plant","demand","contract"}):
                paths.add("R05")
            if bits & {"price","supply","strategy"} and (specific or "raw" in bits):
                paths.add("R06")
            if "deal" in bits and (specific or amount or "plant" in bits or "industry" in hits):paths.add("R07")
            if "early" in bits and (specific or "plant" in bits):paths.add("R09")
            if bits & {"raw","trade"} and (specific or amount or "trade" in bits):paths.add("R11")
            if "demand" in bits and (bits & {"capital","deal","risk","contract"} or amount):paths.add("R12")
            if amount and bits & {"capital","deal","price","supply","trade","risk","contract"}:
                local.add("change")
            if "price" in bits and "direction" in bits:local.add("change")
        active=bool(direct or related)
        only_stop=stopped and not active
        evidence=bool(tags.intersection(c["evidence"]))
        material=bool(tags.intersection(c["material"]))
        if only_stop:
            paths.intersection_update({"R03","R06","R11"})
        else:
            if tags & self.region and (context or active or material and evidence):paths.add("R04")
            if tags & self.sector and tags & self.change:paths.add("R05")
            if r["early"] and (context or active or evidence):paths.add("R09")
            if material and evidence or "sample" in r["reasons"]:paths.add("R10")
            if has_amount and hits & {"capital","deal"}:paths.add("R10")
        candidates,events=[],[]
        if (active or paths or old) and (active or hits & {"capital","risk","contract","supply","price","deal","trade","early"}):
            candidates,events=self.passages(a,as_of)
        if candidates:paths.add("R08")
        if active and any(
                direct & self.projects[k]["entities"] and self.projects[k]["status"]==c["tracking"]
                and self.projects[k]["since"]<=as_of
                for k,_ in self.base.asset.find(normalize(a["title"]+" "+a["text"]))):
            paths.add("R08")
        if old:paths.add("LEGACY")
        # A failed or incomplete retrieval must not erase a prior lead. Never
        # copy participants, numbers or project matches from a preview into evidence.
        if not only_stop and preview and not old and a["text"]!=preview.get("text"):
            if self.base.route(preview,as_of)["decision"] in ACTIVE:
                paths.add("PREVIEW")
        sources=self.references.get(a["id"],[])
        if sources and not only_stop:
            paths.add("SOURCE")
        strong=(paths-{"R01","R02","R04","R10","LEGACY"})
        selected=bool(old or strong or t1 or "R10" in paths or active and ("R04" in paths or material or hits & {"weak","industry"}))
        if only_stop and not strong and not old:
            selected=False
        caution=bool(tags & (set(c["exclude"])|set(c.get("quiet",[]))))
        investment=bool(("capital" in headline and (not headline & {"supply","price"} or "plant" in headline)
                         or "contract" in hits or "capital" in hits and "plant" in hits
                         and not headline & {"supply","price"}) and "R05" in paths)
        strategy=bool(investment or paths & {"R07","R08","R09","R11"} or "risk" in hits)
        change=bool(local or hits & {"direction","risk","contract"} or tags & self.change)
        factors=dict(fit=1 if "R03" in paths or t1 or candidates else .75 if context or active else .4 if strong else 0,
                     strategy=1 if candidates or investment and "contract" in hits else .75 if strategy else .5 if t1 or "R06" in paths else 0,
                     market=1 if local and hits & {"focus","risk","trade"} else .65 if local or context else .25 if strong else 0,
                     change=1 if change and headline & {"risk","contract","direction"} else .65 if change else .25 if strategy else 0,
                     opportunity=1 if "contract" in hits else .6 if strategy else .3 if strong else 0,
                     specificity=1 if has_amount else .5 if candidates or active or "plant" in hits else 0)
        parts={k:round(self.weights[k]*v) for k,v in factors.items()}
        score=sum(parts.values())
        critical=bool(selected and (candidates or hits & {"contract","risk"} or
                          "R06" in paths and change or strategy and has_amount))
        match=("MULTIPLE_MATCH" if len(candidates)>1 else candidates[0]["status"] if candidates else
               "NEW_PROJECT" if investment or "R07" in paths else
               "INSUFFICIENT_EVIDENCE" if paths else "UNRELATED")
        review=bool(r["decision"]=="check_identity" or len(candidates)>1)
        band=sum(score>=n for n in self.policy["bands"])
        reason=("KEEP" if old else "RESCUE" if selected else "STOP" if only_stop else
                "WEAK" if paths or hits else "NO_SIGNAL")
        return dict(selected=selected,old=old,legacy=r["decision"],reason=reason,paths=sorted(paths),
                    tags=sorted(tags),entities=sorted(direct),related=sorted(related),terms=sorted(hits),
                    words=sorted(tokens),score=score,parts=parts,band=band,critical=critical,
                    caution=caution,review=review,match=match,projects=candidates,events=events,
                    coverage=a["coverage"],primary=r.get("primary"),early=r["early"],version=self.version,
                    headline=sorted(headline),investment=investment,
                    config=self.cfg.version,provisional=a["coverage"]!="FULL_TEXT_VERIFIED",
                    prior=sorted(r["links"]),sources=sources,group=input_key(a),url=origin_hash(a.get("url")))


def install(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS selection(
      uid TEXT PRIMARY KEY,revision TEXT,day TEXT,source TEXT,language TEXT,
      selected INTEGER,score INTEGER,urgent INTEGER,legacy INTEGER,grouping TEXT,
      directive TEXT,info TEXT,updated REAL);
    CREATE INDEX IF NOT EXISTS by_score ON selection(day,selected,score);
    CREATE TABLE IF NOT EXISTS selection_log(
      uid TEXT,revision TEXT,stamp REAL,selected INTEGER,reason TEXT,score INTEGER);
    CREATE TABLE IF NOT EXISTS selection_queue(uid TEXT PRIMARY KEY,entered REAL,reason TEXT);
    CREATE TABLE IF NOT EXISTS selection_version(id INTEGER PRIMARY KEY,version TEXT);
    CREATE TABLE IF NOT EXISTS selection_sources(uid TEXT PRIMARY KEY,source TEXT);
    CREATE TABLE IF NOT EXISTS selection_refs(uid TEXT PRIMARY KEY,projects TEXT);
    CREATE TABLE IF NOT EXISTS selection_sample(day TEXT,kind TEXT,uid TEXT,segment TEXT,
      population INTEGER,draws INTEGER,weight REAL,before TEXT,after TEXT,PRIMARY KEY(day,kind,uid));
    CREATE TRIGGER IF NOT EXISTS selection_dirty AFTER UPDATE OF doc,result,dirty ON archive
      WHEN NEW.doc IS NOT OLD.doc OR NEW.result IS NOT OLD.result OR NEW.dirty>0 BEGIN
       INSERT OR IGNORE INTO selection_queue VALUES(NEW.uid,strftime('%s','now'),'change');
      END;
    CREATE TRIGGER IF NOT EXISTS selection_new AFTER INSERT ON archive BEGIN
       INSERT OR IGNORE INTO selection_queue VALUES(NEW.uid,strftime('%s','now'),'new');
      END;
    CREATE TRIGGER IF NOT EXISTS selection_text AFTER UPDATE OF hash,quality ON body_store
      WHEN NEW.hash<>OLD.hash OR NEW.quality<>OLD.quality BEGIN
       INSERT OR IGNORE INTO selection_queue VALUES(NEW.uid,strftime('%s','now'),'text');
      END;
    """)


def put(db,selector,doc,today,strict=None,force=False):
    a=enriched(db,doc)
    uid=a["id"]
    revision=key_for([selector.version,selector.cfg.version,doc["title"],a["text"],a["coverage"],
                      doc.get("edited"),doc.get("published"),doc.get("source"),selector.references.get(uid),doc.get("text")])
    prev=db.execute("SELECT revision FROM selection WHERE uid=?",(uid,)).fetchone()
    if prev and prev[0]==revision and not force:
        db.execute("DELETE FROM selection_queue WHERE uid=?",(uid,))
        return
    x=selector.select(a,today,strict,doc)
    # Exact copies may share a display group. All source rows and local histories survive.
    lang="ja" if CJK.search(a["title"]) else "other"
    origin=db.execute("SELECT source FROM selection_sources WHERE uid=?",(uid,)).fetchone()
    source=a.get("host") or a.get("Source") or (origin[0] if origin else a["source"])
    day=(a.get("published") or "")[:10]
    directive=("review" if x["review"] else "priority" if x["critical"] else
               "candidate" if x["selected"] else "retain")
    stamp=time.time()
    db.execute("INSERT OR REPLACE INTO selection VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (uid,revision,day,source,lang,x["selected"],x["score"],x["critical"],x["old"],
         x["group"],directive,encode(x),stamp))
    db.execute("INSERT INTO selection_log VALUES(?,?,?,?,?,?)",
               (uid,revision,stamp,x["selected"],x["reason"],x["score"]))
    db.execute("DELETE FROM selection_queue WHERE uid=?",(uid,))
    return x


def audit(db,day):
    """Date-seeded stratified sample of the non-selected population, no paid calls."""
    existing=db.execute("SELECT 1 FROM selection_sample WHERE day=?",(day,)).fetchone()
    if existing:
        return
    strata=defaultdict(list)
    frequent={row[0] for row in db.execute("SELECT source FROM selection GROUP BY source HAVING count(*)>=200")}
    high=[]
    for u,source,lang,d,score,js in db.execute("""SELECT uid,source,language,day,score,info
        FROM selection WHERE selected=0 AND day<=?""",(day,)):
        r=json.loads(js)
        if r["reason"]=="STOP":
            continue
        strata[encode([source if source in frequent else "other",lang,d[:7]])].append(u)
        if r["paths"] or score>=35 or r["caution"] and r["terms"]:
            high.append((-score,key_for([day,u]),u))
    def add(kind,segment,ids,limit):
        for u in ids[:limit]:
            db.execute("""INSERT OR IGNORE INTO selection_sample
                SELECT ?,?,uid,?,?,?,?,json_extract(info,'$.legacy'),NULL FROM selection WHERE uid=?""",
                (day,kind,segment,len(ids),min(limit,len(ids)),min(1,limit/len(ids)),u))
    for key,ids in strata.items():
        add("random",key,sorted(ids,key=lambda u:key_for([day,"sample",u])),1)
    add("risk","priority",[u for _,_,u in sorted(high)],30)


def references(rows):
    refs=defaultdict(set)
    for row in rows:
        for field in ("General Sources","Nikkei Sources"):
            for uid in row.get(field) or []:
                refs[uid].add(row["id"])
    return {u:sorted(ids) for u,ids in refs.items()}


def refresh_selection(db,engine,today,limit=1500,originals=()):
    refs=references(originals)
    selector=Selector(engine,references=refs)
    install(db)
    stamp=time.time()
    with transaction(db):
        prior_refs={u:json.loads(p) for u,p in db.execute("SELECT uid,projects FROM selection_refs")}
        for uid in prior_refs.keys()|refs.keys():
            if prior_refs.get(uid)!=refs.get(uid):
                db.execute("INSERT OR IGNORE INTO selection_queue SELECT uid,?,'change' FROM archive WHERE uid=?",(stamp,uid))
                if uid in refs:
                    db.execute("INSERT OR REPLACE INTO selection_refs VALUES(?,?)",(uid,encode(refs[uid])))
                else:
                    db.execute("DELETE FROM selection_refs WHERE uid=?",(uid,))
        old=db.execute("SELECT version FROM selection_version WHERE id=1").fetchone()
        if not old or old[0]!=selector.version:
            db.execute("INSERT OR IGNORE INTO selection_queue SELECT uid,?,'rules' FROM archive",(stamp,))
            db.execute("INSERT OR REPLACE INTO selection_version VALUES(1,?)",(selector.version,))
        # A bounded batch lets old items make progress without starving today's intake.
        todo=db.execute("""SELECT doc,q.reason FROM selection_queue q JOIN archive a USING(uid)
            WHERE dirty=0 ORDER BY CASE WHEN q.reason='new' THEN 0 WHEN q.entered<? THEN 1 ELSE 2 END,
            q.entered,received DESC LIMIT ?""",(stamp-86400,limit)).fetchall()
        for doc,reason in todo:
            put(db,selector,json.loads(doc),today,force=reason in ("rules","change","evidence"))
        if not db.execute("SELECT 1 FROM selection_queue LIMIT 1").fetchone():
            audit(db,today)
    with transaction(db):
        for uid,prior in db.execute("""SELECT DISTINCT t.uid,s.revision FROM selection_sample t JOIN selection s USING(uid)
            WHERE t.day=? AND t.after IS NULL ORDER BY t.kind DESC""",(today,)).fetchall():
            a=json.loads(db.execute("SELECT doc FROM archive WHERE uid=?",(uid,)).fetchone()[0])
            current=enriched(db,a)
            # A second pass isolates paragraph signals that were diluted across the article.
            found=False
            if current.get("text"):
                for line in current["text"].splitlines():
                    if line and selector.select(dict(current,title="",text=line),today)["critical"]:
                        found=True
                        break
            db.execute("UPDATE selection_sample SET after=? WHERE day=? AND uid=?",
                       ("evidence" if found else "retained",today,uid))
            if found and not selector.base.names.entities(normalize(a["title"]+" "+current["text"])) & selector.cfg.paused:
                x=put(db,selector,a,today,force=True)
                x.update(selected=True,reason="PARAGRAPH",paths=sorted(set(x["paths"])|{"R10"}))
                db.execute("UPDATE selection SET selected=1,directive='candidate',info=? WHERE uid=?",(encode(x),uid))
                db.execute("INSERT INTO selection_log VALUES(?,?,?,?,?,?)",(uid,prior,time.time(),1,x["reason"],x["score"]))
                if a["source"] in ("nikkei","general") and current["coverage"] in ("title","preview","summary"):
                    schedule(db,a,2)
    return dict(version=selector.version,processed=len(todo),
        pending=db.execute("SELECT count(*) FROM selection_queue").fetchone()[0],
        samples=db.execute("SELECT count(distinct uid) FROM selection_sample WHERE day=?",(today,)).fetchone()[0],
        seconds=round(time.time()-stamp,3))
