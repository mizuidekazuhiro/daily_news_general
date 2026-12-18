"""Separate editorial evidence from navigation without discarding the local source.

Indices are zero-based raw text line numbers. A repeated sentence alone never
suppresses a fact. No host, company, postal address or card count is privileged.
"""
import hashlib
import re
import unicodedata

VERSION = 6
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


def service_cards(rows):
    """Linked service menus flattened into adjacent caption / blurb pairs."""
    groups=[]
    for i in range(0,min(12,len(rows)-1)):
        title,copy=rows[i][1],rows[i+1][1]
        if len(title)>55 or END.search(title) or STRUCTURED.search(title):
            continue
        if not 28<=len(copy)<=350 or STRUCTURED.search(copy) or re.search(r"\d|[$€£¥]",title+copy):
            continue
        if re.search(r"\b(?:marketplace|listings|events?|conferences?|videos?|webinars?|newsletters?|membership)\b",title,re.I) and re.search(
                r"\b(?:access to (?:our |the )?listings|networking opportunities|can be watched|join our|register now|subscribe to|sign up for)\b",copy,re.I):
            groups.append(i)
    if not any(2<=b-a<=4 for a,b in zip(groups,groups[1:])):
        return {}
    held={rows[j][0]:"service_card" for i in groups if any(2<=abs(i-k)<=4 for k in groups) for j in (i,i+1)}
    # Dated section links sometimes follow the story. Preserve table cells with values.
    for i,text in reversed(rows):
        if not re.fullmatch(r"\d{1,2}\s+[A-Za-z]{3}\s*\|\s*[A-Za-z &/-]{3,50}",text):
            break
        held[i]="dated_link"
    return held


def author_offset(line):
    """Require both a personal introduction and a writing role, never a degree alone."""
    intro=re.search(r"(?:^|(?<=[.!?])\s*)(?:I graduated from |Specialized in )",line)
    if not intro:
        return None
    tail=line[intro.start():]
    if not 100<=len(tail)<=750 or re.search(r'["“”|%\t$€£¥]|\d[\d.,]*\s*(?:MW|kt|mt|tpa|tons?|tonnes?)\b',tail,re.I):
        return None
    if re.search(r"\b(?:as a content specialist|I (?:now )?write (?:on|industry|about)|I am writing news|managing reports, news)\b",tail,re.I):
        return intro.start()
    return None


def editorial_lines(raw,held):
    for i,line in enumerate(raw.splitlines()):
        reason=held.get(i)
        if not reason:
            yield line
        elif reason.startswith("author_suffix:"):
            yield line.strip()[:int(reason.split(":")[1])]


def partition(raw, linked=(), repeated=()):
    """Quarantine likely recommendations. Keep tables, lists and resumed prose."""
    rows = [(i,s.strip()) for i,s in enumerate(raw.splitlines()) if s.strip()]
    held = service_cards(rows)
    linked, repeated = set(linked),set(repeated)
    if card_wall(raw):
        return {i:'missing_body' for i,s in rows}
    last_content = max((n for n,(i,_) in enumerate(rows) if i not in held),default=-1)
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
        if i in held:
            continue
        if pos>=last_content-7 and re.match(r"^Select (?:market|reference) data provided by ",s,re.I) and card_wall(s):
            held[i]="footer"
            continue
        if pos>=last_content-7:
            offset=author_offset(s)
            if offset is not None:
                flush(False)
                held[i]="author_bio" if offset==0 else "author_suffix:"+str(offset)
                continue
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
        if PROMO.search(s) and (len(s)<145 and (pos>=len(rows)-6 or i in linked)) and not STRUCTURED.search(s):
            held[i]='navigation'
            continue
        if re.match(r"^(?:Invest in .{1,140}(?:stocks|ETFs).{0,45}start (?:from|with)|Discover .{1,120} and invest before)",s,re.I):
            held[i]="promotion"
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

PROMO=re.compile(r"見逃し配信|セミナーに登録|会員登録はこちら|無料で登録|ニュースレター登録|フォローすること|フォローできなく|によって運営されています|all rights reserved|copyright ©|cookie settings|subscribe to our|sign up for",re.I)

def card_wall(text):
    # A flattened series of teaser titles plus independent UI markers.
    if re.search(r"[|\t]|(?:^|\n)(?:注[0-9]|※|出典|表[0-9])",text):
        return False
    if re.search(r"\d[\d,.]*\s*(?:[%％]|MTPA|ktpa|MW|mm|万トン|万t|tonnes?|tons?)",text,re.I):
        return False
    if re.match(r"(?:Select (?:market|reference) data provided by .{0,220}(?:Copyright|All rights reserved)(?=.{0,250}(?:Database provided by|All rights reserved|Select reference|© 20))|Copyright © .{0,150}All rights reserved\.?$)",text,re.I):
        return True
    if re.fullmatch(r"(?:Please enable JS and disable any ad blocker|Please enable JavaScript to continue)[. ]*",text.strip(),re.I):
        return True
    if re.fullmatch(r"スクラップ記事やフォロー.{1,90}マイページが作れます。",text.strip()):
        return True
    lead=re.split(r"によって運営されています|Copyright ©",text,1,flags=re.I)[0]
    if re.search(r"。[^。]{12,}。",lead) or re.search(r"\d[\d.,]*\s*(?:MTPA|ktpa|MW|mm|万トン)",lead,re.I):
        return False
    # Interviews also contain many question marks. Complete answers provide
    # positive evidence for prose even if subscription links follow the Q&A.
    if re.search(r"\b[a-z]{3,}\.\s+[A-Z][^?？\n]{18,}[.!]",lead):
        return False
    controls=len(set(m[0].lower() for m in PROMO.finditer(text)))>=2
    headings=len(re.findall(r"【[^】]{2,35}】|[?？…]",lead))
    return (controls and (headings>=3 or (len(lead)<120 and "提供コンテンツ" in lead))) or (
        text.startswith("【") and "。" not in text and text.count("【")>=3 and headings>=6)


def preview_text(raw):
    if not raw:
        return ""
    if card_wall(raw):
        return ""
    if "\n" not in raw and author_offset(raw.strip()) is None:
        return raw
    held=partition(raw)
    return "\n".join(editorial_lines(raw,held))
