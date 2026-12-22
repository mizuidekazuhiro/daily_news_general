"""Deterministic checks and cross-edition ranking, independent of legacy Notion scores."""

import hashlib
import re
import unicodedata
from collections import defaultdict
from datetime import date
from decimal import Decimal
from difflib import SequenceMatcher
from urllib.parse import parse_qs, urlsplit

from src.nikkei_analysis import (
    ACTION,
    DENIAL,
    DISRUPTION,
    INDUSTRY,
    MONEY,
    PHASES,
    PLAN,
    PRODUCT,
    REGION,
    RESPONSE,
    SAFETY,
    SITE,
    TRADE_EVENT,
    clean,
    editorial_body,
    sentences,
)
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


def classify(title, body, raw):
    lead = title + " " + body[:260]
    patterns = [
        (2, TRADE_EVENT + "|輸出入|貿易摩擦|輸出先|海外流出", "通商措置・越境取引"),
        (
            4,
            MACRO + "|中央銀行|円安|円高|資金調達|借り換え|借換|高金利",
            "金融・経済指標",
        ),
        (
            9,
            "最高裁|高裁|地裁|判決|過失相殺|震度|地震|津波|大雪|避難指示|交通障害|人口減",
            "司法・災害・社会",
        ),
        (8, "外交|国際連合|国連|米大統領|国防総省|首脳会談", "国際関係"),
        (7, "衆院|参院|閣議|日本政府|与党", "国内政治"),
        (3, "車部品|自動車|造船|艦艇|潜水艦|建機|産業機械|インフラ|工場", "製造・建設"),
    ]
    material = re.search(
        STEEL + "|" + METAL + "|工業素材|炭素繊維|製鋼所",
        re.sub(r"[^、。 ]{1,20}(?:名誉会長|元会長|会長|顧問|社長|元社長)", "", lead),
    )
    science = bool(
        re.search("研究|発見|解明|実証", title)
        and re.search("大学|研究|学会|生物", lead)
    )
    if re.search("輸出|海外流出|国外流出", lead) and re.search(
        "農産|農作物|種芋|種苗|果物|野菜|品種", lead
    ):
        return 2, "農産物の輸出・流出", "high", "農業"
    if science and not re.search("投資|量産|実用化|契約|受注|新設|新薬|医療", title):
        return 10, "科学研究", "high", "基礎科学"
    for cat, pattern, why in patterns:
        if re.search(pattern, title) or (
            re.search(pattern, body[:180])
            and (
                raw == 0
                and not material
                or cat == 2
                and re.search("規制|輸出|対象", title)
            )
        ):
            if cat == 3 and material and re.search(STEEL + "|" + METAL, title):
                break
            return cat, why, "high", ""
    if raw == 0 and not material:
        return (
            next((i for i, cue in enumerate(CUES[1:], 1) if re.search(cue, title)), 10),
            "素材の積極根拠なし",
            "limited",
            "",
        )
    if (
        raw == 7
        and re.search("米国|外国|大統領|英国|中国|韓国", title)
        and not re.search("日本|衆院|参院", title)
    ):
        return 8, "外国政治", "high", ""
    return raw, "原分類を保持", "uncertain", ""


