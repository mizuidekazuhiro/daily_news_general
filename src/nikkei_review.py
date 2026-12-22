"""One edition decision. Model IDs are scoped to this request, never URLs."""

import re

from src.nikkei_analysis import clean, grounded_fact, safe, source_passage, supported
from src.nikkei_editor import INT, POLICY, STR, array, obj

PROMPT = (
    POLICY
    + """
候補はID、合計、既報区分、事実、抜粋、業務・新規・判断点、段階、前報差分。excludeは出力禁止。全見出しも点検。
keyは判断が変わる順。朝最大15、夕最大7、下限なし。夕は新事実。重大な社会事も残す。基礎研究や用語は主要から外す。
priorityを外す場合はomitにIDと理由（duplicate既報、unsupported根拠不足、capacity枠、otherその他）。
deepは最重要keyの1〜3件。変化から商流・資金・与信への経路、反証条件、誰に何を確認するか。記事中に答えがあれば質問しない。
deepのiはkey内で重複禁止。summaryのidsはkeyから1件以上、insightsのidsはkeyから異なる2件以上。候補順位・記事IDを混同せず見出しの先頭の整数を使い、除外IDや未採用IDを引用しない。
summaryは変化と意味を合計220字目安。insightsは独立した複数根拠が同じ判断につながる時のみ。各最大3件でidsは根拠。材料なしは空配列。推論は条件付き、発言・留保を保つ。"""
)
ITEM = obj(ids=array(INT), text=STR)
SCHEMA = obj(
    key=array(INT),
    deep=array(obj(i=INT, text=STR)),
    summary=array(ITEM),
    insights=array(ITEM),
    omit=array(
        obj(
            i=INT,
            reason={
                "type": "string",
                "enum": ["duplicate", "unsupported", "capacity", "other"],
            },
        )
    ),
)


def priority(a):
    return bool(a["direct"] or a["safety"])


