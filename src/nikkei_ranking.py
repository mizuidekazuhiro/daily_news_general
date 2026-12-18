"""Deterministic checks and cross-edition ranking, independent of legacy Notion scores."""

import re
import unicodedata
from collections import defaultdict
from difflib import SequenceMatcher
from urllib.parse import parse_qs, urlsplit

from src.nikkei_editor import CATEGORIES, LIMITS

STEEL = r"製鉄所|製鋼|高炉|電炉|鉄鋼|日本製鉄|神戸製鋼|JFE|鋼材|形鋼|棒鋼|鋼矢板|鋼管|厚板|薄板|鉄鉱石|原料炭|鉄スクラップ|グリーンスチール|\b(?:DRI|HBI)\b"
TRADE = r"関税|輸出(?:管理|規制|停止|制限)|貿易(?:摩擦|交渉)|EPA|FTA|通商|セーフガード|反ダンピング|相殺関税|CBAM|\b(?:AD|CVD|SG)\b"
METAL = r"アルミ|非鉄|銅(?:価|現物|鉱|地金|精鉱)|ニッケル|リチウム|レアアース|亜鉛"
DEAL = r"出資|事業統合|統合契約|合併|買収|合弁|資本提携|子会社化|TOB|M&A|\bJV\b"
ENERGY = r"LNG|天然ガス|発電|原油|電力|エネルギー|油田|原発"
TECH = r"半導体|データセンター|生成AI|人工知能|AIエージェント"
MACRO = r"貿易(?:収支|赤字|黒字|統計)|GDP|物価指数|機械受注|雇用統計|政策金利|利上げ|利下げ|為替|日銀|FRB|国債|円相場"
CAPITAL = r"機械受注|設備ストック|民間設備投資"
CUES = [
    STEEL + "|" + METAL,
    ENERGY,
    TRADE,
    r"建設|インフラ|造船|自動車|土木|物流|海運|産業機械|工場|防災",
    MACRO + "|" + CAPITAL,
    DEAL + r"|商社|社長|決算",
    TECH,
    r"首相|政権|閣議|衆院|参院|与党",
    r"停戦|首脳|紛争|国連|戦争|大統領",
    r"法律|判決|災害|震災|感染|医療|承認|死亡|逮捕|事件",
]
STEPS = r"延期|撤回|中止|停止|合意|締結|発表|決定|稼働|閉鎖|成立|否決|引き上げ|引き下げ|承認|発効|再開"
FIGURE = r"\d+(?:[.,]\d+)*(?:兆|億|万|千)?(?:円|人|基|台|社|件|%|ドル|トン|月|日|年|倍|ポイント)"
REPORT = r"報道|と報じ|と伝え|観測記事"
REGIONS = (
    r"日本|米国|中国|インド|欧州|中東|メキシコ|ブラジル|カナダ|ASEAN|国内|東南アジア"
)


def norm(t):
    return re.sub(r"[\s「」、。・【】]", "", unicodedata.normalize("NFKC", t).lower())


def grams(text):
    v = norm(text)
    return {v[i : i + 3] for i in range(len(v) - 2)}


