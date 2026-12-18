"""Evidence-scoped extraction. Numbers are mentions, never a capacity ledger."""
from decimal import Decimal
from pathlib import Path
import json
import re
import unicodedata
from functools import lru_cache

from src.intelligence_watch_body import DIGEST
from src.intelligence_identity import normalize


@lru_cache(maxsize=1)
def dictionary():
    mapping = json.loads(Path(__file__).with_name("watch_terms.json").read_text("utf8"))
    return {k:re.compile("|".join((r"(?<![a-z0-9])"+re.escape(w)+r"(?![a-z0-9])"
                    if w.isascii() else re.escape(w)) for w in aliases),re.I)
            for k,aliases in mapping.items()}


def labels(s):
    s = normalize(s)
    return [k for k,r in dictionary().items() if r.search(s)]


SCALE = {"lakh":100000,"crore":10000000,"million":1000000,"billion":1000000000,
         "万":10000,"億":100000000,"百万":1000000}
NUMBER = re.compile(
    r"(?<![a-z0-9.,])(?P<money>usd|inr|eur|jpy|rs\.?|[$₹€¥])?\s*"
    r"(?:(?P<upper>\d{1,3}(?:,\d{3})+|\d+)(?P<big>億(?=[\d,]+万(?:ドル|円|トン))|万(?=\d{1,4}(?:トン|円|ドル))))?"
    r"(?P<n>\d{1,3}(?:,\d{3})+|\d+|one(?= mtpa))(?P<f>\.\d+)?"
    r"(?:\s*(?P<scale>million|billion|crore|lakh|百万|万|億))?"
    r"(?:[\s-]*(?P<unit>metric ton(?:ne)?s?|short tons?|tons?|tonnes?|mtpa|ktpa|tpa|mt|kt|t|mm|%|円|ドル|トン|年)(?![a-z]))?",re.I)
STAGES = [
    ("CANCELLED","中止|撤回|cancelled|canceled|scrapped"),("SUSPENDED","一時停止|suspended"),
    ("DELAYED","延期|postponed|delayed"),("REDUCED","規模縮小|scaled back"),
    ("DIVESTED","売却した|divested"),("OWNERSHIP_CHANGED","持分変更|stake changed"),
    ("OPERATION_STARTED","商業稼働を開始|商業生産を開始|began commercial production"),
    ("COMMISSIONED","試運転を開始|has commissioned"),("CONSTRUCTION_STARTED","着工した|開始した建設|started construction"),
    ("ORDERED","発注した|受注した|has awarded|placed an order|has contracted|won an order"),
    ("CONFIRMED","投資決定|approved the investment"),("EXPANDED","拡大した|expanded capacity"),
    ("PROGRESS","建設中|工事を進め|under construction")]


def quantities(s):
    for m in NUMBER.finditer(unicodedata.normalize("NFKC",s)):
        scale, cur, unit = ((m[k] or "").lower() for k in ("scale","money","unit"))
        if not (cur or unit or scale in ("lakh","crore")):
            continue
        num = Decimal("1" if m["n"].lower()=="one" else m["n"].replace(",","")+(m["f"] or ""))
        factor = Decimal(SCALE.get(scale,1))
        standard = cur or unit or "unspecified"
        if unit in ("t","kt","mt","mtpa","ktpa","tpa","トン","metric ton","metric tons","tonnes","tonne","metric tonne","metric tonnes","short ton","short tons"):
            if scale and unit in ("kt","mt","mtpa","ktpa"):
                continue
            factor *= Decimal("0.90718474") if unit.startswith("short") else (
                10**6 if unit.startswith("m") and not unit.startswith("metric") else 1000 if unit.startswith("k") else 1)
            standard = "t/y" if unit.endswith("pa") else "t"
        if cur and unit not in ("","円","ドル"):
            continue
        if m["upper"]:
            value=Decimal(m["upper"].replace(",",""))*SCALE[m["big"]]+num*factor
            factor="億×100000000 + 万×10000" if m["big"]=="億" else "万×10000 + 端数"
        else:
            value=num*factor
        yield dict(raw=m[0].strip(),value=str(value),unit=standard,factor=str(factor),offset=m.start())