def edition_input(editor, items, top, pool, valid):
    morning = items[0]["edition"] == "morning"
    cap = 26 if morning else 16
    candidates = []

    def add(a):
        if a["rank"] in valid and len(candidates) < cap and a not in candidates:
            candidates.append(a)

    urgent = sorted(
        (x for x in valid.values() if priority(x)),
        key=lambda x: (not x["safety"], x["rank"]),
    )
    for x in urgent + top:
        add(x)
    groups = [
        [a for a in pool if a["major"]],
        pool,
        [a for a in pool if a["stage"] in ("検討", "観測報道", "速報")],
        [a for a in pool if a["points"][2] <= 6],
    ]
    for i in range(len(pool)):
        for g in groups:
            if i < len(g):
                add(g[i])
    editor.candidates = [a["rank"] for a in candidates]
    rows = []
    remaining = 660
    for j, a in enumerate(candidates):
        quote = ""
        if j < 6:
            limit = min(
                remaining, 180 if priority(a) else max(110, remaining // (6 - j))
            )
            quote, a["review_spans"] = source_passage(a, limit)
            if quote and quote in a["detail"]["fact"]:
                quote = ""
            remaining -= len(quote)
        p = a["points"]
        rows.append(
            [
                a["rank"],
                a["score"],
                a["status"],
                a["detail"]["fact"],
                quote,
                [p[2], p[3], p[5]],
                a["stage"],
                a["delta"],
            ]
        )
    return dict(
        edition=items[0]["edition"],
        candidates=rows,
        priority=[a["rank"] for a in urgent],
        headlines=[[a["rank"], a["title"]] for a in items],
        exclude=[a["rank"] for a in items if a["rank"] not in valid],
    )


def independent_insight(rows, text):
    if len({a["revision"]["hash"] for a in rows}) != len(rows):
        return False
    if not re.search(
        "なら|場合|次第|限り|[えけげせてねべめれ]ば|までは|とき|条件|かどうか", text
    ):
        return False
    # Each source needs a concrete connection with the stated mechanism.
    channels = (
        "価格|単価|調達|仕入|原料|需給|供給|生産|在庫|納期|受注|需要|増設|設備|工場",
        "金利|利上げ|利下げ|為替|収益|利益|為替差|資金|コスト|資本|融資|借換|与信|債務|投資",
        "輸出|輸入|物流|禁輸|関税|商流|海運|競争|規制|参入|販路|販売|取引|契約",
    )
    active = [p for p in channels if re.search(p, text)]
    return all(
        any(re.search(p, a["title"] + a["detail"]["fact"]) for p in active)
        for a in rows
    )


def validate_choice(result, valid, limit, editor):
    ids = result["key"]
    if (
        not isinstance(ids, list)
        or len(ids) > limit
        or len(set(ids)) != len(ids)
        or any(type(i) != int or i not in valid for i in ids)
    ):
        editor.trace["selection_error"] = "key_ids"
        raise ValueError("key_ids")
    omissions = {}
    for row in result.get("omit", []):
        i = row["i"]
        if (
            type(i) != int
            or i not in valid
            or i in ids
            or i in omissions
            or row["reason"] not in ("duplicate", "unsupported", "capacity", "other")
        ):
            editor.trace["selection_error"] = "omit_ids"
            raise ValueError("omit_ids")
        omissions[i] = row["reason"]
    editor.trace.update(sol_key=ids, omit=omissions)
    try:
        return validate_annotations(result, ids, valid, editor)
    except ValueError as exc:
        code = str(exc)
        if code not in ("source_ids", "count", "duplicate_analysis"):
            raise
        editor.trace["annotation_error"] = code
        if not ids:
            raise
        # The selection is independently verified. Discard the entire analysis,
        # never reuse an invalid citation or label this a successful analysis.
        editor.rejected += 1
        return ids, None


def validate_annotations(result, ids, valid, editor):
    seen = {clean(a["detail"]["fact"]) for a in valid.values()}
    accepted = {}
    for name in ("deep", "summary", "insights"):
        rows = result[name]
        if not isinstance(rows, list):
            raise ValueError("invalid_section")
        editor.trace.setdefault("annotation_counts", {})[name] = len(rows)
        if len(rows) > 3:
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
                editor.trace["invalid_section"] = name
                raise ValueError("source_ids")
            text = row["text"]
            sources = [valid[i]["title"] + "\n" + valid[i]["body"] for i in refs]
            if (
                not supported(text, "\n".join(sources))
                or clean(text) in seen
                or (
                    name == "summary"
                    and len(refs) == 1
                    and not safe(valid[refs[0]], text)
                )
                or (
                    name == "insights"
                    and not independent_insight([valid[i] for i in refs], text)
                )
            ):
                editor.rejected += 1
                continue
            seen.add(clean(text))
            accepted[name].append({"ids": refs, "text": text})
    if len({r["ids"][0] for r in accepted["deep"]}) != len(accepted["deep"]):
        raise ValueError("duplicate_analysis")
    return ids, accepted


def protect(selected, valid, limit, editor):
    result = [a for a in selected if not a["discovery_only"]]
    protected = sorted(
        (a for a in valid.values() if priority(a) and not a["discovery_only"]),
        key=lambda a: (not a["safety"], a["rank"]),
    )
    for a in protected:
        if a in result:
            continue
        code = editor.trace.get("omit", {}).get(a["rank"], "missing")
        if len(result) >= limit:
            eligible = [b for b in result if not priority(b) and b["points"][0] < 22]
            if not eligible:
                a["review_reason"] = "重大記事で満枠"
                continue
            victim = min(eligible, key=lambda b: (b["points"][2], b["score"]))
            result.remove(victim)
            victim["review_reason"] = "優先案件と入替"
        # Only grounded, unique articles entered valid. An unsupported veto
        # cannot displace a verified short report.
        a["review_reason"] = "根拠確認済み短報・選外理由 " + code
        result.append(a)
    return sorted(result, key=lambda a: not priority(a))


def finalize(editor, items, top, pool):
    if editor.mode in ("index", "blocked"):
        return [], []
    limit = 15 if items[0]["edition"] == "morning" else 7
    initial = {a["rank"] for a in top}
    editor.trace = {
        "provisional": [a["rank"] for a in top],
        "headlines": [a["rank"] for a in items],
    }
    if any(not a["body"] for a in top):
        editor.mode, editor.reason = "blocked", "top_body_unavailable"
    valid = {}
    for a in top + pool:
        a["detail"] = {
            "fact": grounded_fact(a),
            "short": safe(a, a["evaluation"]["short"]),
        }
        if a["body"] and a["detail"]["fact"]:
            valid[a["rank"]] = a
        else:
            a["selection"] = "事実要約の根拠不足" if a["body"] else "本文未取得"
            if priority(a) or a["major"]:
                a["review_reason"] = a["selection"]
    editor.trace["excluded"] = [a["rank"] for a in items if a["rank"] not in valid]
    top = [a for a in top if a["rank"] in valid]
    if editor.mode == "normal" and valid:
        data = edition_input(editor, items, top, pool, valid)
        result = editor.issue(
            PROMPT, data, SCHEMA, lambda r: validate_choice(r, valid, limit, editor)
        )
        if result is not None:
            ids, accepted = result
            top = protect([valid[i] for i in ids], valid, limit, editor)
            final = {a["rank"] for a in top}
            editor.rescues = len(final - initial)
            for name, entries in (accepted or {}).items():
                for row in entries:
                    if not set(row["ids"]) <= final:
                        editor.rejected += 1
                        continue
                    if name == "summary":
                        if (
                            sum(len(r["text"]) for r in editor.conclusions)
                            + len(row["text"])
                            <= 240
                        ):
                            editor.conclusions.append(row)
                        else:
                            editor.rejected += 1
                    elif name == "deep":
                        valid[row["ids"][0]]["detail"]["analysis"] = row["text"]
                    else:
                        editor.insights.append(row)
            if top and (
                not editor.conclusions
                or not any(a["detail"].get("analysis") for a in top)
            ):
                if (
                    accepted is not None
                    and accepted["summary"]
                    and accepted["deep"]
                    and set(ids) != final
                    and all(priority(a) and a.get("partial") for a in top)
                ):
                    editor.mode, editor.reason = "simple", "verified_short_only"
                elif (
                    ids
                    and all(a.get("evaluation") for a in items)
                    and all(a["body"] and a["detail"]["fact"] for a in top)
                    and (accepted is None or editor.rejected > 0)
                ):
                    editor.trace.setdefault("annotation_error", "unsupported")
                    editor.mode, editor.reason = "simple", "analysis_unverified"
                else:
                    editor.mode, editor.reason = "blocked", "incomplete_analysis"
    elif editor.mode == "normal" and initial:
        editor.mode, editor.reason = "blocked", "no_supported_facts"
    if editor.mode == "simple":
        editor.conclusions, editor.insights = [], []
        top = protect(top, valid, limit, editor)
        for a in top:
            a["detail"].pop("analysis", None)
    for a in top:
        a.update(
            decision="TOP",
            selection=(
                "・".join(a["direct"])
                or ("安全上の重要情報" if a["safety"] else "影響と新規性で選定")
            )
            + "・"
            + a["reason"],
        )
    for a in valid.values():
        if a["decision"] == "索引":
            a["selection"] = (
                a.get("review_reason", "他記事と比較して選外") + "・" + a["reason"]
            )
    discovery = []
    for a in sorted(valid.values(), key=lambda x: (not x["discovery_only"], x["rank"])):
        if a in top or (not a["discovery_only"] and a["points"][2] > 10):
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
    editor.trace.update(
        final_key=[a["rank"] for a in top],
        review=[a["rank"] for a in items if a.get("review_reason") and a not in top],
    )
    return top, discovery