def ident(url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.netloc not in (
        "www.nikkei.com",
        "nikkei.com",
    ):
        raise ValueError("bad_source")
    m = re.search(r"/article/([A-Z0-9]{8,})/?$", parsed.path)
    ng = parse_qs(parsed.query).get("ng", [""])[0]
    if m and ng and ng != m[1]:
        raise ValueError("id_disagreement")
    value = m[1] if m else ng
    if not re.fullmatch("[A-Z0-9]{8,}", value):
        raise ValueError("bad_id")
    return value


def check(items):
    if not items:
        raise ValueError("empty_issue")
    ids, pages, titles = set(), set(), set()
    for a in items:
        pid = a["page_id"].replace("-", "").lower()
        key = ident(a["url"])
        notion = urlsplit(a["notion_url"])
        title = a["title"].strip()
        if (
            not re.fullmatch("[a-f0-9]{32}", pid)
            or notion.scheme != "https"
            or notion.netloc
            not in ("www.notion.so", "notion.so", "app.notion.com", "www.notion.com")
            or not notion.path.rstrip("/").replace("-", "").lower().endswith(pid)
            or not title
            or key in ids
            or pid in pages
            or title in titles
        ):
            raise ValueError("invalid_article_mapping")
        ids.add(key)
        pages.add(pid)
        titles.add(title)


MAJOR = r"政策金利|利上げ|利下げ|法案|法改正|規制強化|供給制約|不足|停止|禁止|上限撤廃|制裁|関税|大規模|兆円|新市場|世界初|新設|統合|買収|侵攻|停戦|震災|緊急事態"


def features(a):
    t = a["title"]
    lead = t + " " + a["body"][:150]
    ai = a.get("evaluation", {})
    category = ai.get(
        "category", next((i for i, c in enumerate(CUES) if re.search(c, t)), 10)
    )
    if (
        category == 0
        and not re.search(STEEL + "|" + METAL, lead)
        and re.search("AI|機械受注|設備投資", t)
    ):
        category = 4 if re.search("株|機械受注|投資", t) else 6
    a.update(
        category=CATEGORIES[category],
        label=CATEGORIES[category].split("・")[0],
        points=ai["points"].copy() if ai else None,
        urgent=ai.get("urgent", False),
        stage=ai.get("stage", "未判定"),
        region=ai.get("region", ""),
        actor=ai.get("actor", ""),
        event=ai.get("event", ""),
        reason=ai.get("why", "未評価"),
        status="NEW",
        past=[],
        group=[],
        decision="索引",
        major=bool(re.search(MAJOR, lead)),
        selection="比較後に枠外" if ai else "未評価",
    )
    if not a["body"]:
        a["selection"] = "本文未取得"


class History:
    def __init__(self, items):
        self.items = items
        self.by_id = defaultdict(set)
        self.index = defaultdict(set)
        self.tokens = []
        for i, row in enumerate(items):
            self.by_id[ident(row["url"])].add(i)
            tokens = grams(row["title"])
            self.tokens.append(tokens)
            for word in tokens:
                self.index[word].add(i)

    def compare(self, a):
        key = ident(a["url"])
        t = a["title"]
        words = grams(t)
        related = grams(a["actor"] + a["event"]) | words
        candidates = set(self.by_id[key])
        for token in related:
            candidates.update(self.index[token])
        hits = []
        for i in candidates:
            b = self.items[i]
            if (b["date"], b["edition"] == "evening") >= (
                a["date"],
                a["edition"] == "evening",
            ):
                continue
            if i not in self.by_id[key] and distinct(a, b):
                continue
            u = b["title"]
            common = len(words & self.tokens[i])
            same = i in self.by_id[key]
            actor = len(a["actor"]) >= 2 and a["actor"] in u
            if not same and common < 3 and not actor:
                continue
            ratio = SequenceMatcher(None, norm(t), norm(u)).ratio()
            x, y = grams(a["body"][:900]), grams(b["body"][:900])
            overlap = len(x & y) / max(1, min(len(x), len(y)))
            region = bool(set(re.findall(REGIONS, t)) & set(re.findall(REGIONS, u)))
            event = bool(
                set(re.findall(STEPS + "|" + DEAL, t))
                & set(re.findall(STEPS + "|" + DEAL, u))
            )
            sim = common / max(1, min(len(words), len(self.tokens[i])))
            score = (
                2 * same
                + ratio
                + sim
                + overlap
                + 0.22 * actor
                + 0.09 * region
                + 0.14 * event
            )
            series = re.compile(r"[（(](\d+)[）)]")
            if (
                not same
                and series.search(t)
                and series.search(u)
                and series.findall(t) != series.findall(u)
            ):
                continue
            if not same and (
                re.search("純利益|連結決算|業績予想|売上高", t)
                and norm(t)[:4] != norm(u)[:4]
                and not actor
            ):
                continue
            if (
                not same
                and re.search("TOB|REIT|買収|合併", t)
                and "、" in t
                and "、" in u
                and not grams(t.split("、", 1)[1][:6]) & grams(u.split("、", 1)[1][:6])
                and ratio < 0.65
            ):
                continue
            if not same and (
                "の動静" in t
                or (
                    "、" in t
                    and "、" in u
                    and not (grams(t.split("、")[0]) & grams(u.split("、")[0]))
                    and re.search("純利益|顧客情報|売上高|決算|不正アクセス", t)
                )
            ):
                continue
            if not same and not (
                overlap > 0.65
                or ratio > 0.86
                or (
                    score > 0.96
                    and common >= 4
                    and (
                        (overlap > 0.30 and (common >= 8 or not actor or event))
                        or (
                            common >= 6
                            and re.search("円相場|円下落|円上昇|GDP", t)
                            and overlap > 0.12
                        )
                    )
                )
            ):
                continue
            now = norm(t + a["body"])
            old = norm(u + b["body"])
            changes = set(re.findall(FIGURE + "|" + STEPS, now)) - set(
                re.findall(FIGURE + "|" + STEPS, old)
            )
            if changes and (b["body"] or not a["body"]) and now != old:
                status = "UPDATE"
            elif (same or ratio > 0.92 or overlap > 0.85) and (
                (not x and not y) or overlap > 0.72
            ):
                status = "DUPLICATE"
            else:
                status = "FOLLOW-UP"
            hits.append((score, b["date"], i, status))
        if hits:
            best = sorted(hits, reverse=True)[:3]
            a["past"] = [self.items[h[2]] for h in best]
            a["status"] = best[0][3]

            if a["points"] is not None:
                if a["status"] == "UPDATE":
                    a["points"][3] = min(15, a["points"][3] + 2)
                elif a["status"] == "FOLLOW-UP":
                    a["points"][3] = min(7, a["points"][3])
                else:
                    a["points"][3] = 0
            a["reason"] += "、既報比較 " + a["status"]


def distinct(a, b):
    for pattern in (
        FIGURE,
        STEPS + "|着工|発注|計画|協議|検討",
        REGIONS,
        r"[一-龥カ-ン]{2,6}(?:工場|製鉄所|支店|事業所)|棒鋼|薄板|厚板|鋼管|鋼板|電炉|高炉|半導体|電池",
    ):
        x, y = [
            set(re.findall(pattern, unicodedata.normalize("NFKC", s["title"])))
            for s in (a, b)
        ]
        if x and y and x != y:
            return True
    return False


def same_event(a, b):
    if distinct(a, b):
        return False
    if any(a[k] and b[k] and a[k] != b[k] for k in ("actor", "region", "stage")):
        return False
    if a["event"] and b["event"] and a["event"] != b["event"]:
        return False
    x, y = [grams(r["body"][:650]) for r in (a, b)]
    similar = len(x & y) / max(1, min(len(x), len(y)))
    return (
        similar > 0.78
        and len(x & y) > 12
        or SequenceMatcher(None, norm(a["title"]), norm(b["title"])).ratio() > 0.8
        and similar > 0.35
        or bool(
            a["actor"]
            and a["actor"] == b["actor"]
            and len(a["event"]) >= 4
            and a["event"] == b["event"]
            and similar > 0.2
        )
    )


def rank(items, history, edition):
    check(items)
    for a in items:
        features(a)
        history.compare(a)
        p = a["points"]
        if p is not None and (
            len(p) != 6 or not all(0 <= x <= m for x, m in zip(p, LIMITS))
        ):
            raise ValueError("score")
        a["score"] = sum(p) if p is not None else None
    ranked = sorted(
        items,
        key=lambda a: (
            a["score"] is None,
            -(a["score"] or 0),
            not a["urgent"],
            a["title"],
        ),
    )
    pool = []
    for i, a in enumerate(ranked, 1):
        a["rank"] = i
        if a["status"] == "DUPLICATE":
            a["selection"] = "既報と実質同一"
            continue
        if a["points"] is None:
            continue
        parent = next((b for b in pool if same_event(a, b)), None)
        if parent:
            parent["group"].append(a)
            a["selection"] = "同一事象を統合 " + parent["title"]
        else:
            pool.append(a)
    top = []
    morning = edition == "morning"

    def utility(a):
        penalty = (
            0
            if a["score"] >= 85
            else sum(
                5 * (b["category"] == a["category"])
                + 2 * bool(a["region"] and a["region"] == b["region"])
                for b in top
            )
        )
        return (
            a["score"]
            - penalty
            + (6 if not morning and a["status"] == "UPDATE" else 0),
            a["urgent"],
        )

    while len(top) < (13 if morning else 6):
        options = [a for a in pool if a["score"] >= 58 or a["points"][0] >= 22]
        if not options:
            break
        a = max(options, key=utility)
        pool.remove(a)
        top.append(a)
    return top, pool
