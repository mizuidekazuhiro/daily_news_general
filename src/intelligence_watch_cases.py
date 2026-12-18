"""Local-only case work. Analysis completion never means event confirmation."""
from collections import Counter
from contextlib import nullcontext
from datetime import datetime
import json

from src.intelligence_watch_settings import key_for, encode
from src.intelligence_watch_store import transaction


def decide(a, r, projects, duplicate):
    links = r["links"]
    if duplicate:
        return "重複", "同一の検算済み本文。別媒体の出典も保持", None
    if len(links)>1 or r["decision"]=="check_identity":
        return ("人間確認" if links else "企業確認待ち"), "候補競合・同名の検査", None
    if r["decision"] in ("suppressed","outside"):
        return "除外", "現設定に該当せず。過去記録を保持", None
    if links:
        p = projects[links[0]]
        if a["id"] in p["General Sources"] + p["Nikkei Sources"]:
            return "処理完了", "既存登録の出典", p["id"]
        if not a["published"] or not p["Last Updated"]:
            return "追加根拠待ち", "時点不足", p["id"]
        if a["published"][:10] < p["Last Updated"][:10]:
            return "参考情報", "案件の更新以前。背景資料", p["id"]
        return "続報候補", "同日または後発。新事実は原文照合前", p["id"]
    if r["early"] or not a["text"] and r.get("body_quality") not in ("FULL_TEXT_VERIFIED","FULL_TEXT_UNVERIFIED"):
        return "追加根拠待ち","初期兆候または見出しのみ",None
    if r["decision"] in ("mention","explore"):
        return "参考情報","探索記録。事業主体と具体的な変化を未確認",None
    return "一次判定済み","案件同定前。AI精読・確定は別工程",None


def action(r):
    stage = r.get("stage")
    if r["early"]:
        return "事業者の発表・許認可・取締役会決議を確認。需要計上は保留"
    return {"中止":"事業者に撤回の対象範囲と契約残を確認。調達取消と代替需要を区別",
            "延期":"施工者に改訂工程を確認。引取・在庫時期のずれを再評価",
            "投資決定":"発注主体と入札時期、必要規格、現地調達比率を確認",
            "正式契約候補":"契約先と供給範囲を照合。未発注の付帯工事があるか確認",
            "着工":"施工者の工程と鋼材の調達期限を照合。既発注分を除外",
            "試運転":"出荷認定・歩留まり・販売地域を確認。供給量への反映は保留",
            "商業稼働":"実出荷と既存設備の休止を照合し、輸入代替や輸出余力を再評価"
            }.get(stage,"事業者の原文から製品・対象拠点・数量の変更有無を確認")


