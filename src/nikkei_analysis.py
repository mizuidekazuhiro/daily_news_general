"""Source checks shared by short facts, headlines and edition analysis."""

import re
import unicodedata

BAD = re.compile(
    r"今後の動向が注目|引き続き注視|影響が懸念される|今後の展開が焦点|重要な課題となる|需要を下支えする可能性|[◆■●]|(?:^|\n)[#*>-]|\*\*|https?:|\.{3}|…|\]\(|[\x00-\x1f]"
)

NUMBER = re.compile(
    r"(?:[+-]|マイナス)?\d+(?:\.\d+)?(?:兆|億|万|千)?(?:米ドル|ドル|ユーロ|ルピー|ポンド|元|円|人|社|基|台|件|隻|%|トン|月|日|年|倍|ポイント|カ月|時間|分|戸|キロ|GW|MW)?"
)


def clean(s):
    return unicodedata.normalize("NFKC", s).replace(",", "").strip()


ENTITY = r"[ァ-ヴー一-龥]{2,12}(?:商事|銀行|製作所|電機|工業|製鉄|精機|産業|自動車|重工|証券|HD|氏|社長|大臣)"
BASIS = r"前年同期比|前年同月比|前年比|前期比|前月比|実質|名目|年産|月産|市場予想|季節調整|以上|以下|未満|超え|上限|下限"


def sentence_supported(t, s):
    # Prevent moving a true number between actors, time bases or units.
    source = re.split(r"[。！？\n]", s)
    for sentence in re.split(r"[。！？\n]", t):
        if not sentence or sentence in source:
            continue
        if re.search(
            r"合意した|決定した|稼働した|発注した|着工した|契約した|成立した|実行した|締結した|施行した|開始した",
            sentence,
        ):
            if not any(
                sentence in x
                and not re.search(DENIAL + "|" + PLAN + "|と主張|と報じ", x)
                for x in source
            ):
                return False
        names = set(re.findall(ENTITY, sentence)) | set(
            re.findall(r"[A-Z][A-Za-z0-9.-]{1,}|[ァ-ヴー]{3,}(?=は|が)", sentence)
        )
        if any(name not in s for name in names):
            return False
        for value in NUMBER.findall(sentence):
            matching = [x for x in source if value in NUMBER.findall(x)]
            if not matching:
                return False
            qualifiers = set(re.findall(BASIS, sentence))
            if not any(
                qualifiers <= set(re.findall(BASIS, x))
                and set(re.findall("以上|以下|未満|超え|上限|下限", sentence))
                == set(re.findall("以上|以下|未満|超え|上限|下限", x))
                and all(name in x for name in names)
                and all(
                    not re.search(p, x) or re.search(p, sentence)
                    for p in (DENIAL, PLAN + "|なら|場合")
                )
                for x in matching
            ):
                return False
    return True


def supported(text, source):
    if not isinstance(text, str) or BAD.search(text) or len(text) > 550:
        return False
    t, s = clean(text), clean(source)
    if not t or re.search(r"[、をのとがはにへでやも]$", t):
        return False
    if (
        re.search(
            r"(?:法案が成立|法案は成立|融資を実行|融資が成立|稼働を開始|契約を締結|工事を発注|着工した)",
            t,
        )
        and t not in s
    ):
        return False
    if not set(NUMBER.findall(t)) <= set(NUMBER.findall(s)) or not sentence_supported(
        t, s
    ):
        return False
    for pattern in [
        r"[A-Z][A-Za-z0-9.-]{1,}",
        r"[ァ-ヴー一-龥]{2,10}(?:商事|銀行|製作所|電機|工業|製鉄|HD|氏|社長|首相|大臣)",
        r"(?:年産|月産|前月比|前年同月比|実質|名目|季節調整|市場予想|市場の総意|着工|発注|稼働|施行|成立|可決|締結|合意|決定|実行済み)",
    ]:
        if any(x not in s for x in re.findall(pattern, t)):
            return False
    if (
        re.search("協議|検討|浮上|計画|署名すれば|見送り|未定|否定|ていない", s[:240])
        and re.search(
            "決定した|実行した|締結した|成立した|施行した|合意した|融資した", t
        )
        and t not in s
    ):
        return False
    if (
        re.search("見方|見通し|予測|予想|氏", s[:100])
        and re.search("市場の総意|市場予想|コンセンサス", t)
        and t not in s
    ):
        return False
    return not (
        re.search("見送|否定|ていない|せず|撤回", s[:110])
        and not re.search("見送|否定|ていない|せず|撤回", t)
    )