def business_signals(title, body):
    if not body:
        return []
    t = unicodedata.normalize("NFKC", title + "。" + body)
    signals = []

    def match(p):
        return re.search(p, t)

    if (
        match(INDUSTRY)
        and match(REGION + "|" + SITE)
        and match(ACTION)
        and (
            match(
                MONEY
                + "|建造|移管|供給を自動化|能力増強|工場.{0,12}(?:新設|増設|拡張|閉鎖)|新工場|現地生産|生産拠点|調達先|増産|減産|製鉄所.{0,12}(?:着工|稼働)"
            )
            and not re.search("名誉会長|寄稿|私見", title)
        )
    ):
        signals.append("生産・調達の具体的変更")
    if match(TRADE_EVENT) and match(
        INDUSTRY + "|対象|指定|リスト|輸出先|規制品|適用|社内調査|品目"
    ):
        signals.append("通商措置の適用先")
    if match("金利|返済|融資|金貸|利上げ") and match(
        "借換|借り換え|与信|資金繰り|利払い|返済負担|不動産融資"
    ):
        signals.append("与信・借換条件")
    if match(DISRUPTION) and match(
        "今日|きょう|あす|明日|本日|警戒|恐れ|おそれ|発生|運休中|当面|見合わせ"
    ):
        signals.append("物流への影響")
    if (
        match("ガス|LNG|資源|資本|対米投資|開発事業")
        and match("要求|要請|交渉|契約|合意")
        and match(DENIAL)
    ):
        signals.append("投資交渉と反対当事者")
    return signals


def quantities(text):
    units = {"千": 3, "万": 4, "億": 8, "兆": 12, "": 0}
    values = set()
    for number, scale, unit in re.findall(
        r"(\d+(?:\.\d+)?)(兆|億|万|千)?(米ドル|ドル|ユーロ|円|元|ルピー|ポンド|トン|台|社|基|%|隻|人|件|倍|ポイント|MW)",
        clean(text),
    ):
        number = Decimal(number).scaleb(units[scale]).normalize()
        values.add(format(number, "f") + unit.removeprefix("米"))
    return values


def revision(a):
    body = editorial_body(a.get("body", ""))
    text = unicodedata.normalize("NFKC", a["title"] + "。" + body)
    normalized = re.sub(
        r"\d{4}年|\d{1,2}月|\d{1,2}日|[,\s、。「」]",
        "",
        unicodedata.normalize("NFKC", body),
    )
    figures = sorted(quantities(text))
    return dict(
        hash=hashlib.sha256(normalized.encode()).hexdigest() if body else None,
        amounts=figures[:40],
        conditions=sorted(set(re.findall(DENIAL + "|" + PLAN, text)))[:12],
        sites=sorted(set(re.findall(SITE, text)))[:8],
        products=sorted(set(re.findall(PRODUCT, text)))[:8],
        phases=[
            i
            for i, p in enumerate(PHASES)
            if any(
                not re.search(DENIAL + "|" + PLAN, line) or i in (0, 1, 7)
                for line in re.split("[。\\n]", text)
                if re.search(p, line)
            )
        ],
        actor=a.get("actor", "")[:60],
        stage=a.get("stage", ""),
        event=a.get("event", "")[:80],
    )


def features(a):
    title = a["title"]
    body = editorial_body(a["body"])
    ai = a.get("evaluation", {})
    raw = ai.get(
        "category", next((i for i, c in enumerate(CUES) if re.search(c, title)), 10)
    )
    cat, reason, confidence, kind = classify(title, body, raw)
    signals = business_signals(title, body)
    safety = bool(re.search(SAFETY, title + " " + body[:300]))
    a.update(
        category=CATEGORIES[cat],
        label=CATEGORIES[cat].split("・")[0],
        classification=dict(
            original=raw, selected=cat, reason=reason, confidence=confidence, kind=kind
        ),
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
        direct=signals,
        safety=safety,
        discovery_only=bool(
            kind == "基礎科学" or re.search("基礎用語|用語解説", title)
        ),
        major=bool(signals or safety or re.search(MAJOR, title + " " + body)),
        decision="索引",
        selection="比較後に枠外" if ai else "未評価",
        delta="",
        comparison="前報なし",
        prior_exposure=None,
    )
    a["revision"] = revision(a)
    if not body:
        a["selection"] = "本文未取得"


