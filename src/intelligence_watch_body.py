"""Local text acquisition. No web links, workspace notes or AI summaries are followed."""
from hashlib import sha256
import json
import re
import time

from src.intelligence_identity import normalize
from src.intelligence_watch_bounds import VERSION, edges, partition, preview_text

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


def document(rows, source, linked=None):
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
                spans = v.get("rich_text",[])
                text = plain(spans)
                size = sum(len(s["plain_text"].strip()) for s in spans
                           if s.get("href") or (s.get("text") or {}).get("link"))
                if k in ("paragraph","bulleted_list_item","numbered_list_item","heading_2","heading_3") and (
                        text and size >= .75*len(text) and len(text)<=260):
                    k = "link_card"
                yield k,text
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
    offset = 0
    for k,v in pairs:
        if STOP.search(v) and (k.startswith("heading") or k=="paragraph" and len(v)<80):
            break
        partial |= k in ("attachment","skip")
        if v:
            if linked is not None and k=="link_card":
                linked.extend(range(offset,offset+len(v.splitlines())))
            lines.append(v)
            offset += len(v.splitlines())
    return "\n".join(lines),partial


def quality(raw, meta, incomplete=False, *, held=None):
    if held is None:
        held = partition(raw)
    incomplete |= any(v in ("uncertain_tail","headline_cluster","related","repeated_edge","missing_body") for v in held.values())
    lines = [s.strip() for i,s in enumerate(raw.splitlines()) if s.strip() and i not in held]
    cleaned = "\n".join(s for s in lines if not NOISE.search(s))
    status = meta.get("Full Text Status")
    claim = meta.get("BodyHash")
    exact = (DIGEST(raw.strip()) == claim if claim else
             status=="saved" and meta.get("Text Length")==len(raw.strip()))
    if LIMITED.search(raw):
        kind = "PAYWALL"
    elif not raw.strip():
        kind = "UNKNOWN" if incomplete else "EMPTY"
    elif not cleaned or "missing_body" in held.values() or status=="rejected_navigation_text" or (
            len(cleaned)<850 and re.search(r"TradingView, Inc.|consent of the publisher|Daha fazla bilgi|Share Price,|Design Registration|Global Marketplace\nAccess",cleaned,re.I)):
        kind,cleaned = "BOILERPLATE",""
    elif incomplete or re.search(r"…(?:\s|$)|\.{3}$|\[continued\]|続きを読む",cleaned) or (
            not exact and (claim or meta.get("Text Length"))):
        kind = "PARTIAL_TEXT"
    elif (exact and not held and ((len(cleaned)>(180 if status=="saved" else 900)
          and len(re.findall(r"[。.!?」”]",cleaned))>=3)
          or (claim and status=="saved" and meta.get("Text Length")==len(raw.strip())
              and cleaned==raw.strip() and len(re.findall(r"[。!?！？]|\.(?:\s|$)",cleaned))>=2
              and not re.search(r"preview|抜粋|要約|続き|概要のみ",cleaned,re.I)))
          and len(cleaned)>len(raw)*.65
          and not re.search(r"subscribe|footer|advertisement|copyright|browser|cookies|privacy policy|share price|log in|sign up|転載|ログイン|無料会員|記事一覧|your email|related articles|directly to WhatsApp|straight in your inbox|investment adviser|financial instruments|for correction\.",cleaned,re.I)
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
    CREATE TABLE IF NOT EXISTS body_guard(uid TEXT PRIMARY KEY, version INTEGER, metadata TEXT,
        partial INTEGER, linked TEXT, reasons TEXT);
    CREATE TABLE IF NOT EXISTS body_edge(uid TEXT, publisher TEXT, line TEXT, article TEXT,
        PRIMARY KEY(uid,line));
    CREATE INDEX IF NOT EXISTS by_edge ON body_edge(publisher,line,article);
    CREATE TABLE IF NOT EXISTS boundary_queue(uid TEXT PRIMARY KEY);
    """)
    db.execute("INSERT OR IGNORE INTO boundary_queue SELECT uid FROM body_guard WHERE version<>?",(VERSION,))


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


def store(db,a,raw,meta,partial=False,origin="blocks",linked=(),*,replay=False):
    uid = a["id"]
    publisher = meta.get("host") or meta.get("Source")
    if not replay:
        old = set(db.execute("SELECT publisher,line FROM body_edge WHERE uid=?",(uid,)).fetchall())
        current = {(str(publisher),s) for s in edges(raw)} if publisher else set()
        keys = current | {tuple(k) for k in old}
        def common():
            return {(p,k) for p,k in keys if db.execute(
                "SELECT count(DISTINCT article) FROM body_edge WHERE publisher=? AND line=?",
                (p,k)).fetchone()[0]>=3}
        before = common()
        db.execute("DELETE FROM body_edge WHERE uid=?",(uid,))
        title = DIGEST(normalize(a["title"]))
        db.executemany("INSERT INTO body_edge VALUES(?,?,?,?)",[(uid,p,k,title) for p,k in current])
        for p,k in before ^ common():
            db.execute("""INSERT OR IGNORE INTO boundary_queue SELECT uid FROM body_edge
                          WHERE publisher=? AND line=?""",(p,k))
    common_lines = [r[0] for r in db.execute("""SELECT e.line FROM body_edge e JOIN body_edge v
        ON v.publisher=e.publisher AND v.line=e.line WHERE e.uid=?
        GROUP BY e.line HAVING count(DISTINCT v.article)>=3""",(uid,))]
    held = partition(raw,linked,common_lines)
    proof = {k:meta.get(k) for k in ("BodyHash","Text Length","Full Text Status","host","Source")}
    db.execute("INSERT OR REPLACE INTO body_guard VALUES(?,?,?,?,?,?)",
               (uid,VERSION,json.dumps(proof),int(partial),json.dumps(linked),json.dumps(held)))
    db.execute("DELETE FROM boundary_queue WHERE uid=?",(uid,))
    kind,clean = quality(raw,meta,partial,held=held)
    if origin=="prior_excerpt" and kind.startswith("FULL_"):
        kind="PARTIAL_TEXT"
    prev = db.execute("SELECT hash,quality,edited FROM body_store WHERE uid=?",(uid,)).fetchone()
    stamp,h = time.time(),DIGEST(clean)
    # The DO UPDATE arm forces ABORT even inside the selection_text trigger.
    # Plain UPDATE preserves that trigger's INSERT OR IGNORE and queue age.
    # All callers hold the single-writer lock and a transaction.
    if prev:
        db.execute("""UPDATE body_store SET edited=?,quality=?,raw=?,clean=?,hash=?,
            fetched=CASE WHEN ? THEN fetched ELSE ? END,origin=? WHERE uid=?""",
            (a["edited"],kind,raw,clean,h,int(replay),stamp,origin,uid))
    else:
        db.execute("INSERT INTO body_store VALUES(?,?,?,?,?,?,?,?)",
                   (uid,a["edited"],kind,raw,clean,h,stamp,origin))
    db.execute("INSERT INTO body_log VALUES(?,?,?,?)",(uid,h,kind,stamp))
    if not replay or not prev or tuple(prev)!=(h,kind,a["edited"]):
        plain = normalize(a["title"]+" "+clean)
        index(db,uid,plain)
        db.execute("UPDATE archive SET dirty=max(dirty,1),plain=? WHERE uid=?",(plain,uid))
    if origin=="blocks" and not replay:
        db.execute("DELETE FROM body_queue WHERE uid=?",(uid,))


def refresh_boundaries(db,limit=250):
    """Recheck previously seen cards locally as new templates become recognizable."""
    db.execute("""DELETE FROM boundary_queue WHERE uid NOT IN
        (SELECT uid FROM archive a JOIN body_store b USING(uid)
         WHERE b.edited IS json_extract(a.doc,'$.edited'))""")
    rows = db.execute("""SELECT a.doc,b.raw,g.metadata,g.partial,b.origin,g.linked
        FROM boundary_queue q JOIN body_guard g USING(uid) JOIN archive a USING(uid)
        JOIN body_store b USING(uid) WHERE b.edited IS json_extract(a.doc,'$.edited')
        ORDER BY q.rowid LIMIT ?""",(limit,)).fetchall()
    for doc,raw,meta,partial,origin,linked in rows:
        store(db,json.loads(doc),raw,json.loads(meta),bool(partial),origin,json.loads(linked),replay=True)
    return len(rows)


def schedule(db,a,priority):
    db.execute("""INSERT INTO body_queue VALUES(?,?,0,0,NULL,?)
        ON CONFLICT(uid) DO UPDATE SET priority=min(priority,excluded.priority)""",
        (a['id'],priority,time.time()))


def drain(db,request,limit,seconds=150,ordered=None,reserve=None):
    from src.intelligence_watch_store import transaction
    start = time.monotonic()
    failures = done = 0
    rows=ordered if ordered is not None else db.execute("""SELECT q.uid,a.doc,q.attempts FROM body_queue q
       JOIN archive a USING(uid) WHERE attempts<3 AND due<=?
       ORDER BY CASE WHEN priority=0 THEN 0 WHEN entered<? THEN 1 ELSE priority+1 END,
                entered,received DESC LIMIT ?""",(time.time(),time.time()-7*86400,limit)).fetchall()
    stamp=time.time()
    for uid,doc,tries,*lane in rows[:limit]:
        if time.monotonic()-start>seconds or failures>=2:
            break
        if reserve and not reserve(uid,lane[0]):
            continue
        a = json.loads(doc)
        try:
            linked = []
            raw,partial = document(children(request,uid),a["source"],linked)
            meta=a
            if lane:
                proof=db.execute("SELECT meta FROM body_proof WHERE uid=? AND edited=?",(uid,a["edited"])).fetchone()
                if proof:
                    meta={**json.loads(proof[0]),**a}
            with transaction(db):
                store(db,a,raw,meta,partial,linked=linked)
                if reserve:
                    db.execute("""UPDATE allowance SET (quality,usable)=
                        (SELECT quality,clean<>'' FROM body_store WHERE uid=?)
                        WHERE uid=? AND quality IS NULL AND run=(SELECT max(run) FROM fills)""",(uid,uid))
                if lane:
                    db.execute("INSERT INTO platform_batch VALUES(?,?,?,?,?)",(stamp,uid,lane[0],tries,"read"))
            done += 1
        except Exception as exc:
            db.execute("UPDATE body_queue SET attempts=attempts+1,due=?,error=? WHERE uid=?",
                       (time.time()+3600*2**tries,type(exc).__name__,uid))
            failures += 1
            if reserve:
                db.execute("UPDATE allowance SET quality=? WHERE uid=? AND run=(SELECT max(run) FROM fills)",
                           ("failed:"+type(exc).__name__,uid))
            if lane:
                db.execute("INSERT INTO platform_batch VALUES(?,?,?,?,?)",(stamp,uid,lane[0],tries,type(exc).__name__))
    backlog,oldest = db.execute("SELECT count(*),min(entered) FROM body_queue").fetchone()
    return dict(fetched=done,failed=failures,pending=backlog,oldest_days=int((time.time()-oldest)/86400) if oldest else 0)


def enriched(db,a):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='body_store'").fetchone():
        return a
    row = db.execute("SELECT clean,quality FROM body_store WHERE uid=? AND edited IS ?",(a["id"],a.get("edited"))).fetchone()
    if row:
        return dict(a,text=row[0],coverage=row[1])
    text=preview_text(a["text"])
    if text!=a["text"]:
        return dict(a,text=text,coverage=a["coverage"] if text else "title")
    return a

def review_previews(db):
    """Reindex old previews once per boundary revision. Never edit original doc."""
    db.execute("""CREATE TABLE IF NOT EXISTS preview_review(
        uid TEXT,revision TEXT,policy INTEGER,checked REAL,held TEXT,
        PRIMARY KEY(uid,revision,policy))""")
    row=db.execute("SELECT v FROM cursor_state WHERE k='preview_policy'").fetchone()
    if row and row[0]==str(VERSION):
        return 0
    count=0
    for uid,raw,body,old in db.execute("""SELECT a.uid,doc,b.uid,a.plain FROM archive a LEFT JOIN body_store b
        ON b.uid=a.uid AND b.edited IS json_extract(doc,'$.edited') WHERE json_extract(doc,'$.text')<>''"""):
        a=json.loads(raw)
        log_preview(db,a)
        text=normalize(a["title"]+" "+preview_text(a["text"]))
        if not body and old!=text:
            index(db,uid,text)
            db.execute("UPDATE archive SET dirty=max(dirty,1),plain=? WHERE uid=?",(text,uid))
            count+=1
    db.execute("INSERT OR REPLACE INTO cursor_state VALUES('preview_policy',?)",(str(VERSION),))
    return count


def log_preview(db,a):
    raw=a["text"]
    if not raw or preview_text(raw)==raw:
        return False
    db.execute("""CREATE TABLE IF NOT EXISTS preview_review(
        uid TEXT,revision TEXT,policy INTEGER,checked REAL,held TEXT,
        PRIMARY KEY(uid,revision,policy))""")
    db.execute("INSERT OR IGNORE INTO preview_review VALUES(?,?,?,?,?)",
        (a["id"],DIGEST(raw),VERSION,time.time(),json.dumps(partition(raw))))
    return True
