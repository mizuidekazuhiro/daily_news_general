"""One edition decision. Model IDs are scoped to this request, never URLs."""

from src.nikkei_analysis import clean, fact, safe, supported
from src.nikkei_editor import INT, POLICY, STR, array, excerpt, obj

PROMPT = (
    POLICY
    + """
朝刊は当日の全体像、夕刊は朝以降の変更を優先。excludeのIDは比較専用で出力禁止。候補はID、点数、既報区分、事実、抜粋。全見出しからも重大な見落としを救済。選外でよい時は無理に埋めない。
keyは掲載順のID（朝10〜15、夕3〜7目安）。deepは最重要1〜3件のIDと、反証条件・次の確認材料を含む事業への影響分析。記事要約は繰り返さない。
summaryは何が変わりなぜ重要か。insightsは異なる複数の根拠から、収益・資本コスト・商流等への波及と判断を変える条件。各最大3点、idsは根拠ID。推論は条件付き。根拠不足なら空配列。"""
)
ITEM = obj(ids=array(INT), text=STR)
SCHEMA = obj(
    key=array(INT),
    deep=array(obj(i=INT, text=STR)),
    summary=array(ITEM),
    insights=array(ITEM),
)


def finalize(editor, items, top, pool):
    edition = items[0]["edition"]
    all_rows = top + pool
    if editor.mode in ("index", "blocked"):
        return [], []
    for a in all_rows:
        a["detail"] = {"fact": fact(a), "short": safe(a, a["evaluation"]["short"])}
    valid = {a["rank"]: a for a in all_rows if a["body"] and a["detail"]["fact"]}
    initial = {a["rank"] for a in top}
    if any(not a["body"] for a in top):
        editor.mode, editor.reason = "blocked", "top_body_unavailable"
    for a in all_rows:
        if a["rank"] not in valid and a["body"]:
            a["selection"] = "事実要約の根拠不足"
    top = [a for a in top if a["rank"] in valid]
    if editor.mode == "normal" and valid:
        # Interleave boundary, public-interest, uncertainty and Discovery candidates.
        extras = [a for a in pool if a["rank"] in valid]
        groups = [
            [a for a in extras if a["major"]],
            extras,
            [a for a in extras if a["stage"] in ("検討", "観測報道", "速報")],
            [a for a in extras if a["points"][2] <= 6],
        ]
        candidates = top.copy()
        for i in range(len(extras)):
            for group in groups:
                if i < len(group) and group[i] not in candidates:
                    candidates.append(group[i])
            if len(candidates) >= (26 if edition == "morning" else 16):
                break
        editor.candidates = [a["rank"] for a in candidates]
        data = {
            "edition": edition,
            "candidates": [
                [
                    a["rank"],
                    a["score"],
                    a["status"],
                    a["detail"]["fact"],
                    excerpt(excerpt(a["body"], editor.cfg["analysis_chars"]), 110)
                    if j < 6
                    else "",
                ]
                for j, a in enumerate(candidates)
            ],
            "headlines": [[a["rank"], a["title"][:46]] for a in items],
            "exclude": [a["rank"] for a in items if a["rank"] not in valid],
        }

        def validate(result):
            ids = result["key"]
            dropped = 0
            if (
                not isinstance(ids, list)
                or len(ids) > (15 if edition == "morning" else 7)
                or len(set(ids)) != len(ids)
                or any(type(i) != int or i not in valid for i in ids)
            ):
                raise ValueError("key_ids")
            seen = {clean(a["detail"]["fact"]) for a in valid.values()}
            accepted = {}
            for name in ("deep", "summary", "insights"):
                rows = result[name]
                if not isinstance(rows, list) or len(rows) > 3:
                    raise ValueError("count")
                accepted[name] = []
                for row in rows:
                    refs = [row["i"]] if name == "deep" else row["ids"]
                    if (
                        not isinstance(refs, list)
                        or any(type(i) != int or i not in valid for i in refs)
                        or len(set(refs)) != len(refs)
                        or len(refs) < (2 if name == "insights" else 1)
                        or (name == "deep" and refs[0] not in ids)
                    ):
                        raise ValueError("source_ids")
                    text = row["text"]
                    src = "\n".join(
                        valid[i]["title"] + "\n" + valid[i]["body"] for i in refs
                    )
                    if not supported(text, src) or clean(text) in seen:
                        dropped += 1
                        continue
                    if (
                        name == "summary"
                        and len(refs) == 1
                        and not safe(valid[refs[0]], text)
                    ):
                        dropped += 1
                        continue
                    seen.add(clean(text))
                    accepted[name].append({"ids": refs, "text": text})
            if len({row["ids"][0] for row in accepted["deep"]}) != len(
                accepted["deep"]
            ):
                raise ValueError("duplicate_analysis")
            editor.rejected = dropped
            return ids, accepted

        result = editor.issue(PROMPT, data, SCHEMA, validate)
        if result is not None:
            ids, accepted = result
            top = [valid[i] for i in ids]
            editor.rescues = len(set(ids) - initial)
            editor.conclusions = accepted["summary"]
            editor.insights = accepted["insights"]
            for d in accepted["deep"]:
                valid[d["ids"][0]]["detail"]["analysis"] = d["text"]
            if top and (not editor.conclusions or not accepted["deep"]):
                editor.mode, editor.reason = "blocked", "incomplete_analysis"
    elif editor.mode == "normal" and initial:
        editor.mode, editor.reason = "blocked", "no_supported_facts"
    for a in top:
        a.update(
            decision="TOP",
            selection=(
                "号全体の比較で救済"
                if a["rank"] not in initial
                else "影響と新規性で選定"
            )
            + "・"
            + a["reason"],
        )
    for a in valid.values():
        if a["decision"] == "索引":
            a["selection"] = (
                (
                    "速報性・追加価値を比較して選外"
                    if a["rank"] in initial or a["major"]
                    else "他分野と比較して選外"
                )
                + "・"
                + a["reason"]
            )
    discovery = []
    for a in sorted(valid.values(), key=lambda a: a["rank"]):
        if a in top or a["points"][2] > 10:
            continue
        why = safe(a, a["evaluation"]["discovery"])
        if not why or clean(why) in (clean(a["title"]), clean(a["detail"]["fact"])):
            continue
        a.update(decision="DISCOVERY", selection=why)
        discovery.append(a)
        if len(discovery) == 3:
            break
    for a in top + discovery:
        for b in a["group"]:
            b["decision"] = a["decision"] + "統合"
    return top, discovery