def change(a, b):
    old = b.get("revision") or (
        revision(b) if b.get("body") and not b.get("mutable") else {}
    )
    cur = a["revision"]
    if not cur["hash"]:
        return "UNVERIFIED", "今回本文なし"
    if old.get("hash") and cur["hash"] == old["hash"]:
        return "DUPLICATE", "本文一致"
    for _, _, line in sentences(a["body"]):
        if len(line) > 210:
            continue
        for i, pattern in enumerate(PHASES):
            if i not in cur["phases"] or not re.search(pattern, line):
                continue
            if not old.get("hash") or i in old["phases"]:
                continue
            if i not in (0, 1, 7) and re.search(DENIAL + "|" + PLAN, line):
                continue
            if i == 1 and not re.search("撤回|否定|中止|延期|白紙|事実無根|見送", line):
                continue
            return "UPDATE", line
        nums = quantities(line)
        if (
            old.get("hash")
            and nums - set(old["amounts"])
            and (
                set(old["amounts"]) - set(cur["amounts"])
                or re.search(
                    "修正|変更|引き上げ|引き下げ|拡大|縮小|追加|増額|減額", line
                )
            )
        ):
            return "UPDATE", line
    return (
        ("DUPLICATE", "新事実なし")
        if old.get("hash")
        else ("UNVERIFIED", "前報本文を確定できず")
    )


def different_targets(a, b):
    for kind, pattern in (("products", PRODUCT), ("sites", SITE)):
        x, y = [
            set((r.get("revision") or {}).get(kind, []))
            or set(re.findall(pattern, r["title"]))
            for r in (a, b)
        ]
        if x and y and x.isdisjoint(y):
            return True
    return False


def same_project(a, b):
    actor = a.get("actor", "")
    if (
        not actor
        or actor != b.get("actor")
        or actor not in a["title"]
        or actor not in b["title"]
    ):
        return False
    if a.get("region") and b.get("region") and a["region"] != b["region"]:
        return False
    return any(
        set(re.findall(p, a["title"])) & set(re.findall(p, b["title"]))
        for p in (SITE, PRODUCT)
    )


