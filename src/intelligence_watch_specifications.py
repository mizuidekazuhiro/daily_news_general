"""Recover proposal-level specs from bounded evidence. No network, notes or case defaults.

An issuer is trusted metadata supplied by the caller, never inferred from an
arbitrary URL. A candidate is not an assignment or evidence of production.
"""
import re
import unicodedata

from src.intelligence_watch_inquiry import FUTURE_ORDER, ORDERING, PLACED

_BULLET = re.compile(r"^[•●■▪※‣◦]|^[-–]\s")
_CAP = re.compile(r"(?<![\d.])(\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten)"
                  r"[\s-]*(MTPA|Mtpy|million (?:metric )?(?:tonnes|tons) (?:a year|per year|per annum)|"
                  r"ktpa|tpa|万(?:トン|t)(?:/年)?)", re.I)
_SCHEDULE = re.compile(r"(?:(?:Q[1-4]\s*)?FY\s*['’]?\d{2,4}|mid[- ]20\d\d|"
                       r"20\d\d年(?:度|半ば|上期|下期|\d{1,2}月)?)", re.I)
_FORECAST = re.compile(r"\bby\b|commission|commision|target|schedul|expected|予定|計画|目標", re.I)
_SPEC = re.compile(r"\d[\d,]*(?:\.\d+)?\s*(?:mm\b|kg\s*(?:/|per)\s*m(?:etre|eter)?\b|"
                   r"-\s*t(?:on(?:ne)?)?\b|-\s*stand\b|-\s*strand\b|ミリ|ストランド)|"
                   r"\b(?:one|two|three|four|five|six)-strand\b", re.I)
_ORDER = re.compile(r"has contracted |part of the order|発注済|受注した|"+PLACED,re.I)
_UNCERTAIN = re.compile(r"\b(?:if|not|never|no|cancel\w*|postpone\w*|delay\w*|may|could)\b|"
                        r"未発注|見送|延期|中止|計画変更|未定|していない|可能性",re.I)


def _norm(s):
    return " ".join(unicodedata.normalize("NFKC",s).replace("\xad","").split())


def mixed_capacity(text):
    """Do not attach a flattened table's neighbouring capacities to one site."""
    s = _norm(text)
    values = list(_CAP.finditer(s))
    if len(values) < 2:
        return False
    if len(values) == 2:
        # Only treat a contiguous from/to pair as one comparison.
        before = s[:values[0].start()]
        between = s[values[0].end():values[1].start()].strip().casefold()
        if (between == "to" and re.search(r"\bfrom\s*$",before,re.I)) or between in {"から","→"}:
            return False
    return True


def _pattern(names):
    words = [re.escape(_norm(n)) for n in names if n and n.strip()]
    return re.compile(r"(?<![a-z0-9])(?:"+"|".join(words or [r"(?!)"])+r")(?![a-z0-9])",re.I)


def _blocks(units):
    """Keep the heading, a continuation, and its direct bullet list together."""
    block = []
    for n,u in enumerate(units):
        text = _norm(u.get("text",""))
        if not text:
            continue
        key = u.get("page"),u.get("column")
        if block:
            prev = block[-1][1]
            follows = _BULLET.search(text) or (
                prev[-1] not in ".?!。！？" and u.get("kind") == "paragraph"
                and not _BULLET.search(prev) and text[0].islower())
            if key != block[0][2] or not follows or u.get("kind") in ("heading","row"):
                yield block
                block = []
        block.append((n,text,key))
    if block:
        yield block


def _stage(s):
    if re.search("cancelled|canceled|撤回|中止",s,re.I):
        return "cancellation_review"
    if re.search("postpone|delay|延期",s,re.I):
        return "delay_review"
    if _UNCERTAIN.search(s):
        return "review"
    if re.search("civil works? (?:is |are )?(?:underway|in progress)|土木工事中",s,re.I):
        return "civil"
    if re.search(ORDERING,s,re.I):
        return "ordering"
    if re.search(FUTURE_ORDER,s,re.I):
        return "plan"
    if _ORDER.search(s):
        return "order"
    if re.search(r"\b(?:plans?|announced|proposed)\b|計画",s,re.I):
        return "plan"
    return "unknown"


