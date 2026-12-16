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


def features(a):
    t = a["title"]
    lead = t + " " + a["body"][:150]
    has = lambda pattern: bool(re.search(pattern, t, re.IGNORECASE))
    steel = has(STEEL)
    metal = has(METAL)
    trade = has(TRADE)
    deal = has(DEAL)
    core = (
        steel
        or metal
        or trade
        or (deal and has(ENERGY + "|海外投資|商社|資源|インフラ"))
    )
    sector = has(ENERGY + "|" + TECH + "|" + MACRO + "|" + CUES[3])
    active = has(
        STEPS
        + "|"
        + DEAL
        + "|新設|休止|輸出|急騰|急落|増強|投資|供給|集荷|不足|価格|需給|共同宣言|大筋合意|連携|新規制"
    )
    category = next((i for i, c in enumerate(CUES) if has(c)), 10)
    event = next((x for x in re.findall(STEPS + "|" + DEAL, t)), "")
    points = [
        26 if core else 18 if sector or deal else 6,
        19 if trade or has(MACRO) else 14 if core or sector or deal else 6,
        13 if active or has(MACRO) else 6,
        12 if core else 8 if sector or deal else 3,
        7 if event else 4,
    ]
    tags = []
    ai = a.get("evaluation")
    if ai:
        category = ai["category"]
        points = ai["points"].copy()
        if not core:
            points[0] = min(points[0], 22 if sector or deal else 18)
        if (
            ai["stage"] == "見解"
            and not core
            and not has(DEAL + "|決定|発表|新設|価格改定")
            or has("とは |とは　|からみた|を読む")
        ):
            points[0] = min(points[0], 15)
            points[2] = min(points[2], 7)
            points[4] = min(points[4], 4)
            tags.append("論評の新規性を制限")
    if core and active:
        points[0] = max(26, points[0])
        points[3] = max(12, points[3])
        tags.append("素材・通商・海外投資の具体案件")
    if has("とは |とは　"):
        points[1] = min(points[1], 15)
    if has("検討|計画|構想|協議中") and not has("合意|決定|延期"):
        points[2] = min(points[2], 14)
        points[4] = min(points[4], 6)
        points[1] = min(points[1], 19)
    if deal and not core:
        points[1] = min(points[1], 17)
        points[2] = min(points[2], 15)
        points[4] = min(points[4], 7)
    if steel and active:
        points[0] = 30
        points[3] = 15
        tags.append("鉄鋼商流の判断に直結")
    if trade and active:
        points[1] = max(points[1], 19)
    if has(MACRO) and re.search(r"統計|発表|速報", lead):
        points[1] = max(points[1], 18)
        points[2] = max(points[2], 13)
        tags.append("公表指標")
    if category == 0 and not metal and not steel and has(TECH):
        category = 6
    if metal and not has("鉄スクラップ|鉄鉱石"):
        category = 0
    if has(CAPITAL) and not steel:
        category = 4
    if not a["body"]:
        tags.append("本文未取得")
    label = (ai or {}).get("label") or CATEGORIES[category].split("・")[0]
    if metal and not steel:
        label = "非鉄"
    if has(CAPITAL) and not steel:
        label = "経済"
    # A semantic label and the headline take precedence over a contradictory numeric class.
    if re.search("水産|農業|食用油|植物油|青果|鶏卵|酒類|食品小売", label):
        category = 4 if has("価格|相場|高騰|下落|市況") or "市況" in label else 10
    elif re.search(
        "交通安全|航空事故|医療教育|就活|交通事故|労働制度|不正会計|個人情報", label
    ):
        category = 9
    elif re.search("契約更改|FA移籍|スポーツ|大相撲|サッカー|演劇|芸能", label):
        category = 10
    elif re.search("設備価格|電子部品", label) and not steel:
        category = 3
    elif re.search("社債|金融|為替|市場論考", label) and not deal:
        category = 4
    if has(REPORT):
        stage = "観測報道"
    elif has("延期|撤回") and "発表" in lead:
        stage = "正式発表"
    elif has("検討|協議中"):
        stage = "検討"
    else:
        stage = (ai or {}).get("stage", "未判定")
        if stage == "観測報道" and not re.search(REPORT, lead):
            stage = "市況" if has("価格|現物|相場") else "記事"
    region = (ai or {}).get("region") or "・".join(
        dict.fromkeys(re.findall(REGIONS, lead))
    )
    a.update(
        category=CATEGORIES[category],
        label=label,
        points=points,
        stage=stage,
        region=region,
        reason="、".join(filter(None, [(ai or {}).get("why", "").rstrip("。"), *tags]))
        or "見出しの分野・事象から暫定評価",
        actor=(ai or {}).get("actor", ""),
        event=(ai or {}).get("event", event),
        theme="国内設備投資"
        if has(CAPITAL) and not steel and not has("米国|中国|海外|欧州")
        else "",
        status="NEW",
        past=[],
        group=[],
        decision="索引",
        selection="追加情報が限られる",
    )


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
                not x or not y or overlap > 0.72
            ):
                status = "DUPLICATE"
            else:
                status = "FOLLOW-UP"
            hits.append((score, b["date"], i, status))
        if hits:
            best = sorted(hits, reverse=True)[:3]
            a["past"] = [self.items[h[2]] for h in best]
            a["status"] = best[0][3]
            if a["status"] == "UPDATE":
                a["points"][2] = min(20, a["points"][2] + 3)
            elif a["status"] == "FOLLOW-UP":
                a["points"][2] = min(7, a["points"][2])
            else:
                a["points"][2] = 0
            a["reason"] += "、既報比較 " + a["status"]