def response_to(a, b):
    # A different article may report the affected party's reaction.
    if 0 not in a["revision"]["phases"]:
        return False
    if not re.search(TRADE_EVENT, b["title"]) or not re.search(TRADE_EVENT, a["title"]):
        return False
    names = re.findall(
        r"[ァ-ヴー]{3,}|[A-Z]{3,}|[一-龥]{2,8}(?:工業|商事|製作所|製鋼|電機|銀行)",
        a["title"] + " " + a["actor"],
    )
    return any(
        x in b["title"]
        and x not in ("リスト", "メーカー", "グループ", "データセンター")
        for x in names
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
        exact = {
            i
            for i in self.by_id[key]
            if (self.items[i]["date"], self.items[i]["edition"] == "evening")
            < (a["date"], a["edition"] == "evening")
            and (
                date.fromisoformat(a["date"])
                - date.fromisoformat(self.items[i]["date"])
            ).days
            <= 9
        }
        if exact:
            # An exact predecessor outranks semantic matches, even when its old body is gone.
            candidates = exact
        elif 0 in a["revision"]["phases"]:
            candidates.update(i for i, b in enumerate(self.items) if response_to(a, b))
        for i in candidates:
            if (
                date.fromisoformat(a["date"])
                - date.fromisoformat(self.items[i]["date"])
            ).days > 9:
                continue
            b = self.items[i]
            if (b["date"], b["edition"] == "evening") >= (
                a["date"],
                a["edition"] == "evening",
            ):
                continue
            if i in self.by_id[key]:
                status, delta = change(a, b)
                hits.append(
                    (3, b["date"], b["edition"] == "evening", 1, i, status, delta)
                )
                continue
            if different_targets(a, b):
                continue
            if response_to(a, b) or same_project(a, b):
                line = next(
                    (
                        line
                        for _, _, line in sentences(a["body"])
                        if re.search(RESPONSE, line) and len(line) <= 210
                    ),
                    "",
                )
                if not line:
                    status, delta = change(a, b)
                    if status in ("UPDATE", "DUPLICATE"):
                        hits.append(
                            (
                                2,
                                b["date"],
                                b["edition"] == "evening",
                                1,
                                i,
                                status,
                                delta,
                            )
                        )
                    continue
                if not re.search(RESPONSE, b["title"]) and 0 not in (
                    b.get("revision") or {}
                ).get("phases", []):
                    hits.append(
                        (2, b["date"], b["edition"] == "evening", 1, i, "UPDATE", line)
                    )
                continue
            if (
                a["actor"]
                and b.get("actor")
                and a["actor"] != b["actor"]
                and a["actor"] in t
                and b["actor"] in b["title"]
            ):
                continue
            if distinct(a, b):
                continue
            u = b["title"]
            common = len(words & self.tokens[i])
            actor = len(a["actor"]) >= 2 and a["actor"] in u
            if common < 3 and not actor:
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
            score = ratio + sim + overlap + 0.22 * actor + 0.09 * region + 0.14 * event
            series = re.compile(r"[（(](\d+)[）)]")
            if (
                series.search(t)
                and series.search(u)
                and series.findall(t) != series.findall(u)
            ):
                continue
            if (
                re.search("純利益|連結決算|業績予想|売上高", t)
                and norm(t)[:4] != norm(u)[:4]
                and not actor
            ):
                continue
            if (
                re.search("TOB|REIT|買収|合併", t)
                and "、" in t
                and "、" in u
                and not grams(t.split("、", 1)[1][:6]) & grams(u.split("、", 1)[1][:6])
                and ratio < 0.65
            ):
                continue
            if "の動静" in t or (
                "、" in t
                and "、" in u
                and not (grams(t.split("、")[0]) & grams(u.split("、")[0]))
                and re.search("純利益|顧客情報|売上高|決算|不正アクセス", t)
            ):
                continue
            if not (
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
            status, delta = change(a, b)
            if status != "UPDATE" and ratio < 0.92 and overlap < 0.85:
                status, delta = "FOLLOW-UP", "追加の背景"
            hits.append(
                (1, b["date"], b["edition"] == "evening", score, i, status, delta)
            )
        if hits:
            best = sorted(hits, reverse=True)[:3]
            a["past"] = [self.items[h[4]] for h in best]
            _, _, _, _, _, a["status"], detail = best[0]
            a["prior_exposure"] = a["past"][0].get("exposure", "unknown")
            if a["status"] == "UPDATE":
                a["delta"] = detail
                a["comparison"] = "本文の変化"
                if re.search(RESPONSE, detail):
                    a["direct"].append("当事者の対応")
                    a["major"] = True
            else:
                a["comparison"] = detail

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
    if distinct(a, b) or different_targets(a, b):
        return False
    for k in ("sites", "products", "amounts"):
        x, y = a["revision"][k], b["revision"][k]
        if x and y and x != y:
            return False
    if (
        "、" in a["title"]
        and "、" in b["title"]
        and a["title"].split("、")[0] != b["title"].split("、")[0]
    ):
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
        if a["status"] in ("DUPLICATE", "UNVERIFIED"):
            a["selection"] = a["comparison"] + (
                "（前報は索引）" if a["prior_exposure"] == "index" else ""
            )
            if a["safety"]:
                a["selection"] += "・安全上の再注意"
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
            bool(a["direct"] or a["safety"]),
            a["score"]
            - penalty
            + (6 if not morning and a["status"] == "UPDATE" else 0),
            a["urgent"],
        )

    while len(top) < (13 if morning else 6):
        options = [
            a
            for a in pool
            if not a["discovery_only"]
            and (a["score"] >= 58 or a["points"][0] >= 22 or a["direct"] or a["safety"])
        ]
        if not options:
            break
        a = max(options, key=utility)
        pool.remove(a)
        top.append(a)
    return top, pool