def safe(a, text):
    source = a["title"] + "\n" + editorial_body(a["body"])
    if not supported(text, source) or LEADING_NOTICE.match(text):
        return ""
    if re.search(DENIAL, source) and not re.search(DENIAL, text):
        # Don't turn a disputed claim into an unqualified headline or summary.
        if re.search("合意|決定|契約|実行|締結|発注|着工|稼働|投資", text):
            return ""
    for hint, required in [
        (r"協議|検討|構想|浮上", "協議|検討|構想|浮上|案"),
        ("法案", "法案|案|署名"),
        ("見通し|氏|との見方", "見通し|氏|予想|見方|社長|予測|語|委員|述べ|会長|見込"),
        ("報道", "報じ|報道|伝え"),
    ]:
        if re.search(hint, a["title"]) and not re.search(required, text):
            return ""
    if a["stage"] == "見解" and not re.search(
        "氏|社長|見方|会長|述べ|語|予想|見通し|指摘|論じ", text
    ):
        return ""
    if a["stage"] == "検討" and not re.search("検討|協議|計画|案|構想|浮上", text):
        return ""
    if a["stage"] == "観測報道" and not re.search("報じ|報道|伝え", text):
        return ""
    return text.strip()


def fact(a):
    ai = a["evaluation"]
    text = safe(a, ai["fact"])
    if text and clean(text) != clean(a["title"]) and len(text) >= 15:
        return text
    # A complete source sentence may be safer than a failed paraphrase.
    # Skip split leads, quotes and uncertain statements losing their qualifier.
    lead = re.sub(r"^【[^】]+】", "", a["body"].strip()).partition("。")
    if (
        lead[1]
        and 18 <= len(lead[0]) <= 140
        and "「" not in lead[0]
        and "」" not in lead[0]
    ):
        candidate = safe(a, lead[0] + "。")
        if candidate and clean(candidate).strip("。") != clean(a["title"]).strip("。"):
            a["partial"] = "原文の冒頭文"
            return candidate
    return ""


def figures(rows, source):
    out = []
    if not isinstance(rows, list):
        return out
    for f in rows[:2]:
        keys = ("name", "value", "compare", "note")
        if not isinstance(f, dict) or not all(
            supported(f.get(k), source) for k in keys
        ):
            continue
        if (
            not f["name"]
            or not re.search(r"\d", f["value"])
            or f["value"] not in source
        ):
            continue
        if f["compare"] and f["compare"] not in source:
            continue
        if not re.search(
            "円|人|社|基|台|件|%|％|ドル|トン|倍|ポイント|割|バレル|万|億|兆",
            f["value"],
        ):
            continue
        if len(f["compare"]) > 30 or (
            "水準比較" in f["note"]
            and not re.search("前日|前月|前年|市場予想", f["compare"])
        ):
            continue
        field = {k: f[k] for k in keys}
        # Never conflate a flat forecast error with a flat year-on-year change.
        if "予想通り" in field["compare"] and "横ばい" in field["note"]:
            field["note"] = "予想と一致"
        if "市場予" in field["compare"]:
            direction = re.search(r"(?:下回|上回)", field["note"])
            if direction:
                field["note"] = "市場予想を" + direction[0] + "る"
        if field["note"] in {"継続性の確認", "構成比", "予想値"}:
            field["note"] = "予測" if field["note"] == "予想値" else ""
        out.append(field)
    return out


