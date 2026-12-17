"""Separate editorial evidence from navigation without discarding the local source.

Indices are zero-based raw text line numbers. A repeated sentence alone never
suppresses a fact. No host, company, postal address or card count is privileged.
"""
import hashlib
import re
import unicodedata

VERSION = 2
RELATED = re.compile(
    r"^(?:関連記事(?:一覧)?|あわせて読みたい|こちらも(?:どうぞ|おすすめ)|おすすめ(?:記事)?|"
    r"新着記事|人気記事|アクセスランキング|もっと読む|関連ニュース|こちらも読む|"
    r"(?:more|related|recommended|latest|similar|trending|popular|other)\s+"
    r"(?:stories|articles|posts|news|reading|headlines)|read (?:also|next|more)|"
    r"also read|you (?:may|might) also like|more from this section|in case you missed it|"
    r"tin liên quan|berita terkait|관련 기사|相关新闻|相關新聞|weitere meldungen)"
    r"\s*(?:[›»→>|]+)?\s*(?P<tail>[:：].*)?$", re.I)
BYLINE = re.compile(r"^(?:.{0,35}\d{1,2}:\d\d\s+)?(?:reported|written|edited|posted) by .{1,70}$",re.I)
END = re.compile(r"[。.!?！？][」”’\"')）]*$")
STRUCTURED = re.compile(
    r"[\t|]|^(?:[•●※*・#]|[-–]\s|\d{1,3}[.)、]\s*|注\s*\d|図\s*\d|表\s*\d|"
    r"(?:fig(?:ure)?|table|note|source|footnote)\b|出所|出典)|"
    r"^[^:：]{1,32}[:：]\s*(?:[約計$€£¥₹\d]|.{1,20}$)|^(?:[$€£¥₹]|\d[\d.,]*\s*(?:万|億|%|kt|mt|t\b))|"
    r"^.{1,25}\s*\d[\d.,]*\s*(?:ktpa|mtpa|tpa|万トン|億円|千トン|kt|mt|t/年|tonnes? per year)$",re.I)
CHROME = re.compile(r"(?:https?://|©|copyright|contact us|newsletter|follow us|terms of use|"
                    r"all rights|privacy|[|»›]|^(?:no\.?\s*\d+,|address[:,]|tel[.:]|〒))",re.I)


def fingerprint(line):
    line = " ".join(unicodedata.normalize("NFKC",line).casefold().split())
    return hashlib.sha256(line.encode()).hexdigest()


def edges(raw):
    """Only learn card-like fragments and controls at the edges of an article."""
    lines = [v.strip() for v in raw.splitlines() if v.strip()]
    for s in set(lines[:3]+lines[-10:]):
        if 8<=len(s)<=200 and not STRUCTURED.search(s) and (not END.search(s) or CHROME.search(s)):
            yield fingerprint(s)


def partition(raw, linked=(), repeated=()):
    """Quarantine likely recommendations. Keep tables, lists and resumed prose."""
    rows = [(i,s.strip()) for i,s in enumerate(raw.splitlines()) if s.strip()]
    held = {}
    linked, repeated = set(linked),set(repeated)
    group = []
    after_text = section = False
    def flush(at_end):
        if not group:
            return
        duplicated = [i for i,s in group if repeated and fingerprint(s) in repeated]
        if section or len(group)>=3 or (after_text and (at_end or duplicated)):
            for i,_ in group:
                held[i] = "related" if section else "headline_cluster" if len(group)>1 else "uncertain_tail"
        for i in duplicated:
            held[i] = "repeated_edge"
        group.clear()

    for pos,(i,s) in enumerate(rows):
        if re.search(r"^(?:\(?you can now subscribe to|subscribe to (?:our|the|.{1,45} and read)|"
                     r"join our .{1,30} channel|.{0,360}subscribe to our .{1,25} feeds?\b)",s,re.I):
            held[i] = "subscription"
            continue
        mark = RELATED.fullmatch(s)
        if mark:
            flush(False)
            held[i] = "recommendation_label"
            section = not mark["tail"] or not mark["tail"][1:].strip()
            continue
        if i in linked:
            held[i] = "link_card"
            continue
        if BYLINE.fullmatch(s):
            held[i] = "byline"
            continue
        if pos>=len(rows)-3 and re.match(r"^(?:contact us\b|address[:,]|no\.?\s*\d+,|tel[.:]|〒)",s,re.I):
            held[i] = "footer"
            continue
        if pos>=len(rows)-3 and CHROME.search(s) and len(s)<=200 and not STRUCTURED.search(s):
            if not END.search(s) or fingerprint(s) in repeated:
                held[i] = "footer"
                continue
        if STRUCTURED.search(s):
            flush(False)
            section = False
            continue
        if not END.search(s) and 6<=len(s)<=200 and not re.search(r"[。！？]|[a-z]{3,}\.\s+[A-Z]",s):
            group.append((i,s))
            continue
        if section and len(s)<=100 and not re.search(r"[。.!?！？]\s*\S",s.rstrip("。.!?！？")):
            held[i] = "related"
            continue
        flush(False)
        section = False
        after_text |= bool(END.search(s)) or len(s)>200
    flush(True)
    # A byline followed only by short headlines and a footer can mean the
    # article was never saved. Never manufacture a body out of those cards.
    start = max((i for i,k in held.items() if k=="byline"),default=-1)
    tail = [(i,s) for i,s in rows if i>start and held.get(i)!="footer"]
    if (start>=0 and "footer" in held.values() and len(tail)>=2
            and all(len(s)<=200 and not END.search(s) and "\t" not in s for _,s in tail)
            and any(k in ("headline_cluster","repeated_edge","uncertain_tail") for k in held.values())):
        for i,_ in tail:
            held[i]="missing_body"
    return held