def extract(body):
    for i,line in enumerate(body.splitlines(),1):
        tags = labels(line)
        nums = list(quantities(line))
        change = next((v for v,p in STAGES if re.search(p,line,re.I)),"UNKNOWN")
        if change!="UNKNOWN" and re.search(r"\b(?:not|never|denies|denied|avoided|averted|no plans?)\b.{0,40}(?:cancel|delay|postpon|suspend|order|commission)|(?:中止|撤回|延期|停止|発注)(?:は|を)?(?:せず|しない|していない|回避|否定)",line,re.I):
            change="UNKNOWN"
        if tags or nums or change!="UNKNOWN":
            yield dict(paragraph=i,hash=DIGEST(line),terms=tags,values=nums,stage=change)


def compare_numbers(previous,current):
    """Do not derive a net increase across assets, currencies or dates."""
    def scoped(s):
        result={}
        for row in extract(s):
            if len(row["terms"])!=1:
                continue
            for x in row["values"]:
                if x["unit"] not in ("t/y","mm","円","ドル","$","₹","%","usd","inr","eur","年"):
                    continue
                key=row["terms"][0],x["unit"]
                result.setdefault(key,{})[Decimal(x["value"])]=x["raw"]
        return result
    old,new=scoped(previous),scoped(current)
    for k in sorted(old.keys() & new.keys()):
        if len(old[k])==len(new[k])==1:
            prior,latest=next(iter(old[k])),next(iter(new[k]))
            yield dict(item=k[0],before=old[k][prior],after=new[k][latest],
                       check="同値" if prior==latest else "差異・対象範囲要照合")


def explain(a,r,projects,prior):
    """Only compare dated, scoped, non-conflicting candidates; no state mutation."""
    quality = a["coverage"]
    body = a["text"]
    raw = list(extract(body)) if quality.startswith(("FULL_","PARTIAL","PAYWALL")) else []
    terms = list(dict.fromkeys(t for x in raw for t in x["terms"]))
    events = sorted({x["stage"] for x in raw if x["stage"]!="UNKNOWN"})
    pid = r["links"][0] if len(r["links"])==1 and r["decision"]!="check_identity" else None
    prev = projects.get(pid,{})
    past = (prev.get("facts") or "") if (prev.get("updated") or "")[:10] < (a["published"] or "") and prev.get("updated") else ""
    if prior:
        past = prior["text"]
    compared = bool(body and past and raw)
    shared = [t for t in terms if t in labels(past)] if compared else []
    stage = events[0] if len(events)==1 else "UNKNOWN"
    if len(events)>1:
        stage = "CONTRADICTION" if "CANCELLED" in events else "UNKNOWN"
    diffs=list(compare_numbers(past,body)) if compared else []
    if compared and normalize(past)==normalize(body):
        stage = "UNCHANGED"
    elif compared and any(v["check"]!="同値" for v in diffs):
        stage = "CONTRADICTION"
    state = {"PARTIAL_TEXT":"一部","PAYWALL":"購読制限","FULL_TEXT_VERIFIED":"保存本文照合済",
             "FULL_TEXT_UNVERIFIED":"完全性未確認","BOILERPLATE":"案内文のみ","EMPTY":"本文なし",
             "title":"見出しのみ","preview":"抜粋","UNKNOWN":"未判定"}.get(quality,"本文未検査")
    if not raw:
        return dict(level=1,coverage=state,stage="UNKNOWN",note=state+"。記事本文から設備・数量を裏付けられず。")
    basis = "・".join(terms[:4])
    prefix = state + ("　本文の語句　"+basis if basis else "")
    task = ("前回と共通　"+"・".join(shared[:4])+"。契約条件の変更は未立証。" if shared else
            "対象設備が同一か未確認。" if compared else "比較できる先行本文なし。")
    if diffs:
        task=" / ".join(f"{v['item']} {v['before']} → {v['after']}（{v['check']}）" for v in diffs[:2])
    if r["early"]:
        task+="決定前。契約・供給量には算入しない。"
    elif stage=="ORDERED" and basis:
        task+="発注の記述あり。設備供給者に"+terms[0]+"の付帯品が発注範囲に含まれるか照会。"
    elif stage in ("CANCELLED","DELAYED","SUSPENDED") and basis:
        task+="工程変更の記述あり。"+terms[0]+"の引取期限と発注残が対象か照合。"
    return dict(level=4 if compared else 2,coverage=state,stage=stage,note=prefix+"。"+task,
                terms=terms,previous=prior.get("id") if prior else None,compared=compared,differences=diffs)


