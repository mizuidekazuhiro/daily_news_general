"""Second editorial pass. No model-generated links, article ordering or HTML."""

import re
from concurrent.futures import ThreadPoolExecutor

from src.nikkei_analysis import FIELDS, material, validate_detail
from src.nikkei_editor import POLICY

COPY = (
    POLICY
    + """
あなたは経済紙の校閲者。下書きの原文と異なる固有名詞、日付、因果、数値、進捗を訂正。主語の抜けを直し、短く自然な記事へ全面編集する。
JSON {"rows":[{"i":0,"short":"","brief":"","headline":"","fact":"","context":"","change":"","impact":"","watch":""}]}。入力順。全件。
shortはメール件名用の主体入りのニュース14字以内。国の難解な略記不可。briefは冒頭用に主体・変化・数字を含め40〜52字。headlineは具体的な短い見出し。報道・検討・方針・予定を件名、冒頭、見出し、事実の全てで厳密に保持。
factに最重要事実、contextに背景、changeに以前との相違。過去記事は与えていない。数字・通貨・単位は原文と同表記、日付を補わない。30日発表など紙面日より後で月の指定がない日付は省く。発表と実行を区別。
impactは誰の価格、交渉、取引条件がなぜ変わりうるかと反対材料。鋼材への安易な波及は禁止。watchには次の具体的な確認と判断を変える条件。各欄1〜2文、重要テーマは合計450〜550字、通常は計250〜350字。空疎な評価や反復を避け、意味が薄い欄は空文字。"""
)


def revise(editor, top):
    def batch(rows):
        data = [
            {
                "i": i,
                "source": material(a, 4000),
                "draft": {k: a["detail"][k] for k in FIELDS},
                "edition": a["edition"],
                "stage": a["stage"],
                "important": a["score"] >= 82,
            }
            for i, a in enumerate(rows)
        ]
        key = editor.key("screen", COPY, data)

        def valid(r):
            if [x["i"] for x in r["rows"]] != list(range(len(rows))):
                raise ValueError("review_coverage")
            return r["rows"]

        results = editor.lookup(key)
        if results is None:
            results = editor.ask("screen", COPY, data, 3600, valid)
            if results:
                editor.save(key, results)
        for a, x in zip(rows, results or []):
            edited = validate_detail(x, a)
            if not all(edited[k] for k in ("fact", "impact", "watch")):
                continue
            edited["figures"] = a["detail"]["figures"]
            for k in ("short", "headline", "brief"):
                edited[k] = edited[k] or a["detail"][k]
            a["detail"] = edited
            a["reviewed"] = True
            a.pop("partial", None)
            a.pop("fallback", None)

    with ThreadPoolExecutor(editor.cfg["workers"]) as pool:
        list(pool.map(batch, [top[i : i + 3] for i in range(0, len(top), 3)]))


DESK = (
    POLICY
    + """
全体編集。各記事に件名案short（12〜17字）と速報欄brief（40〜55字）を作る。JSON {"rows":[{"i":0,"short":"","brief":""}]}。
全件を順番通り。主語＋何がどう変わるか。難解な略語や名詞羅列を避け、企業や国名と対象を残す。例として「A社、B工場取得へ」のように今後の予定は「へ」「方針」、検討・調整・報道・大筋合意は明記。正式発表と取得完了を区別。
貿易赤字は金額と期間。複数国の連携は何のためかを明示。半導体は輸出先と一時停止か恒久かを区別。出資は誰が何に投じるか。契約締結と事業統合の期日を混同しない。
異なる時点・単位の数値を対比しない。下書きの意味を再検証して、原文にない数値や日付は一切補わない。"""
)


def headlines(editor, top):
    if not top:
        return
    data = [
        {"i": i, "title": a["title"], "lead": a["body"][:600], "stage": a["stage"]}
        for i, a in enumerate(top)
    ]
    key = editor.key("analysis", DESK, data)

    def validate(result):
        if [x["i"] for x in result["rows"]] != list(range(len(top))):
            raise ValueError("headline_coverage")
        return result["rows"]

    rows = editor.lookup(key)
    if rows is None:
        rows = editor.ask("analysis", DESK, data, 2100, validate)
        if rows:
            editor.save(key, rows)
    for a, row in zip(top, rows or []):
        if a.get("fallback"):
            continue
        checked = validate_detail(row, a)
        for field in ("short", "brief"):
            # Avoid replacing a grounded figure with a vague paraphrase.
            if not checked[field]:
                continue
            if field == "brief":
                pattern = r"\d+[年月円%億万]"
                old_count = len(re.findall(pattern, a["detail"].get("brief", "")))
                if len(re.findall(pattern, checked[field])) < old_count:
                    continue
                if a["stage"] == "観測報道" or re.search(
                    "方針示す$|を視野$|規制に沿い", checked[field]
                ):
                    continue
            a["detail"][field] = checked[field]