def table_candidates(units,place,other,rivals):
    """Column-aligned proposals only. Never promote OCR or inferred spanning cells."""
    for index,u in enumerate(units):
        cells=u.get("cells") or []
        headers=u.get("headers") or []
        boxes=u.get("cell_boxes") or []
        if not u.get("row") or not len(headers)==len(cells)==len(boxes) or len(cells)<2:
            continue
        hits=[i for i,h in enumerate(headers) if place.search(h)]
        if len(hits)!=1 or hits[0]==0 or not cells[0]:
            continue
        k=hits[0]
        if not boxes[k] or any(p.search(headers[k]+" "+cells[k]+" "+cells[0]) for p in (other,rivals)):
            continue
        if not re.search("capacity|能力",cells[0],re.I) or not _CAP.fullmatch(_norm(cells[k])):
            continue
        yield dict(scope="table_review",start=index,end=index,witness=index,page=u.get("page"),
                   column=k,row=u["row"],box=boxes[k],header=headers[k],metric=cells[0],
                   capacity=[cells[k]],stage="review",schedule=[],products=[],dimensions=[],maker=None)


def extract_specs(units, *, company, site, aliases=(), other_sites=(), competitors=(),
                  issuer="", role="operator", makers=(), products=()):
    """Yield local evidence indexed by unit positions; no cross-document joins.

    Args: units from intelligence_watch_document.extract; company/site are
    query labels. aliases, other_sites, competitors, makers are iterable names.
    role is operator, maker, or report. All quantities retain their original
    unit. Never sum records or assume a target date means actual operation.
    """
    names = [_norm(n).casefold() for n in [company,*aliases] if n and n.strip()]
    if not _norm(company) or not _norm(site) or role not in ("operator","maker","report"):
        raise ValueError("invalid specification query")
    owner, place = _pattern(names), _pattern([site])
    rivals, other = _pattern(competitors), _pattern(other_sites)
    vendor = _pattern(makers)
    product_phrases = [(_norm(term), re.compile(
        r"(?<![a-z])" + r"[\s-]*".join(re.escape(word) for word in _norm(term).split())
        + r"(?![a-z])", re.I))
        for term in products if term and term.strip()]
    by_owner = role == "operator" and _norm(issuer).casefold() in names
    result = list(table_candidates(units,place,other,rivals)) if by_owner else []
    preceding = None
    for block in _blocks(units):
        start, head, (page,col) = block[0]
        text = " ".join(v[1] for v in block)
        own = bool(owner.search(text))
        targeted = bool(place.search(text))
        ambiguous = bool(rivals.search(text) or other.search(text) or mixed_capacity(text)
                         or (role=="operator" and issuer and not by_owner))
        same = preceding == (page,col,start-1) and not ambiguous
        preceding = (page,col,block[-1][0]) if own and targeted and not ambiguous else None
        if not targeted or not (own or same or by_owner):
            continue
        record = dict(page=page,column=col,start=start,end=block[-1][0],company=company,
                      site=site,role=role,review=True,capacity=[],stage="unknown",
                      schedule=[],dimensions=[],maker="",scope="local",products=[],
                      actor_basis="mention" if own else "adjacent" if same else "issuer",
                      witness=start if own or not same else start-1)
        result.append(record)
        if ambiguous:
            record["scope"] = "multiple"
            continue
        variants = re.sub(r"\s*&\s*", " and ", _CAP.sub(lambda m:m[0]+" ",text))
        # "A and B equipment" supports A equipment as a candidate within this
        # block only. Do not bridge another sentence, facility or page.
        coordinated = re.sub(r"\s+and\s+[a-zA-Z-]+\s+", " ", variants, flags=re.I)
        record["products"] = [term for term, pattern in product_phrases
                              if pattern.search(variants) or pattern.search(coordinated)]
        record["stage"] = _stage(text)
        if record["stage"] in ("cancellation_review","delay_review","review"):
            continue
        record["capacity"] = list(dict.fromkeys(m[0] for m in _CAP.finditer(text)))
        record["dimensions"] = list(dict.fromkeys(m[0] for m in _SPEC.finditer(text)))
        if role=="maker" and issuer and _ORDER.search(text):
            record["maker"]=issuer
        elif _ORDER.search(text):
            match=vendor.search(text)
            if match and re.search(r"(?:contracted|selected|awarded|発注先)\s*$",text[:match.start()],re.I):
                record["maker"]=match[0]
            elif role=="report" and own:
                relation=re.search(r"\b(?:contracted|selected)\s+([A-Z][A-Za-z0-9.-]*"
                                   r"(?:\s+[A-Z][A-Za-z0-9.-]*)*)\s+to (?:supply|build|deliver)\b",text)
                if relation:
                    record["maker"]=relation[1]
        for n,line,key in block:
            if _FORECAST.search(line):
                for m in _SCHEDULE.finditer(line):
                    record["schedule"].append(dict(unit=n,target=m[0]))
    return result