def annotate(db,projects,cards,platform=False):
    from src.intelligence_watch_body import enriched
    db.execute("""CREATE TABLE IF NOT EXISTS reading(uid TEXT PRIMARY KEY,hash TEXT,detail TEXT)""")
    db.execute("""CREATE TABLE IF NOT EXISTS reading_cache(uid TEXT PRIMARY KEY,signature TEXT)""")
    version=DIGEST(Path(__file__).read_text("utf8")+Path(__file__).with_name("watch_terms.json").read_text("utf8"))
    last = {}
    if platform:
        from src.intelligence_watch_platform import decision
        rows=db.execute("""SELECT i.uid,i.doc,i.result,b.hash FROM platform_intake i
             LEFT JOIN body_store b USING(uid) ORDER BY i.day,i.uid""")
    else:
        rows = db.execute("""SELECT a.uid,a.doc,a.result,b.hash FROM archive a JOIN candidates USING(uid)
             LEFT JOIN body_store b USING(uid) WHERE dirty=0 ORDER BY json_extract(doc,'$.published'),a.uid""").fetchall()
    if platform:
        from itertools import chain
        extra=db.execute("""SELECT a.uid,a.doc,NULL,b.hash FROM archive a JOIN body_store b USING(uid)
             LEFT JOIN platform_intake i USING(uid) WHERE i.uid IS NULL AND a.dirty=0
             AND b.quality='FULL_TEXT_VERIFIED' AND b.clean<>'' AND b.edited IS json_extract(a.doc,'$.edited')""")
        rows=chain(rows,extra)
    for uid,doc,v,h in rows:
        independent=platform and v is None
        if independent:
            v=json.dumps({"links":[],"early":False,"decision":"observe"})
        if platform and not independent:
            v=decision(v)
        a,r = enriched(db,json.loads(doc)),json.loads(v)
        provisional=not r["links"] and bool(r.get("comparison"))
        if provisional:
            r=dict(r,links=r["comparison"])
        pid = r["links"][0] if len(r["links"])==1 and r["decision"]!="check_identity" else None
        date = a["published"] or ""
        prior = last.get(pid)
        if prior and prior["published"]>=date:
            prior = None
        signature=DIGEST(json.dumps([version,h if a['coverage'].startswith('FULL_') else DIGEST(a['text']),a["coverage"],date,v,projects.get(pid,{}).get("facts"),
                                     projects.get(pid,{}).get("updated"),cards.get(uid),
                                     (prior["id"],DIGEST(prior["text"])) if prior else None],sort_keys=True))
        hit=db.execute("SELECT 1 FROM reading_cache JOIN reading USING(uid) WHERE uid=? AND signature=?",
                       (uid,signature)).fetchone()
        if pid and date and a["coverage"]=="FULL_TEXT_VERIFIED" and not provisional:
            last[pid]=a
        if hit:
            continue
        info = explain(a,r,projects,prior)
        if provisional and info.get("compared"):
            info.update(tentative=True,note="案件同一性未確認の仮比較。"+info["note"])
        # Human-reviewed summaries expire on body or project change.
        card = cards.get(uid)
        if card and a["text"].strip() and h and DIGEST(a["text"])==h and card["hash"]==h and card["project"]==pid and card["date"]==date and (
                not pid or card.get("asof")==projects[pid]["updated"]):
            info.update(note=card["note"],level=card["level"],checked=True)
        db.execute("INSERT OR REPLACE INTO reading VALUES(?,?,?)",
                   (uid,h,json.dumps(info,ensure_ascii=False)))
        db.execute("INSERT OR REPLACE INTO reading_cache VALUES(?,?)",(uid,signature))


# Basic observations are not adjudicated claims. Keep revisions for audit.
BASIC = {
    "organization": r"\b[A-Z][\w&.-]+(?: [A-Z][\w&.-]+){0,4} (?:Corp\.?|Corporation|Co\.|Ltd\.?|Group|Inc\.)|[一-龥ァ-ヴー]{2,18}株式会社",
    "site": r"(?<!\w)[\w.-]{2,18}(?:工場|製鉄所|事業所|県|州)|\b[A-Z][\w.-]+ (?:Works|Plant|Mill|Township)\b",
    "period": r"20\d\d年(?:\d{1,2}月)?|(?:Q[1-4] )?FY ?\d{2,4}\b|\b20\d\d[-/]\d{1,2}\b",
    "commercial": r"\b(?:signed|approved|withdrew|withdrawn|postponed|cancelled|shutdown|acquisition|contract|agreement|partnership|expansion|joint venture|orders?|sales|prices?|shipments?)\b|提携|協業|撤回|契約|停止|延期|中止|再開|値上げ|価格|事業売却|変更|増設|着工|稼働",
    "quantified": r"(?:\d[\d,.]*\s*(?:(?:trillion|billion|million)\s+(?:won|yen|euros?|dollars?)|(?:MWh|GWh|MW|GW)(?![a-z])|台|棟|基|平方メートル|トン|万円|万ドル))",
    "caveat": r"撤回|否定|中止せず|見送り|回避|\b(?:denied|denies|avoid\w*|avert\w*|not|rumou?r|unconfirmed|no plans)\b",
}
PATTERNS = {k:re.compile(v,0 if k in ("site","organization") else re.I) for k,v in BASIC.items()}


