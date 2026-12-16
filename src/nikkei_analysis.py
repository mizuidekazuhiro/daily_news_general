"""Per-theme generation and source-bounded validation."""

import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor

from src.nikkei_editor import POLICY, excerpt
from src.nikkei_ranking import grams, norm

DETAIL = (
    POLICY
    + """
JSON形式 {"short":"件名用。主体と変化を合わせ全角16字以内","brief":"一文35〜55字。企業・国名、数字、変化を明示","headline":"20〜34字、具体的な意味を一読で。途中で切らない","fact":"何が起きたか","context":"背景と経緯","change":"何が変わったか","impact":"商流や交渉、投資条件への影響の仮説","watch":"次に確認する項目と判断が変わる条件","figures":[]}
朝刊は中長期の構造と当日の判断、夕刊は朝以降の進展・数字・未決の点を重視。今回の本文を最優先。過去記事は同一案件の場合のみcontextで掲載日を明記。紙面日を発表日と混同しない。
特に重要なら計500〜700字、通常は250〜400字で読み応えを持たせる。短い原文は無理に膨らませない。主語を明確に。報道、検討、予定はshortを含め全見出しでも明示。統合の延期と最終契約の延期を区別。
fact,context,changeでは誰の発表・見方かを明示し、予想と実績を分離。impactは条件付きで、対象者、経路、行動変化と機会やリスク、逆の材料や織り込みも検討。
投資は新設・能力増強・更新・ソフト・省人化・研究開発を区別。鋼材需要にこじつけない。抽象的結論、同義反復、見出しとの重複は禁止。根拠のない欄は空文字。
figuresは重要な指標に限り最大2つ。各要素 {"name":"対象期間、対象・季調、名実、実績・予測・計画など","value":"単位・方向込みの原文そのままの連続文字列","compare":"同じ定義の前回または市場予想の原文抜粋、なければ空","note":"比較の種別や方向を明示、予想差は原文になければ定性的に"}。数字・単位は原文表記を維持。"""
)
OTHER = (
    POLICY
    + """
全記事を順に {"rows":[{"i":0,"summary":"50〜115字の自然な日本語。主語と、原文タイトルにない本文の具体情報を含める","evidence":"その具体情報を裏付ける本文の連続抜粋10〜35字","figure":null}]}。タイトルを繰り返さない。検討・報道・予想は明示。本文で確認できなければ空文字。
同梱の関連記事がある場合は共通テーマで両者の違いを述べる。figureは重要な経済統計・商品価格に限り {"name":"対象、期間、名実・季調・前月比など","value":"原文通り単位と方向込みの連続抜粋","compare":"前回または同じ基準の市場予想の原文抜粋、なければ空","note":"比較種別・方向を明示"}。"""
)
BAD = re.compile(
    r"今後の動向が注目|引き続き注視|影響が懸念される|今後の展開が焦点|重要な課題となる|需要を下支えする可能性|[◆■●]|(?:^|\n)[#*>-]|\*\*|https?:|\.{3}|…|\]\(|[\x00-\x1f]"
)
NUMBER = re.compile(
    r"\d+(?:[.,]\d+)*(?:兆|億|万|千)?(?:円|人|社|基|台|件|%|ドル|トン|月|日|年|倍|ポイント|カ月|時間|分)?"
)
UNCERTAIN = {
    "検討": r"検討|協議|構想|模索|視野|調整|目指|計画|意向|方針|議論|調整",
    "観測報道": r"報道|報じ|と伝え|観測|とされ|との情報",
}
FIELDS = ["short", "brief", "headline", "fact", "context", "change", "impact", "watch"]


def supported(text, source):
    if not isinstance(text, str) or BAD.search(text) or len(text) > 550:
        return False
    clean = lambda x: (
        unicodedata.normalize("NFKC", x).replace(",", "").replace("，", "")
    )
    t, s = clean(text), clean(source)
    if not set(NUMBER.findall(t)) <= set(NUMBER.findall(s)):
        return False
    for name in re.findall(
        r"[A-Z][A-Za-z0-9.-]{2,}|[ァ-ヴー]{3,}(?:銀行|商事|製作所|電機|工業|製鉄|HD)", t
    ):
        if name.rstrip("0123456789") not in s and name not in (
            "M&A",
            "CEO",
            "CFO",
            "USD",
            "GDP",
            "FTA",
            "EPA",
            "LNG",
            "ROE",
            "ROI",
            "EBITDA",
        ):
            return False
    return True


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


def material(a, limit):
    return [
        {"title": b["title"], "body": excerpt(b["body"], limit)}
        for b in [a] + a["group"]
    ]


def validate_detail(row, a):
    src = "\n".join(b["title"] + "\n" + b["body"] for b in [a] + a["group"])
    past = "\n".join(b["date"] + b["title"] + b["body"] for b in a["past"])
    result = {}
    for k in FIELDS:
        text = row.get(k, "")
        if not supported(text, src + ("\n" + past if k == "context" else "")):
            text = ""
        if k in ("short", "brief", "headline") and (
            re.search(r"[、のはをがとにで・「（]$", text)
            or not re.search(UNCERTAIN.get(a["stage"], ""), text)
        ):
            text = ""
        if (
            k == "fact"
            and a["stage"] in UNCERTAIN
            and not re.search(UNCERTAIN[a["stage"]], text)
        ):
            text = ""
        if k in ("fact", "context", "change") and "i" in row:
            text = re.sub(
                r"(?<![月\d])([12]?\d|3[01])日、",
                lambda m, day=int(a["date"][-2:]): "" if int(m[1]) > day else m[0],
                text,
            )
        if text and any(
            len(grams(text) & grams(v)) / max(len(grams(text)), len(grams(v)), 1) > 0.78
            for v in result.values()
        ):
            text = ""
        result[k] = text
    result["figures"] = figures(row.get("figures"), src)
    return result


