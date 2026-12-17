"""Local text acquisition. No web links, workspace notes or AI summaries are followed."""
from hashlib import sha256
import json
import re
import time

from src.intelligence_identity import normalize

DIGEST = lambda s: sha256(s.encode("utf8")).hexdigest()
NOISE = re.compile(
    r"^(?:朝夕刊や電子版では|企業での記事共有や|この記事は会員|この記事の続きを|無断転載|関連記事[：:]|"
    r"トピックをフォローすると|スクラップ記事やフォロー|Nikkei Inc\.No reproduction|日経電子版に掲載|"
    r"We strive to let you one step|Please enable JS and disable|Select market data provided|"
    r"Data Source Statement:|By commenting, you agree to|Get magazine delivered to|"
    r"To continue, please click|We use cookies to improve|Listen to this article in|"
    r"天気予報[：:]|メールマガジン登録|Rain ending early\.|Updated: .* @ |Javascript is required|"
    r"Sorry, there are no recent|Sign up now to get|First Amendment: Congress|Your browser is out|"
    r"Subscribe to (?:our|the) |Also Read:|Read Also:|All rights reserved|Cookie settings|"
    r"Follow us on |Click here to |Share this (?:post|article)|Copyright (?:©|\(c\)|\d)|©\s*\d{4}|"
    r"この先は有料|残り[\d,]+文字|会員の方はログイン|ランキング$|広告$|メニュー$)", re.I)
LIMITED = re.compile(r"read premium content|subscribe to (?:continue|read|unlock)|会員限定記事|有料会員限定|有料記事です|残り[\d,]+文字|sign in to continue|active subscription|institutional subscriber",re.I)
STOP = re.compile(r"^(?:AI[分析要約]|要約|過去の分析|関連記事一覧|管理用|Summary\b|Business Implication|What Changed|Watch Items|GPT\b)",re.I)


def children(request, uid, depth=0, budget=None):
    """Read a complete tree in document order. Never yield a partial snapshot."""
    if budget is None:
        budget = [16]
    if depth > 8:
        raise ValueError("depth")
    rows, cursor, seen = [], None, set()
    while True:
        budget[0] -= 1
        if budget[0] < 0:
            raise ValueError("block limit")
        page = request("blocks/"+uid+"/children"+("?start_cursor="+cursor if cursor else ""),None)
        for block in page["results"]:
            if block.get("archived") or block.get("in_trash"):
                continue
            if block.get("has_children") and block["type"] not in ("child_page","child_database","synced_block"):
                block["nested"] = children(request,block["id"],depth+1,budget)
            rows.append(block)
        if page["has_more"] is False:
            return rows
        cursor = page["next_cursor"]
        if not cursor or cursor in seen:
            raise ValueError("cursor")
        seen.add(cursor)


def document(rows, source):
    def plain(spans):
        return "".join(s["plain_text"] for s in spans).strip()
    def walk(nodes):
        for b in nodes:
            k = b["type"]
            v = b[k]
            if k in ("child_database","child_page","synced_block","bookmark","embed","link_preview","code"):
                yield "skip",""
                continue
            if k == "table_row":
                yield k,"\t".join(map(plain,v["cells"]))
            elif k in ("file","pdf","image","video","audio"):
                yield "attachment",plain(v.get("caption",[]))
            elif k == "unsupported":
                yield "skip",""
            else:
                yield k,plain(v.get("rich_text",[]))
            yield from walk(b.get("nested",[]))
    pairs = list(walk(rows))
    starts = [i for i,(k,v) in enumerate(pairs) if k.startswith("heading") and v in ("本文","記事本文","Full Text")]
    if len(starts)>1:
        return "",True
    if starts:
        pairs = pairs[starts[0]+1:]
    elif source=="nikkei" and any(k.startswith("heading") for k,_ in pairs):
        return "",True
    lines = []
    partial = False
    for k,v in pairs:
        if STOP.search(v) and (k.startswith("heading") or k=="paragraph" and len(v)<80):
            break
        partial |= k in ("attachment","skip")
        if v:
            lines.append(v)
    return "\n".join(lines),partial


def quality(raw, meta, incomplete=False):
    lines = [s.strip() for s in raw.splitlines() if s.strip()]
    # A syndicated template appends five unpunctuated headlines and an address.
    # Only remove the complete signature, never cut a free-form article by length.
    if (len(lines)>=8 and lines[0].startswith("We strive to let you one step")
            and lines[-1].endswith("82445 R.O.C.") and "reported by" in lines[1]
            and all(len(s)<180 and not s.endswith((".", "。")) for s in lines[-6:-1])):
        lines=lines[2:-6]
    cleaned = "\n".join(s for s in lines if not NOISE.search(s))
    status = meta.get("Full Text Status")
    claim = meta.get("BodyHash")
    exact = (DIGEST(raw.strip()) == claim if claim else
             status=="saved" and meta.get("Text Length")==len(raw.strip()))
    if LIMITED.search(raw):
        kind = "PAYWALL"
    elif not raw.strip():
        kind = "UNKNOWN" if incomplete else "EMPTY"
    elif not cleaned or status=="rejected_navigation_text" or (
            len(cleaned)<850 and re.search(r"82445 R.O.C.|TradingView, Inc.|consent of the publisher|Daha fazla bilgi|Share Price,|Design Registration|Global Marketplace\nAccess",cleaned,re.I)):
        kind,cleaned = "BOILERPLATE",""
    elif incomplete or re.search(r"…(?:\s|$)|\.{3}$|\[continued\]|続きを読む",cleaned) or (
            not exact and (claim or meta.get("Text Length"))):
        kind = "PARTIAL_TEXT"
    elif (exact and len(cleaned)>(180 if status=="saved" else 900)
          and len(re.findall(r"[。.!?」”]",cleaned))>=3 and len(cleaned)>len(raw)*.65
          and not re.search(r"subscribe|footer|advertisement|copyright|browser|cookies|privacy policy|share price|log in|sign up|転載|ログイン|無料会員|記事一覧|your email|related articles|82445 R\.O\.C\.|directly to WhatsApp|straight in your inbox|investment adviser|financial instruments|for correction\.",cleaned,re.I)
          and not re.search(r"log in to|access denied|enable cookies|captcha|temporarily unavailable",cleaned,re.I)
          and re.search(r'[。.!?」”）)]\s*$',cleaned)):
        kind = "FULL_TEXT_VERIFIED"
    else:
        kind = "FULL_TEXT_UNVERIFIED"
    return kind,cleaned