# Offsets always refer to the source (before filtering or normalization).
# A standalone rights notice can precede the first paragraph. Preserve source
# positions when stripping it, and never match quoted discussion in the story.
LEADING_NOTICE = re.compile(
    r"\A\s*企業での記事共有や会議資料への転載・複製、注文印刷などを"
    r"ご希望の方は、リンク先をご覧ください。[ \t　]*(?:\r?\n|$)\s*"
)
TAIL_NOTICE = re.compile(
    r"(?:^|\n)(?:朝夕刊や電子版ではお伝えしきれない情報をお届けします。|"
    r"日経の記事利用サービス|この記事は会員限定です。|日本経済新聞の電子版。)\s*$"
)
MONEY = r"\d+(?:[.,]\d+)*(?:兆|億|万|千)?(?:米ドル|ドル|ユーロ|円|元|ルピー|ポンド)"
INDUSTRY = r"車部品|自動車|車載|造船|艦船|潜水艦|船舶|半導体|建機|建設機械|農機|工場|製鉄所|鋼材|電池|データセンター|鉄道|発電所|プラント|航空機"
ACTION = r"投じ|投資|新増設|新設|増設|拡張|建造|増産|減産|倍増|能力増強|生産移管|撤退|移転|切り替え|増強|引き上げ|発注|受注|着工|稼働|調達先|生産を.+移す"
TRADE_EVENT = r"禁輸|輸出規制|輸出管理|輸入禁止|輸出禁止|制裁|輸出制限|密輸|関税"
DENIAL = r"否定|撤回|取り消|白紙|中止|延期|見送|未定|ていない|実現せず|事実無根|認めず|拒否|反論|条件付き|場合に限|合意せず"
SAFETY = r"津波警報|避難指示|震度[5-7５-７]|特別警報|緊急安全確保"
DISRUPTION = r"通行止め|交通障害|運休|欠航|運航停止|港湾閉鎖|出荷停止|物流網.*寸断"
RESPONSE = r"社内調査|内部調査|調査に着手|調査を開始|声明を発表|声明を公表|調査委員会"
PLAN = r"計画|予定|検討|見込み|見通し|方針|構想|目指す|協議|意向"
PHASES = [
    RESPONSE,
    DENIAL,
    r"契約を?締結|正式契約|本契約|成約",
    r"発注した|正式発注",
    r"着工した|着工に踏み切",
    r"稼働を?開始|操業を?開始|稼働した",
    r"正式決定|決定した|承認した|合意した",
    r"訂正|下方修正|上方修正|対象に追加|追加指定|対象を拡大",
]
PERIOD = r"(?:\d{4}年度?|\d+年(?:度|末|まで)|\d+月期|来年度?|年度内|今期|来期|年産|月産|前年同期比|前月比)"
SUBJECT = r"[一-龥ァ-ヴA-Za-z]{2,16}(?:は|が)"
SITE = r"[一-龥ァ-ヴA-Za-z]{2,9}(?:工場|製鉄所|事業所|鉱山|発電所|港)"
PRODUCT = r"鋼管|厚板|薄板|棒鋼|鋼板|電池|半導体|エンジン|モーター|変速機|圧延機|コンバイン|自動車部品"
REGION = r"海外|国内|アジア|インド|米国|中国|欧州|中南米|中東|アフリカ|北米|東南アジア|欧米|[一-龥ァ-ヴ]{2,8}(?:州|県|地方|市|国|島)|[ァ-ヴー]{3,10}(?:で|に|向け)"


def editorial_body(text):
    return TAIL_NOTICE.sub("", LEADING_NOTICE.sub("", text)).rstrip()


def sentences(text):
    # Do not splice together fragments around an amount or a rebuttal.
    seen = set()
    notice = LEADING_NOTICE.match(text)
    offset = notice.end() if notice else 0
    for m in re.finditer(
        r"[^。！？\n]+(?:[。！？]+[」』]?|(?=\n|$))", editorial_body(text)
    ):
        line = m[0].strip()
        if not line or clean(line) in seen:
            continue
        seen.add(clean(line))
        start = offset + m.start() + len(m[0]) - len(m[0].lstrip())
        yield start, start + len(line), line


def sentence_weight(line):
    return sum(
        weight
        for weight, pat in (
            (30, DENIAL),
            (12, MONEY),
            (8, RESPONSE),
            (6, ACTION),
            (5, TRADE_EVENT),
            (5, DISRUPTION + "|" + SAFETY),
            (4, INDUSTRY),
            (3, PLAN),
            (3, PERIOD),
            (2, SUBJECT),
            (2, REGION),
            (2, PRODUCT),
        )
        if re.search(pat, line)
    )