def same_event(a, b):
    if a["theme"] and a["theme"] == b["theme"]:
        return True
    t, u = a["title"], b["title"]
    common = len(grams(t) & grams(u))
    if common < 3 and not (a["actor"] and a["actor"] == b["actor"]):
        return False
    x, y = grams(a["body"][:500]), grams(b["body"][:500])
    return (
        SequenceMatcher(None, norm(t), norm(u)).ratio() > 0.72
        or len(x & y) / max(1, min(len(x), len(y))) > 0.61
        or (
            a["actor"]
            and a["actor"] == b["actor"]
            and len(grams(a["event"]) & grams(b["event"])) >= 4
        )
    )


def rank(items, history, edition):
    check(items)
    for a in items:
        features(a)
        history.compare(a)
        a["score"] = sum(a["points"])
        if not all(0 <= p <= m for p, m in zip(a["points"], LIMITS)):
            raise ValueError("score")
    ranked = sorted(items, key=lambda x: (-x["score"], x["title"]))
    pool = []
    for i, a in enumerate(ranked, 1):
        a["rank"] = i
        if a["status"] == "DUPLICATE":
            a["selection"] = "既報と実質同一"
            continue
        parent = next((b for b in pool if same_event(a, b)), None)
        if parent:
            parent["group"].append(a)
            a["selection"] = "同一論点を統合 " + parent["title"]
        else:
            pool.append(a)
    top = []
    morning = edition == "morning"
    while len(top) < (8 if morning else 5):

        def utility(a):
            penalty = (
                0
                if a["score"] >= 85
                else sum(
                    7 * (b["category"] == a["category"])
                    + 2 * bool(a["region"] and a["region"] == b["region"])
                    for b in top
                )
            )
            return (
                a["score"]
                - penalty
                + 6 * (a["points"][1] >= 23)
                + 4 * (a["status"] == "UPDATE")
                + 4 * (a["stage"] == "統計")
                + 9 * (a["points"][0] == 30 and bool(re.search(STEEL, a["title"])))
            )

        candidates = [a for a in pool if a["score"] >= 61 or a["points"][1] >= 23]
        if not candidates:
            break
        a = max(candidates, key=utility)
        a.update(
            decision="TOP",
            selection="広域・社会的影響"
            if a["points"][1] >= 23
            else "重要度と分野・地域の追加価値",
        )
        pool.remove(a)
        top.append(a)
    other = []
    for a in pool:
        if not a["body"]:
            a["selection"] = "本文未取得"
        elif a["score"] >= 43 and len(other) < (18 if morning else 10):
            other.append(a)
            a.update(decision="OTHER", selection="主要テーマを補完する独立した情報")
        else:
            a["selection"] = (
                "他テーマとの比較で掲載枠外"
                if a["score"] >= 43
                else "影響・新規性の合計が補足基準未満"
            )
    for a in top + other:
        for b in a["group"]:
            b["decision"] = a["decision"] + "統合"
    return top, other