def initialize(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS body_store(uid TEXT PRIMARY KEY, edited TEXT, quality TEXT,
        raw TEXT, clean TEXT, hash TEXT, fetched REAL, origin TEXT);
    CREATE TABLE IF NOT EXISTS body_queue(uid TEXT PRIMARY KEY, priority INTEGER, attempts INTEGER,
        due REAL, error TEXT, entered REAL);
    CREATE TABLE IF NOT EXISTS body_log(uid TEXT, hash TEXT, quality TEXT, checked REAL);
    CREATE VIRTUAL TABLE IF NOT EXISTS watch_search USING fts5(uid UNINDEXED, content, tokenize='trigram');
    CREATE TABLE IF NOT EXISTS search_row(uid TEXT PRIMARY KEY, num INTEGER UNIQUE);
    """)


def index(db,uid,plain):
    db.execute("INSERT OR IGNORE INTO search_row(uid,num) SELECT ?, coalesce(max(num),0)+1 FROM search_row",(uid,))
    db.execute("INSERT OR REPLACE INTO watch_search(rowid,uid,content) SELECT num,uid,? FROM search_row WHERE uid=?",
               (plain,uid))


def search(db,term):
    key = normalize(term)
    if not key:
        return []
    if len(key)<3:
        return [x[0] for x in db.execute("SELECT uid FROM watch_search WHERE instr(content,?)",(key,))]
    return [x[0] for x in db.execute("SELECT uid FROM watch_search WHERE content MATCH ?",
                                    ('"'+key.replace('"','""')+'"',))]


def store(db,a,raw,meta,partial=False,origin="blocks"):
    uid = a["id"]
    kind,clean = quality(raw,meta,partial)
    if origin=="prior_excerpt" and kind.startswith("FULL_"):
        kind="PARTIAL_TEXT"
    prev = db.execute("SELECT hash,quality,edited FROM body_store WHERE uid=?",(uid,)).fetchone()
    stamp,h = time.time(),DIGEST(clean)
    db.execute("INSERT OR REPLACE INTO body_store VALUES(?,?,?,?,?,?,?,?)",
               (uid,a["edited"],kind,raw,clean,h,stamp,origin))
    db.execute("INSERT INTO body_log VALUES(?,?,?,?)",(uid,h,kind,stamp))
    if not prev or tuple(prev)!=(h,kind,a["edited"]):
        plain = normalize(a["title"]+" "+(clean or a["text"]))
        index(db,uid,plain)
        db.execute("UPDATE archive SET dirty=max(dirty,1),plain=? WHERE uid=?",(plain,uid))
    if origin=="blocks":
        db.execute("DELETE FROM body_queue WHERE uid=?",(uid,))


def schedule(db,a,priority):
    db.execute("""INSERT INTO body_queue VALUES(?,?,0,0,NULL,?)
        ON CONFLICT(uid) DO UPDATE SET priority=min(priority,excluded.priority)""",
        (a['id'],priority,time.time()))


def drain(db,request,limit,seconds=150):
    from src.intelligence_watch_store import transaction
    start = time.monotonic()
    failures = done = 0
    for uid,doc,tries in db.execute("""SELECT q.uid,a.doc,q.attempts FROM body_queue q
       JOIN archive a USING(uid) WHERE attempts<3 AND due<=?
       ORDER BY CASE WHEN priority=0 THEN 0 WHEN entered<? THEN 1 ELSE priority+1 END,
                entered,received DESC LIMIT ?""",(time.time(),time.time()-7*86400,limit)).fetchall():
        if time.monotonic()-start>seconds or failures>=2:
            break
        a = json.loads(doc)
        try:
            raw,partial = document(children(request,uid),a["source"])
            with transaction(db):
                store(db,a,raw,a,partial)
            done += 1
        except Exception as exc:
            db.execute("UPDATE body_queue SET attempts=attempts+1,due=?,error=? WHERE uid=?",
                       (time.time()+3600*2**tries,type(exc).__name__,uid))
            failures += 1
    backlog,oldest = db.execute("SELECT count(*),min(entered) FROM body_queue").fetchone()
    return dict(fetched=done,failed=failures,pending=backlog,oldest_days=int((time.time()-oldest)/86400) if oldest else 0)


def enriched(db,a):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='body_store'").fetchone():
        return a
    row = db.execute("SELECT clean,quality FROM body_store WHERE uid=? AND edited IS ?",(a["id"],a.get("edited"))).fetchone()
    if row:
        return dict(a,text=row[0],coverage=row[1])
    return a
