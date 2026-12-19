"""Source checks shared by short facts, headlines and edition analysis."""

import re
import unicodedata

BAD = re.compile(
    r"今後の動向が注目|引き続き注視|影響が懸念される|今後の展開が焦点|重要な課題となる|需要を下支えする可能性|[◆■●]|(?:^|\n)[#*>-]|\*\*|https?:|\.{3}|…|\]\(|[\x00-\x1f]"
)

NUMBER = re.compile(
    r"(?:[+-]|マイナス)?\d+(?:\.\d+)?(?:兆|億|万|千)?(?:米ドル|ドル|ユーロ|元|円|人|社|基|台|件|%|トン|月|日|年|倍|ポイント|カ月|時間|分|戸|キロ|GW|MW)?"
)


def clean(s):
    return unicodedata.normalize("NFKC", s).replace(",", "").strip()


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
    if not set(NUMBER.findall(t)) <= set(NUMBER.findall(s)):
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
    source = a["title"] + "\n" + a["body"]
    if not supported(text, source):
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