def evidence(text, limit):
    rows = list(sentences(text))
    order = sorted(
        range(len(rows)),
        key=lambda i: -(sentence_weight(rows[i][2]) + (6 if not i else 0)),
    )
    chosen = set()
    for i in order:
        line = rows[i][2]
        group = [i]
        if (
            i
            and re.search(MONEY, line)
            and (
                not re.search(SUBJECT, line)
                or re.match("同社|総額|投資額|この|約|来年|[0-9]", line)
            )
        ):
            group.insert(0, i - 1)
        needed = sum(len(rows[j][2]) + 1 for j in group if j not in chosen)
        if needed <= limit + 1:
            limit -= needed
            chosen.update(group)
    return [rows[i] for i in sorted(chosen)]


def source_passage(a, limit):
    rows = evidence(a["body"], limit)
    return "\n".join(line for _, _, line in rows), [
        [start, end] for start, end, _ in rows
    ]


def grounded_fact(a):
    """An attributed, complete source extract for a high-impact or rejected fact."""
    text = safe(a, a["evaluation"]["fact"])
    if text and (clean(text) == clean(a["title"]) or len(text) < 15):
        text = ""
    a["fact_check"] = "accepted" if text else "unsupported_or_empty"
    rows = list(sentences(a["body"]))
    if not rows:
        return ""
    ranked = sorted(rows, key=lambda x: -sentence_weight(x[2]))
    critical = [
        x
        for x in rows
        if re.search(DENIAL, x[2])
        or (a.get("direct") and re.search(MONEY + "|" + RESPONSE, x[2]))
    ]
    if a.get("safety") and not any(re.search(SAFETY, x[2]) for x in critical):
        critical.extend(x for x in rows if re.search(SAFETY, x[2]))
    if text and not critical and not a.get("direct"):
        return text
    need = critical.copy()
    if not need or any(re.search(DENIAL, x[2]) for x in need):
        need.append(rows[0])
        if critical:
            need.extend(
                x
                for x in rows
                if re.search("主張した|と要求|と表明|要請した|と述べた", x[2])
                and re.search("投資|合意|交渉|協議|負担|条件", x[2])
            )
    if a.get("direct"):
        need.extend(
            x
            for x in ranked[:3]
            if re.search(ACTION + "|" + PLAN + "|" + RESPONSE, x[2])
        )
    for x in list(need):
        i = rows.index(x)
        if (
            i
            and re.search(MONEY, x[2])
            and (not re.search(SUBJECT, x[2]) or x[2].startswith("同社"))
        ):
            need.append(rows[i - 1])
    picked = sorted(set(need))
    result = "".join(x[2] for x in picked)
    if (
        len(result) > 460
        or not result
        or any(
            not re.search(r"[。！？][」』]?$", line)
            or BAD.search(line)
            or line.count("「") != line.count("」")
            for _, _, line in picked
        )
    ):
        return "" if critical or a.get("direct") else text
    if len(result) < 15 or clean(result).rstrip("。") == clean(a["title"]).rstrip("。"):
        return text if not critical else ""
    if re.search(DENIAL, a["title"]) and not re.search(DENIAL, result):
        return ""
    if re.search(PLAN, a["title"]) and not re.search(PLAN, result):
        return ""
    if a.get("stage") == "見解" and not re.search(
        "氏|社長|見方|会長|述べ|語|予想|見通し|指摘|論じ", result
    ):
        return ""
    if a.get("stage") == "検討" and not re.search(PLAN, result):
        return ""
    if re.search("協議|報道|との見方|見通し", a["title"]) and not re.search(
        "協議|報じ|報道|伝え|見通し|見方|話す|予測", result
    ):
        return ""
    if a.get("direct") and not re.search(
        ACTION
        + "|"
        + TRADE_EVENT
        + "|"
        + RESPONSE
        + "|"
        + DISRUPTION
        + "|借換|借り換え|返済|金利|資金繰り|利払い|合意|発表|調達|製造|拡大|供給",
        result,
    ):
        return ""
    a["partial"] = "原文抜粋"
    a["fact_spans"] = [[i, j] for i, j, _ in picked]
    return result