def mentions(body,concepts):
    hits={}
    for i,line in enumerate(body.splitlines(),1):
        for name,pattern in PATTERNS.items():
            for m in pattern.finditer(line):
                hits.setdefault(name,{}).setdefault(m[0],i)
        for label,pattern in concepts:
            if pattern.search(line):
                hits.setdefault("concept",{}).setdefault(label,i)
    return hits


def basic_review(db,stamp):
    """Run after matching. Never require a watch flag or a selection score."""
    db.execute("""CREATE TABLE IF NOT EXISTS body_review(
        uid TEXT, signature TEXT, body_hash TEXT, at REAL, result TEXT,
        PRIMARY KEY(uid,signature))""")
    db.execute("CREATE TABLE IF NOT EXISTS current_body_review(uid TEXT PRIMARY KEY,signature TEXT)")
    root=Path(__file__).parent
    data=(root/"watch_concepts.json").read_text("utf8")
    policy=DIGEST(data+Path(__file__).read_text("utf8")+(root/"watch_terms.json").read_text("utf8"))
    def term(v):
        return (r"(?<![a-z0-9])"+re.escape(v)+r"(?![a-z0-9])") if v.isascii() else re.escape(v)
    concepts=[(v["terms"][0],re.compile("|".join(term(w) for w in v["terms"] if w),re.I))
              for v in json.loads(data).values() if v.get("terms")]
    topics={}
    ready=db.execute("SELECT 1 FROM sqlite_master WHERE name='rq_hit'").fetchone() is not None
    if ready:
        for uid,topic in db.execute("SELECT uid,topic FROM rq_hit ORDER BY topic"):
            topics.setdefault(uid,[]).append(topic)
    counts={"processed":0,"current":0,"detailed":0,"empty":0}
    sql="""SELECT b.uid,b.hash,b.clean,b.quality,s.info,s.revision,r.hash,r.detail
        FROM body_store b JOIN archive a USING(uid)
        LEFT JOIN selection s USING(uid) LEFT JOIN reading r USING(uid)
        WHERE b.clean<>'' AND b.edited IS json_extract(a.doc,'$.edited') AND a.dirty=0"""
    for uid,h,body,quality,raw,rev,rh,detail in db.execute(sql):
        if DIGEST(body)!=h:
            # Retain earlier observations, but never point at an invalid revision.
            db.execute("DELETE FROM current_body_review WHERE uid=?", (uid,))
            counts["hash_mismatch"]=counts.get("hash_mismatch",0)+1
            continue
        links=topics.get(uid,[])
        key=DIGEST(json.dumps([policy,h,quality,raw,rev,rh,detail,links,ready]))
        old=db.execute("SELECT result FROM body_review WHERE uid=? AND signature=?",(uid,key)).fetchone()
        if old:
            result=json.loads(old[0])
        else:
            info=json.loads(raw or "{}")
            fragments=list(extract(body))
            hits=mentions(body,concepts)
            substantive=any(f["terms"] or f["stage"]!="UNKNOWN" or any(n["unit"]!="年" for n in f["values"]) for f in fragments)
            found=bool(fragments or hits)
            result=dict(policy=policy,revision=rev,quality=quality,entities=info.get("entities",[]),
                        projects=info.get("projects",[]),topics=links,topics_available=ready,paths=info.get("paths",[]),
                        observations=fragments,mentions=hits,discovery=bool(hits.get("commercial") or hits.get("quantified")),
                        substantive=substantive,extracted=found,formal=False)
            db.execute("INSERT INTO body_review VALUES(?,?,?,?,?)",
                       (uid,key,h,stamp,json.dumps(result,ensure_ascii=False)))
            counts["processed"]+=1
        db.execute("INSERT OR REPLACE INTO current_body_review VALUES(?,?)",(uid,key))
        counts["current"]+=1
        counts["empty"]+=int(not result["extracted"])
        counts["detailed"]+=int(bool(rh==h and detail and json.loads(detail)["level"]>=2))
    return counts
