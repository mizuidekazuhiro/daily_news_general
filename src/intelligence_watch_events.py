"""Second pass over *display* slots. No writes to cases, claims or article storage."""
import re
import unicodedata
from collections import defaultdict
from decimal import Decimal


def _text(s):
    return " ".join(unicodedata.normalize("NFKC", s or "").casefold().split())


_MONEY = re.compile(
    r"(?:(?:us)?\$|usd\s*)\s*(\d+(?:\.\d+)?)\s*(million|billion|m|b|bn)\b"
    r"|(\d+(?:\.\d+)?)億(?:(\d+)万)?(ドル|円|ユーロ)"
)


def _amounts(s):
    for amount, scale, oku, man, unit in _MONEY.findall(re.sub(r"(?<=\d),(?=\d{3})", "", s)):
        if amount:
            yield "ドル", Decimal(amount) * (10**6 if scale.startswith("m") else 10**9)
        else:
            yield unit, Decimal(oku) * 10**8 + Decimal(man or 0) * 10000


def _tokens(s):
    """Keep contiguous English words and short overlapping Japanese phrases."""
    for word in re.findall(r"[a-zà-ž]{3,}|[ぁ-ヿ一-龥]{3,}", s):
        if word.isascii() or word[0] < "ぁ":
            yield word
        else:
            for i in range(len(word)-2):
                yield word[i:i+3]


_ACTIONS = tuple(re.compile(p) for p in (
    r"breaks? ground|broke(?:n)? ground|groundbreaking|着工|起工|khởi công|peletakan batu pertama",
    r"発注|受注|award(?:ed|s)? contract|order (?:placed|received)|wins? order",
    r"契約締結|調印|sign(?:s|ed)? (?:a )?(?:contract|deal)",
    r"生産開始|稼働開始|launches production|commissioned|commercial production|inaugurat",
    r"初回?生産|produc(?:e[sd]?|ing) (?:its |the )?first\b|first production",
    r"減産|cuts? (?:output|production)",
    r"shuts?\b|shutter|halt|shutdown|操業停止|休止",
    r"撤退|撤回|withdraw|取り下げ", r"中止|cancel", r"延期|遅れ|delay|postpone",
    r"restart|resume|再稼働|再開", r"回避|avert|avoid", r"否定|den(?:y|ies|ied)|no plans",
    r"速報|preliminary", r"確報|final figures", r"訂正|修正|変更|corrected|revis|changes?|switch",
    r"価格改定|値上げ|price hike", r"値下げ|price cut", r"認証|certific", r"商業出荷|commercial shipments?",
    r"供給元|供給者|メーカー|調達先|suppli(?:er|ed by)|contractor",
    r"announces? plans?|planned for|新設計画|計画発表|plans? (?:to |for )",
))
_FIELDS = ("projects", "site", "equipment", "product", "country", "amount", "schedule",
           "capacity", "period", "counterparty", "stage", "event_date", "subsidiary",
           "status", "supplier", "share", "phase", "contract_id", "plant_id", "facility_id")


def _signals(r):
    title = _text(r["title"])
    lead = _text(r.get("event_lead"))
    measures = set(_amounts(title))
    for n, scale in re.findall(r"(\d+(?:\.\d+)?)\s*(万トン|million (?:tons?|mt)|mtpa|%)", title):
        measures.add(("%" if scale == "%" else "t", Decimal(n) *
                      (1 if scale == "%" else 10**4 if scale == "万トン" else 10**6)))
    # Start of the lead may clarify a generic headline.
    actions = {i for i, test in enumerate(_ACTIONS) if test.search(title)}
    if not actions and _ACTIONS[0].search(lead[:150]):
        actions.add(0)
    places = set(re.findall(r"\b(?:at|in|near|from|by)\s+([A-Z][\w-]+)", r["title"]))
    places.update(re.findall(r"[ァ-ヴー]{2,}(?=工場|製鉄所|で|向け)", title))
    return (set(_tokens(title)), set(_tokens(lead)), measures, actions,
            set(re.findall(r"\b20\d{2}\b|20\d{2}年|fy\d{2,4}", title)), places)


def _same(a, b, x, y):
    if any(a.get(k) not in (None, "", []) and b.get(k) not in (None, "", [])
           and a[k] != b[k] for k in _FIELDS):
        return False
    title, lead, qty, actions, years, places = x
    other, body, units, steps, dates, sites = y
    if actions != steps or years != dates or (qty and units and qty != units) or (places and sites and places != sites):
        return False
    owners = bool(set(a["owners"]).intersection(b["owners"]))
    project = len(a.get("projects", ())) == 1 and a["projects"] == b.get("projects")
    amount = bool(qty and qty == units)
    # Cross-language matching requires an identified place and equipment
    # (or contract and parties). Do not assume translated entity identity.
    if actions and ((a.get("contract_id") and b.get("contract_id") and
                     a.get("counterparty") and b.get("counterparty")) or
                    (project and owners and a.get("site") and b.get("site") and
                     a.get("equipment") and b.get("equipment") and amount)):
        return True
    if not lead or not body or not amount or (lead == body and title != other):
        return False
    shared = title & other
    overlap = len(shared) / max(len(title | other), 1)
    # Related projects are suggestions. Require another independent identifier
    # plus matching text or a known stage anchored to the project.
    if project and owners and len(shared) >= 3 and len(lead & body) >= 8:
        return True
    if owners and actions and len(shared) >= 4 and len(lead & body) >= 20:
        return True
    # Short rewrites of the same dispatch, without relying on company coverage.
    return (len(shared) >= 3 and len(lead & body) >= 12 and
            ((overlap >= .24 and len(lead & body) / len(lead | body) >= .35)
             or (len(shared) >= 5 and bool(actions) and bool(places) and places == sites)))


def group_reports(rows):
    """Keep rank order and links. No transitive chaining through ambiguous pairs."""
    groups = defaultdict(list)
    contracts = {}
    output = []
    for r in rows:
        day = r.get("day")
        features = _signals(r)
        match = next((a for a, prior in groups[day] if day and _same(a, r, prior, features)), None)
        if match is None:
            copy = dict(r)
            if day and all(isinstance(r.get(k), str) and r[k] for k in ("contract_id", "counterparty")):
                key = (r["contract_id"], r["counterparty"])
                previous = contracts.get(key)
                if previous and previous["day"] != day:
                    copy["related"] = list(dict.fromkeys([*r.get("related", []), previous["uid"]]))
                contracts[key] = copy
            output.append(copy)
            groups[day].append((copy, features))
        else:
            match["other"] = list(dict.fromkeys([*match.get("other", []), r["uid"], *r.get("other", [])]))
            if r.get("related"):
                match["related"] = list(dict.fromkeys([*match.get("related", []), *r["related"]]))
    return output