def analyze(editor, top, other):
    cfg = editor.cfg

    def story(a):
        data = {
            "edition": a["edition"],
            "date": a["date"],
            "current": material(a, cfg["analysis_chars"]),
            "past": [
                {"date": x["date"], "title": x["title"], "body": x["body"][:650]}
                for x in a["past"]
            ],
            "score": a["score"],
            "stage": a["stage"],
        }
        key = editor.key("analysis", DETAIL, data)
        raw = editor.lookup(key)

        def validate(row):
            if not isinstance(row, dict) or not row.get("fact"):
                raise ValueError("empty_detail")
            return row

        if raw is None and a["body"]:
            raw = editor.ask("analysis", DETAIL, data, 2900, validate)
            if raw:
                editor.save(key, raw)
        d = validate_detail(raw or {}, a)
        if not d["fact"]:
            d = dict.fromkeys(FIELDS, "")
            d.update(figures=[], fact=extract(a))
            a["fallback"] = True
        elif not d["impact"] or not d["watch"]:
            a["partial"] = True
        a["detail"] = d

    def shorts(batch):
        data = [{"i": i, "articles": material(a, 1250)} for i, a in enumerate(batch)]
        key = editor.key("screen", OTHER, data)
        rows = editor.lookup(key)

        def validate(r):
            if [v["i"] for v in r["rows"]] != list(range(len(data))):
                raise ValueError("other_coverage")
            return r["rows"]

        if rows is None:
            rows = editor.ask("screen", OTHER, data, 2700, validate)
            if rows:
                editor.save(key, rows)
        for a, row in zip(batch, rows or [{} for _ in batch]):
            src = "\n".join(b["body"] for b in [a] + a["group"])
            evidence = row.get("evidence") or ""
            if isinstance(evidence, str):
                snippets = re.findall(r"「([^「」]+)」", evidence)
                evidence = next(
                    (
                        x
                        for x in snippets
                        if len(x) >= 6
                        and norm(x) in norm(src)
                        and norm(x) not in norm(a["title"])
                    ),
                    evidence,
                )
            text = row.get("summary", "")
            if (
                not supported(text, src + a["title"])
                or not 35 <= len(text) <= 150
                or not isinstance(evidence, str)
                or len(evidence) < 6
                or norm(evidence) not in norm(src)
                or norm(evidence) in norm(a["title"])
                or len(grams(text) - grams(a["title"])) < 8
            ):
                text = extract(a)
                a["fallback"] = True
            if text:
                text = re.sub(r"^【[^】]{1,50}】", "", text)
                text = re.sub(
                    r"(?<![月\d])([12]?\d|3[01])日、",
                    lambda m, day=int(a["date"][-2:]): "" if int(m[1]) > day else m[0],
                    text,
                )
            a["detail"] = {"fact": text, "figures": figures([row.get("figure")], src)}

    with ThreadPoolExecutor(cfg["workers"]) as pool:
        tasks = [pool.submit(story, a) for a in top]
        tasks.extend(
            pool.submit(shorts, other[i : i + 6]) for i in range(0, len(other), 6)
        )
        for task in tasks:
            task.result()


def extract(a):
    for sentence in re.findall(r"[^。\n]+。", a["body"]):
        if (
            28 <= len(sentence) <= 150
            and len(grams(sentence) - grams(a["title"])) > 10
            and not BAD.search(sentence)
        ):
            return sentence
    return ""


REPAIR = (
    POLICY
    + """
複数の関連記事または根拠の再検証を要する記事。JSON {"summary":"主体、変化、判断材料を合わせて70〜120字。主記事だけでなく各記事から1つずつ本文独自の事実を入れる。統計は実績と予想、論評は筆者の見方と区別。","sentences":[0,1]}。sentencesは出典ごとに根拠とした文の番号を1個ずつ、出典と同順、0始まりの整数で。要約には根拠文の本文から見出しと異なる語を各4文字以上そのまま含め、他の事実で補う。重複表現を避ける。全出典の本文の独自情報を要約に入れる。重要な数字の単位と比較基準は変更しない。"""
)


def repair(editor, other):
    for a in other:
        if not (a.get("fallback") or a["group"]):
            continue
        data = [
            {
                "title": r["title"],
                "body": [s for s in re.split("[。\\n]", r["body"]) if s.strip()],
            }
            for r in material(a, 1800)
        ]

        def valid(result, data=data):
            text = result["summary"]
            refs = result["sentences"]
            if (
                not supported(
                    text, "\n".join("。".join(t["body"]) + t["title"] for t in data)
                )
                or not 38 <= len(text) <= 150
            ):
                raise ValueError("support")
            if len(refs) != len(data):
                raise ValueError("sources")
            for idx, source in zip(refs, data):
                if type(idx) != int or not 0 <= idx < len(source["body"]):
                    raise ValueError("sentence_id")
                if not (grams(text) & grams(source["body"][idx])) - grams(
                    source["title"]
                ):
                    raise ValueError("body_detail")
            return text

        key = editor.key("analysis", REPAIR, data)
        result = editor.lookup(key)
        if not result:
            result = editor.ask(
                "analysis",
                REPAIR,
                [
                    {"title": r["title"], "sentences": dict(enumerate(r["body"]))}
                    for r in data
                ],
                1050,
                valid,
            )
            if result:
                editor.save(key, result)
        if result:
            a["detail"]["fact"] = result
            a.pop("fallback", None)