def assess(db,stats,now,originals):
    projects = {p["id"]:p for p in originals}
    if not db.in_transaction:
        db.executescript("""
    CREATE TABLE IF NOT EXISTS assessment(uid TEXT PRIMARY KEY, revision TEXT, state TEXT,
       priority INTEGER, reason TEXT, owner TEXT, source TEXT, project TEXT, version TEXT,
       entered REAL, checked REAL, retry INTEGER, due REAL, task TEXT);
    CREATE TABLE IF NOT EXISTS watch_transitions(uid TEXT, state TEXT, at REAL, revision TEXT, reason TEXT);
    """)
    known = set()
    started = now.timestamp()
    count = 0
    changed = 0
    grouping="a.digest"
    join=""
    if "selection" in stats:
        grouping="coalesce(s.grouping,a.uid)"
        join="LEFT JOIN selection s USING(uid)"
    if "platform" in stats:
        from src.intelligence_watch_platform import decision
        cases = db.execute("SELECT * FROM platform_intake ORDER BY enter,uid")
    else:
        cases = db.execute(f"""SELECT a.uid,{grouping} digest,a.doc,a.result,c.enter FROM candidates c
          JOIN archive a USING(uid) {join} WHERE a.dirty=0 ORDER BY c.enter,a.uid""").fetchall()
    for row in cases:
        uid = row["uid"]
        a=json.loads(row["doc"])
        r=json.loads(decision(row["result"]) if "platform" in stats else row["result"])
        key = row["digest"]
        dup = key in known
        known.add(key)
        prior = db.execute("SELECT * FROM assessment WHERE uid=?",(uid,)).fetchone()
        revision = key_for([a,r,dup,[(k,projects.get(k,{}).get("Last Updated"),
                                     uid in projects.get(k,{}).get("General Sources",[]),
                                     uid in projects.get(k,{}).get("Nikkei Sources",[])) for k in r["links"]]])
        retry = 0
        if prior and prior["revision"]==revision and prior["state"]!="分析済み":
            if prior["state"]!="再試行" or started < prior["due"]:
                continue
            retry = prior["retry"]
        priority = 0 if r["links"] or r["notify"] else 1 if r["primary"]=="T1" else 2
        due = None
        try:
            state,reason,pid=decide(a,r,projects,dup)
            task=action(r)
        except (KeyError,TypeError,ValueError) as exc:
            retry += 1
            state = "再試行" if retry<3 else "処理失敗"
            reason,task,pid=type(exc).__name__,"参照設定・案件整合性を確認",None
            due=started+3600*2**retry
        with (nullcontext() if db.in_transaction else transaction(db)):
            owner = "要確認" if state=="人間確認" else "local"
            entered = prior["entered"] if prior and prior["state"]==state else started
            db.execute("INSERT OR REPLACE INTO assessment VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (uid,revision,state,priority,reason,owner,a["source"],pid,r["version"],
                        entered,started,retry,due,task))
            steps = ([] if prior else ["新規"]) + ["一次評価済み","分析待ち",state]
            db.executemany("INSERT INTO watch_transitions VALUES(?,?,?,?,?)",
                           [(uid,s,started,revision,reason) for s in steps])
        count += 1
        changed += int(not prior or prior["state"]!=state)
    db.execute("""CREATE VIEW IF NOT EXISTS worklist AS SELECT x.* FROM assessment x
      JOIN archive a USING(uid) WHERE a.dirty=0""")
    join_current=" JOIN platform_intake USING(uid)" if "platform" in stats else ""
    stats["states"]=dict(db.execute("SELECT state,count(*) FROM worklist"+join_current+" GROUP BY state"))
    stats["processed_local"]=count
    stats["changed_local"]=changed
    stats["followups"]=stats["states"].get("続報候補",0)
    stats["unprocessed"]=stats["queue"]+sum(stats["states"].get(k,0) for k in ("再試行","処理失敗"))
    if stats["states"].get("処理失敗"):
        stats["alerts"].append("assessment_failed")
    oldest=db.execute("SELECT min(entered) FROM worklist WHERE state IN ('再試行','処理失敗','人間確認','企業確認待ち','追加根拠待ち')").fetchone()[0]
    stats["waiting_days"]=int((started-oldest)/86400) if oldest else 0


def capacity(records):
    """Only explicit, evidenced revisions. Per project/asset/product, never per article."""
    latest = {}
    for v in records:
        if (v.get("status")!="Committed" or v.get("early") or not v.get("source")
                or not all(v.get(k) for k in ("project","asset","product","as_of","stage","country","unit","kind"))):
            continue
        key = tuple(v[k] for k in ("project","asset","product","kind"))
        day = datetime.fromisoformat(v["as_of"]).date()
        prior = latest.get(key)
        if prior and day < prior[0]:
            continue
        facts = {k:v.get(k) for k in ("country","unit","stage","existing","after","product","kind")}
        latest[key] = (day,None if prior and day==prior[0] and prior[1]!=facts else facts)
    for key,(_,v) in latest.items():
        if v is None:
            yield dict(project=key[0],net=None,conflict=True)
            continue
        a,b = v["existing"],v["after"]
        valid = v["kind"]=="capacity" and v["stage"] in ("投資決定","着工","試運転","商業稼働","閉鎖")
        numeric = all(type(n) in (int,float) and 0<=n<float("inf") for n in (a,b))
        yield dict(v,project=key[0],net=b-a if numeric and valid else None)
