"""Synthetic fixtures. No runner, browser, Notion client or delivery transport."""

import json
from datetime import date, timedelta

import pytest
from bs4 import BeautifulSoup
from test_nikkei_budget import Fake, evaluation, ready, sample

from src.nikkei_analysis import grounded_fact, source_passage, supported
from src.nikkei_briefing import audit, compose, reconcile
from src.nikkei_editor import CATEGORIES, LUNA, SOL
from src.nikkei_history import delivered
from src.nikkei_local_state import IssueStore
from src.nikkei_mail import message, validate
from src.nikkei_ranking import History, features, ident, rank

DAY = "2031-03-08"


def item(
    i,
    title="北浜工業、北浜州で車部品工場を増設",
    body="北浜工業は北浜州の車部品工場に投資する計画だ。",
):
    return dict(
        sample(i),
        date=DAY,
        title=title,
        body=body,
        evaluation=dict(
            evaluation(),
            actor="北浜工業",
            event="車部品",
            stage="予定",
            fact=body,
            short="",
        ),
    )


def earlier(a, days=1):
    return dict(
        a,
        date=(date.fromisoformat(DAY) - timedelta(days=days)).isoformat(),
        edition="evening",
        exposure="index",
    )


@pytest.mark.parametrize(
    "delivery", ["pending", "unknown", "sending", "failed", "smtp_accepted"]
)
def test_committed_history_only(tmp_path, delivery):
    store = IssueStore(tmp_path)
    row = earlier(item(8))
    stamp = row["date"].replace("-", "")
    store.claim("evening", stamp, "producer")
    # Use the same renderer and real checkpoint verification, no transport.
    early_eval = row["evaluation"].copy()

    def reply(req):
        if req["model"] == LUNA:
            return {"rows": [dict(early_eval, i=0)]}
        return dict(
            key=[1],
            deep=[dict(i=1, text="設備投資の前に受注見通しを確認する。")],
            summary=[
                dict(ids=[1], text="北浜工業の投資計画で供給余力が増す可能性がある。")
            ],
            insights=[],
            omit=[],
        )

    editor = ready(tmp_path / "isolated", Fake(reply))
    html, _, m = compose([row], [], editor)
    assert m["mode"] == "normal"
    from src.nikkei_local_state import atomic_json

    folder = tmp_path / "briefing"
    folder.mkdir()
    atomic_json(
        folder / f"evening-{stamp}.json", dict(summary=m, articles=audit([row]))
    )
    store.checkpoint("evening", stamp, "producer", html, m)
    store.update("evening", stamp, "producer", delivery=delivery)
    # Crash before any post-delivery hook. Page properties now point at today's edition.
    history, notes = delivered(tmp_path, DAY, "morning", [])
    assert notes[0]["delivery"] == delivery
    if delivery != "smtp_accepted":
        assert not history
        return
    assert history == delivered(tmp_path, DAY, "morning", [])[0]
    assert (
        len(history) == 1 and history[0]["revision"]["hash"] and not history[0]["body"]
    )
    today = dict(item(8), edition="morning", url=row["url"] + "?edition=next")
    rank([today], History(history), "morning")
    assert today["status"] == "DUPLICATE"
    store.checkpoint_path("evening", stamp).write_text("{}")
    with pytest.raises(ValueError, match="unverified"):
        delivered(tmp_path, DAY, "morning", [])


@pytest.mark.parametrize(
    "body,expected",
    [
        ("北浜工業は北浜州の車部品工場に投資する計画だ。", "DUPLICATE"),
        ("９日、北浜工業は北浜州の車部品工場に投資する計画だ。", "DUPLICATE"),
        ("関係会社は東浜商事、山風商事。", "DUPLICATE"),
        (
            "北浜工業は北浜州の車部品工場に投資する計画だ。\n日経の記事利用サービス",
            "DUPLICATE",
        ),
        ("北浜工業は車部品工場の契約を締結した。", "UPDATE"),
        ("北浜工業は設備を正式発注した。", "UPDATE"),
        ("北浜工業は工場を着工した。", "UPDATE"),
        ("北浜工業は新工場の稼働を開始した。", "UPDATE"),
        ("工場の投資計画を撤回した。", "UPDATE"),
        ("北浜工業は契約を締結する予定と表明した。", "DUPLICATE"),
        ("対象を拡大し、内陸部を新たに対象に追加した。", "UPDATE"),
        ("前報の投資額を訂正する。", "UPDATE"),
    ],
)
def test_issue_identity_and_updates(body, expected):
    old = earlier(item(7))
    x = dict(item(7, body=body), url=old["url"] + "?ref=latest")
    rank([x], History([old]), "evening")
    assert x["status"] == expected and x["prior_exposure"] == "index"
    if expected == "UPDATE":
        assert x["delta"] in body


def test_unavailable_history_and_window():
    a = item(3)
    for days, expected in [(9, "UNVERIFIED"), (10, "NEW"), (-1, "NEW")]:
        old = dict(earlier(a, days), body="")
        rank([a], History([old]), "evening")
        assert a["status"] == expected
    a = item(9, body="投資額を９億ドルに変更した。")
    rank([a], History([earlier(item(9, body="投資額は７億ドル。"))]), "evening")
    assert a["status"] == "UPDATE"


def test_distinct_response_and_sites():
    old = earlier(
        item(
            8, "西洋庁、北浜工業を禁輸対象に", "西洋庁は北浜工業を禁輸対象に指定した。"
        )
    )
    response = item(
        10,
        "禁輸対象の北浜工業が社内調査",
        "北浜工業は禁輸指定を受けて社内調査に着手した。",
    )
    other = item(
        11, "南川工業、禁輸対象の社内調査", "南川工業は禁輸指定について調査を開始した。"
    )
    other["evaluation"]["actor"] = "南川工業"
    first = item(12)
    second = item(
        13, "北浜工業、南原州で鋼板工場を増設", "北浜工業は南原州で鋼板工場を増設する。"
    )
    rank([response, other, first, second], History([old]), "evening")
    assert response["status"] == "UPDATE" and response["past"][0]["url"] == old["url"]
    assert other["status"] == "NEW"
    assert not any(x["group"] for x in (response, other, first, second))


@pytest.mark.parametrize(
    "title,raw,correct",
    [
        ("島産の果物、苗木不足で輸出管理", 0, 2),
        ("中央銀行が政策金利を据え置き", 3, 4),
        ("高裁、土地の賠償判決", 10, 9),
        ("北浜県で震度６弱、気象台が避難勧告", 8, 9),
        ("先端機器の禁輸対象を拡大", 6, 2),
        ("大浜製鉄名誉会長が論じる人口減", 0, 9),
        ("南島大学、鳥の飛行原理を解明", 6, 10),
        ("鋼管の輸出規制を強化", 0, 2),
        ("東浜製鉄所、電炉を新設", 0, 0),
    ],
)
def test_topics(title, raw, correct):
    a = item(1, title, title + "について発表した。")
    a["evaluation"]["category"] = raw
    features(a)
    assert a["category"] == CATEGORIES[correct]
    assert a["classification"]["original"] == raw
    assert a["evaluation"]["category"] == raw


def challenge():
    lead = "現地製造拠点を見直す動きが広がっている。"
    padding = "".join("地方の状況を説明する第" + str(i) + "段落。" for i in range(25))
    body = (
        lead
        + padding
        + "北浜工業は青葉州の車部品工場に73億円を投じる計画だ。山風電機は来年度に4億ユーロ以上で工場を増設する方針だ。"
        + padding * 2
    )
    assert body.index("73億円") == 425
    factory = item(1, "車部品各社、青葉州に新工場", body)
    science = item(
        2,
        "南島大学、昆虫の動きを解明",
        "南島大学は昆虫の移動と光の関係を初めて解明した。",
    )
    return factory, science


@pytest.mark.parametrize("reduced", [True, False])
def test_strategic_replacement(tmp_path, reduced):
    factory, science = challenge()

    def reply(req):
        if req["model"] == LUNA:
            return dict(
                rows=[
                    dict(
                        evaluation(i),
                        category=6,
                        actor="",
                        stage="観測報道",
                        points=[1] * 6 if not i else [23, 15, 4, 10, 5, 5],
                        fact="不明",
                        short="",
                    )
                    for i in range(2)
                ]
            )
        payload = json.loads(req["input"])
        ids = {t: i for i, t in payload["headlines"]}
        f, b = ids[factory["title"]], ids[science["title"]]
        assert payload["priority"] == [f] and payload["candidates"][0][0] == f
        return dict(
            key=[b],
            summary=[dict(ids=[b], text="昆虫の動きを解明したと報じた。")],
            deep=[dict(i=b, text="移動の条件が変われば観察方法も変わる。")],
            insights=[],
            omit=[dict(i=f, reason="unsupported")],
        )

    client = Fake(reply)
    editor = ready(tmp_path, client, 449 if reduced else 0)
    html, _, m = compose([factory, science], [], editor)
    assert m["mode"] in ("normal", "simple") and factory["decision"] == "TOP"
    assert science["decision"] != "TOP" and science["title"] not in m["subject"]
    for word in ("北浜工業", "山風電機", "73億円", "4億ユーロ以上", "計画", "方針"):
        assert word in html and word in client.calls[0]["input"]
    assert sum(c["model"] == SOL for c in client.calls) == int(not reduced)
    assert m["indexed"] == 2


def test_preserve_denial_and_offsets():
    a = item(
        5,
        "資源投資交渉、双方の主張に差",
        "青葉国はガス事業への投資を巡り合意したと主張した。"
        + "背景の説明。" * 90
        + "南原国は過去にこの合意を否定した。"
        + "現地の事情。" * 90,
    )
    sample_text, offsets = source_passage(a, 850)
    assert sample_text == "\n".join(a["body"][i:j] for i, j in offsets)
    assert len(sample_text) <= 850 and "否定" in sample_text and "主張" in sample_text
    features(a)
    assert all(x in grounded_fact(a) for x in ("主張", "否定"))


def test_missing_attempts_are_not_scores(tmp_path):
    a = item(1)
    b = item(2, "車部品の工場を新設")
    c = item(3, "未処理の紙面")
    r = dict(a, status="existing_in_notion")
    inventory = [r, dict(b, status="failed_empty", source="fetch_failed")]
    trace, gaps = reconcile(
        [a],
        [a],
        [a, a, b, c],
        inventory,
        [dict(b, status="failed", failure_reason="too_short")],
        dict(fetch_failed_count=1, remaining_unattempted_count=1),
    )
    assert len(trace["stages"]) == 1 and trace["unattempted"] == [ident(c["url"])]
    assert len(trace["link_duplicates"]) == 1 and gaps[0]["important"]
    editor = ready(tmp_path, Fake())
    editor.gaps = gaps
    html, _, m = compose([a], [], editor, failed=1)
    assert m["indexed"] == 1 and "本文未取得・未評価" in html
    assert "本文不足" in html and "未試行" in html and b["url"] in html
    assert len(BeautifulSoup(html, "html.parser").select("table.idx tr")) == 1
    validate(html, [a], gaps)
    with pytest.raises(ValueError):
        reconcile([a], [a], [a, b], inventory, [], dict(fetch_failed_count=0))


@pytest.mark.parametrize(
    "value,source",
    [
        (
            "晴海工業は68億円を投じる。",
            "晴海工業は52億円を投じる。砂丘電機は68億円を投じる。",
        ),
        ("前年比7%増えた。", "売上高は前期比7%増えた。前年比は横ばい。"),
        ("投資額は2億ユーロだ。", "投資額は2億ユーロを検討している。"),
        ("建設会社は着工した。", "建設会社は着工したとの報道を否定した。"),
    ],
)
def test_sentence_boundaries(value, source):
    assert not supported(value, source)


def test_same_id_first_and_replay_protected(tmp_path):
    factory, science = challenge()
    factory["edition"] = "morning"
    other = [
        earlier(
            dict(
                factory,
                page_id=f"{n:032x}",
                url=sample(n)["url"],
                title=factory["title"] + str(n),
                body="",
            )
        )
        for n in range(30, 50)
    ]
    prev = earlier(dict(factory, body=""))
    prev["page_id"] = f"{91:032x}"
    seen = []

    def load(pid):
        seen.append(pid)
        return factory["body"]

    def reply(req):
        if req["model"] == LUNA:
            return dict(rows=[dict(evaluation(), fact=factory["body"][:20])])
        raise AssertionError("duplicate only")

    _, _, m = compose(
        [factory], other + [prev], ready(tmp_path, Fake(reply)), load=load
    )
    assert seen[0] == prev["page_id"] and len(seen) <= 12
    assert factory["status"] == "DUPLICATE" and m["indexed"] == 1 and not m["top"]


def test_duplicate_not_reinstated_by_sol(tmp_path):
    a = item(8)
    b = item(
        9, "屋島工業、新工場を発表", "屋島工業は部品の製造を担う新工場を発表した。"
    )
    scored = [dict(x["evaluation"], i=i) for i, x in enumerate([a, b])]

    def reply(req):
        if req["model"] == LUNA:
            return dict(rows=scored)
        payload = json.loads(req["input"])
        duplicate = next(i for i, t in payload["headlines"] if t == a["title"])
        assert duplicate in payload["exclude"]
        return dict(key=[duplicate], summary=[], deep=[], insights=[], omit=[])

    for j, spent in enumerate([0, 449]):
        html, _, m = compose(
            [a, b], [earlier(a)], ready(tmp_path / str(j), Fake(reply), spent)
        )
        assert a["decision"] == "索引" and m["mode"] == (
            "blocked" if not j else "simple"
        )
        assert a["title"] not in html.split("<!--article-index-->")[0]


def test_history_link_and_safety(tmp_path):
    a = item(
        10,
        "北浜工業、禁輸リスト受け社内調査",
        "北浜工業は禁輸リストへの追加を受け社内調査を開始した。",
    )
    old = earlier(
        item(11, "北浜工業を禁輸対象に指定", "沿岸国は北浜工業を禁輸対象に指定した。")
    )
    b = item(12, "青波県で津波警報", "青波県で津波警報が継続中で避難が必要だ。")
    scored = [dict(x["evaluation"], i=i) for i, x in enumerate([a, b])]

    def reply(req):
        assert req["model"] == LUNA
        return dict(rows=scored)

    html, _, m = compose([a, b], [old, earlier(b)], ready(tmp_path, Fake(reply), 449))
    assert a["status"] == "UPDATE" and a["decision"] == "TOP"
    assert old["url"] in html and "前報" in html and "安全上の再注意" in html
    assert b["decision"] == "索引" and m["indexed"] == 2


def test_status_backfill_and_link_integrity():
    a = item(21)
    reuse = dict(a, status="existing_in_notion")
    trace, gaps = reconcile(
        [a],
        [a],
        [a],
        [reuse, dict(a, status="backfilled_existing")],
        [],
        dict(fetch_failed_count=0),
    )
    assert list(trace["stages"].values()) == ["backfilled_existing"] and not gaps
    for bad in [dict(a, edition="morning"), dict(a, issue_date="20401012")]:
        with pytest.raises(ValueError):
            reconcile([a], [a], [bad], [reuse], [], dict(fetch_failed_count=0))


def test_weak_cues_not_promoted():
    for label in ("青葉州の歴史", "経済団体の会長に就任", "企業の設備投資は横ばい"):
        a = item(13, label, "青葉州の設備投資を巡り元会長が一般的な見解を述べた。")
        features(a)
        assert not a["direct"]


def test_ordering_and_synthetic_index(tmp_path):
    # Check arbitrary small and large editions without invoking the production adapter.
    for n in [38, 61]:
        items = [
            item(
                i,
                f"連載第{i}回　地域を訪ねて",
                f"青葉地区の第{i}街区で工芸品の展示を始めた。",
            )
            for i in range(n)
        ]
        editor = ready(tmp_path / str(n), Fake(), 450)
        editor.gaps = [
            dict(
                url=sample(500)["url"],
                title="大雪で通行止め",
                important=True,
                reason="本文なし",
            )
        ]
        html, _, m = compose(items, [], editor)
        assert m["mode"] == "index" and m["indexed"] == n
        mail = message(html, 6000)
        attachment = next(mail.iter_attachments()).get_payload(decode=True).decode()
        assert "大雪で通行止め" in attachment and "本文未取得・未評価" in attachment
        assert len(BeautifulSoup(attachment, "html.parser").select("table.idx tr")) == n


def test_reformatted_values_and_new_sites():
    old = earlier(item(8, body="北浜工業は投資額を5億円とした。"))
    current = item(8, body="北浜工業は投資額を５０，０００万円とした。")
    rank([current], History([old]), "evening")
    assert current["status"] == "DUPLICATE"
    a = item(
        18,
        "北浜工業、西浜工場で電池を増産",
        "北浜工業は西浜工場で電池の能力増強を計画した。",
    )
    b = item(
        19,
        "北浜工業、南浜工場で電池を増産",
        "北浜工業は南浜工場で電池の能力増強を計画した。",
    )
    rank([a, b], History([earlier(a)]), "evening")
    assert b["status"] == "NEW"
    rank([a, b], History([]), "evening")
    assert not a["group"] and not b["group"]


def test_editorial_replacement_with_remaining_analysis(tmp_path):
    factory, science = challenge()
    finance = item(
        5, "北浜中央銀行が金利を変更", "北浜中央銀行は国内の政策金利を引き上げた。"
    )

    def reply(req):
        if req["model"] == LUNA:
            return dict(
                rows=[
                    dict(
                        evaluation(i),
                        actor="",
                        stage="正式発表",
                        points=[1] * 6 if not i else [24, 14, 5, 12, 5, 6],
                        fact="不明",
                        short="",
                    )
                    for i in range(3)
                ]
            )
        ids = {title: i for i, title in json.loads(req["input"])["headlines"]}
        f, b, m = [ids[a["title"]] for a in (factory, science, finance)]
        return dict(
            key=[b, m],
            summary=[dict(ids=[m], text="政策金利の上昇で資本コストの前提が変わる。")],
            deep=[dict(i=m, text="借換期に入るなら長期資金の見積もりを取り直す。")],
            insights=[dict(ids=[b, m], text="観察条件が変わる。")],
            omit=[dict(i=f, reason="other")],
        )

    client = Fake(reply)
    html, _, summary = compose([factory, science, finance], [], ready(tmp_path, client))
    assert summary["mode"] == "normal"
    assert finance["decision"] == factory["decision"] == "TOP"
    assert science["decision"] != "TOP"
    assert not summary["insights"] and "観察条件" not in html
    assert summary["trace"]["final_key"] == [factory["rank"], finance["rank"]]
    assert len(client.calls) == 2


def test_paper_identity_and_exclusion():
    a = item(6)
    a["url"] = a["url"].replace(
        "/article/", "/paper/" + DAY.replace("-", "") + "E101/XY9000/article/"
    )
    old = item(7)
    result, _ = reconcile(
        [a],
        [a],
        [a],
        [dict(a, status="fetched_new")],
        [],
        {"fetch_failed_count": 0},
        [old],
    )
    assert result["pre_excluded"] == [ident(old["url"])]
    for url in (a["url"].replace("E101", "M101"), a["url"].replace("0308", "0307")):
        with pytest.raises(ValueError, match="paper_issue"):
            reconcile(
                [a],
                [a],
                [dict(a, url=url)],
                [dict(a, status="fetched_new")],
                [],
                {"fetch_failed_count": 0},
            )
    with pytest.raises(ValueError, match="fetch_count"):
        reconcile(
            [a],
            [a],
            [],
            [
                dict(a, status="fetched_new"),
                dict(old, source="fetch_failed", status="failed"),
            ],
            [dict(item(8), status="failed")],
            {"fetch_failed_count": 2},
        )


def test_mocked_issue_audit_and_recovery(tmp_path, monkeypatch):
    from src import nikkei_briefing as stage

    state = tmp_path / "state"
    logs = tmp_path / "logs"
    logs.mkdir()
    (tmp_path / ".migration-private").touch()
    (state / "briefing").mkdir(parents=True)
    store = IssueStore(state)
    stamp = DAY.replace("-", "")
    monkeypatch.setenv("NIKKEI_TARGET_DATE", stamp)
    monkeypatch.setenv("NIKKEI_LOCAL_STATE", str(state))
    monkeypatch.setenv("NIKKEI_SEND_FINAL_REPORT_MAIL", "false")
    monkeypatch.setattr(stage, "config", lambda: {"enabled": True, "history_days": 9})
    monkeypatch.setattr(
        stage, "get_body", lambda *_: pytest.fail("mutable predecessor")
    )
    for ed in ("morning", "evening"):
        a = dict(sample(0), edition=ed, date=DAY, issue_date=stamp)
        client = Fake()
        editor = ready(tmp_path / ed, client)
        monkeypatch.setattr(stage, "Editor", lambda *args, **kw: editor)
        monkeypatch.setattr(stage, "library", lambda *args: ([a], []))
        monkeypatch.setenv("NIKKEI_EDITION", ed)
        for name, val in {
            "issue_article_links": [a],
            "issue_run_inventory": [dict(a, status="fetched_new")],
            "fetch_summary": {"fetch_failed_count": 0},
        }.items():
            (logs / f"nikkei_{name}.json").write_text(json.dumps(val))
        assert stage.run_stage(logs, [a]) == 0
        audit = json.loads((state / "briefing" / f"{ed}-{stamp}.json").read_bytes())
        row = audit["articles"][a["page_id"]]
        assert row["article_id"] == ident(a["url"]) and "body" not in row
        assert audit["summary"]["capture"]["index"] == [row["article_id"]]
        if ed == "morning":
            store.claim(ed, stamp, "producer")
            summary = audit["summary"]
            store.checkpoint(
                ed,
                stamp,
                "producer",
                (logs / "nikkei_final_report.html").read_bytes().decode(),
                summary,
            )
            store.update(ed, stamp, "producer", delivery="smtp_accepted")
        else:
            assert row["status"] == "DUPLICATE" and row["decision"] == "索引"
            assert len(client.calls) == 1


def test_empty_analysis_cannot_be_downgraded(tmp_path):
    a = item(8)
    ev = a["evaluation"].copy()

    def reply(req):
        if req["model"] == LUNA:
            return {"rows": [ev]}
        return dict(key=[], deep=[], summary=[], insights=[], omit=[])

    _, _, m = compose([a], [], ready(tmp_path, Fake(reply)))
    assert m["mode"] == "blocked" and not m["final_report_gpt_success"]


def test_short_output_does_not_trigger_retry(tmp_path):
    from types import SimpleNamespace

    class Capped(Fake):
        def create(self, **kw):
            res = super().create(**kw)
            if kw["model"] == SOL:
                assert 750 <= kw["max_output_tokens"] < 1950
                res.status = "incomplete"
                res.incomplete_details = SimpleNamespace(reason="max_output_tokens")
                res.usage.output_tokens = kw["max_output_tokens"]
            return res

    client = Capped()
    editor = ready(tmp_path, client, 276)
    end = editor.journal.clock().replace(day=31, hour=16)
    editor.journal.clock = lambda: end
    _, _, m = compose([sample()], [], editor)
    assert m["mode"] == "blocked" and m["analysis_trimmed"]
    assert len(client.calls) == 2 and m["usage"][-1]["validation"] == "output_limit"
    assert m["budget"]["tracked_spend"] <= 450 and m["budget"]["reserved"] == 0


def test_prompt_cache_generation(tmp_path, monkeypatch):
    from src import nikkei_editor

    client = Fake()
    for index in range(3):
        if index == 2:
            monkeypatch.setattr(
                nikkei_editor,
                "SCREEN",
                nikkei_editor.SCREEN + "\n意味の違いを確認する。",
            )
        editor = ready(tmp_path, client)
        a = sample()
        editor.screen([a])
        assert a["screen_origin"] == ("cache" if index == 1 else "primary")
    assert len(client.calls) == 2


def test_cross_story_evidence():
    from src.nikkei_review import independent_insight

    rows = [
        item(1),
        item(2, "金利高で借換負担", "資金調達のコストを見直す。"),
        challenge()[1],
    ]
    for a in rows:
        features(a)
        a["detail"] = {"fact": a["body"]}
    text = "工場の増設が続けば資金コストが上がる局面で投資採算を見直す。"
    assert independent_insight(rows[:2], text)
    assert not independent_insight(rows, text)
    assert not independent_insight([rows[0], rows[0]], text)


def test_disputed_claim_cannot_be_subject():
    from src.nikkei_analysis import safe

    a = item(
        12,
        "湾岸計画の交渉再開",
        "北浜工業は投資で合意したと主張した。"
        + "交渉は続く。" * 80
        + "山風電機は合意を否定した。",
    )
    features(a)
    assert not safe(a, "北浜工業は投資で合意")
    assert not supported("工事費は5億円。", "工事費は5億円以上。")
    assert not supported(
        "カナエは建造費を5億円とした。", "タカハマは建造費を5億円とした。"
    )


def test_existing_page_failed_refill_counted_once(tmp_path):
    a = item(6, body="")
    b = item(9, "島内の工芸展", "今年も地域の伝統工芸の展覧会が開かれた。")
    row = dict(
        a,
        status="existing_in_notion",
        source="fetch_failed",
        fetch_status="failed_timeout",
    )
    inventory = [row, dict(b, status="fetched_new")]
    failed = [dict(a, status="failed", failure_reason="timeout")]
    fetch = dict(fetch_failed_count=1)
    trace, gaps = reconcile([a, b], [a, b], [a, b], inventory, failed, fetch)
    assert trace["failed_backfills"] == trace["failed"] == [ident(a["url"])]
    assert len(gaps) == 1 and "保存済み・本文補完失敗・時間切れ" in gaps[0]["reason"]
    editor = ready(tmp_path, Fake(), 450)
    editor.gaps = gaps
    html, _, m = compose(
        [a, b], [], editor, fetch["fetch_failed_count"] - len(trace["failed_backfills"])
    )
    assert m["body_failed"] == 1 and m["acquired"] == m["indexed"] == 2
    assert "保存記事数に含みません" not in html
    with pytest.raises(ValueError, match="inventory_page_mismatch"):
        reconcile(
            [a, b],
            [a, b],
            [a, b],
            inventory,
            [dict(failed[0], page_id=b["page_id"])],
            fetch,
        )
    with pytest.raises(ValueError, match="ambiguous_attempt"):
        reconcile(
            [a, b],
            [a, b],
            [a, b],
            [dict(row, source="notion_existing"), inventory[1]],
            failed,
            fetch,
        )


@pytest.mark.parametrize(
    "problem", ["source_ids", "count", "duplicate_analysis", "unsupported"]
)
def test_invalid_annotations_quarantined_after_valid_key(tmp_path, problem):
    from test_nikkei_budget import answer

    def reply(req):
        result = answer(req)
        if req["model"] == SOL:
            if problem == "source_ids":
                result["insights"] = [dict(ids=[1, 55], text="裏付けのない記述。")]
            if problem == "count":
                result["summary"] = result["summary"] * 4
            if problem == "duplicate_analysis":
                result["deep"].append(
                    dict(i=1, text="追加投資の前に調達条件を確認する。")
                )
            if problem == "unsupported":
                result["deep"] = [dict(i=1, text="追加金額は875億円だ。")]
        return result

    fake = Fake(reply)
    html, mail, summary = compose([sample()], [], ready(tmp_path, fake))
    assert summary["mode"] == "simple" and summary["reason"] == "analysis_unverified"
    assert summary["trace"]["annotation_error"] == problem
    assert (
        summary["top"] == 1
        and summary["indexed"] == 1
        and not summary["final_report_gpt_success"]
    )
    assert summary["summary"] == summary["insights"] == []
    assert "簡易版" in html and "検証" in html and sample()["body"] in html
    assert (
        "裏付けのない" not in html
        and "875億" not in html
        and "Executive Summary" not in html
    )
    assert len(fake.calls) == 2


def test_bad_selection_still_stops(tmp_path):
    from test_nikkei_budget import answer

    def reply(req):
        data = answer(req)
        if req["model"] == SOL:
            data["key"] = [1001]
        return data

    _, _, m = compose([sample()], [], ready(tmp_path, Fake(reply)))
    assert m["mode"] == "blocked" and m["reason"] == "analysis_failure"
    assert m["trace"]["selection_error"] == "key_ids"


def test_verified_simple_report_keeps_unavailable_unselected_article_in_index(tmp_path):
    from test_nikkei_budget import answer

    def reply(req):
        result = answer(req)
        if req["model"] == LUNA:
            for row in result["rows"]:
                if row["i"] == 1:
                    row.update(points=[0, 0, 0, 0, 0, 0], urgent=False,
                               fact="", short="", actor="", event="", why="見出しのみ")
        else:
            result["deep"] = [dict(i=1, text="追加金額は875億円だ。")]
        return result

    missing = dict(sample(1), title="地域の工芸展", body="")
    html, _, report = compose([sample(), missing], [], ready(tmp_path, Fake(reply)))
    assert report["mode"] == "simple" and report["reason"] == "analysis_unverified"
    assert report["indexed"] == 2 and report["body_failed"] == 1
    assert report["top"] == 1 and "875億" not in html


@pytest.mark.parametrize("failure", ["analysis", "screen", "body"])
def test_delivery_keeps_saved_articles_when_editorial_checks_fail(tmp_path, failure):
    from test_nikkei_budget import answer

    def reply(req):
        if failure == "screen":
            return "{}"
        result = answer(req)
        if req["model"] == SOL:
            result["key"] = [1001]
        return result

    row = sample()
    if failure == "body":
        row["body"] = ""
    client = Fake(reply)
    html, mail, summary = compose([row], [], ready(tmp_path, client), delivery=True)
    assert summary["mode"] in ("simple", "index")
    assert summary["fallback_used"] and not summary["final_report_gpt_success"]
    assert summary["indexed"] == 1 and row["url"] in html
    assert "配信停止" not in html and mail.get_body(("plain",))
    if failure == "body":
        assert summary["body_failed"] == 1 and not client.calls


def test_report_stage_delivers_when_body_coverage_is_low(tmp_path, monkeypatch):
    from src import nikkei_briefing as stage

    state = tmp_path / "state"
    logs = tmp_path / "logs"
    logs.mkdir()
    (tmp_path / ".migration-private").touch()
    (state / "briefing").mkdir(parents=True)
    IssueStore(state)
    stamp = DAY.replace("-", "")
    a = dict(sample(0), date=DAY, issue_date=stamp, body="")
    monkeypatch.setenv("NIKKEI_TARGET_DATE", stamp)
    monkeypatch.setenv("NIKKEI_LOCAL_STATE", str(state))
    monkeypatch.setenv("NIKKEI_SEND_FINAL_REPORT_MAIL", "false")
    monkeypatch.setenv("NIKKEI_EDITION", a["edition"])
    monkeypatch.setattr(stage, "config", lambda: {"enabled": True, "history_days": 9})
    monkeypatch.setattr(stage, "library", lambda *args: ([a], []))
    editor = ready(tmp_path / "cache", Fake())
    monkeypatch.setattr(stage, "Editor", lambda *args, **kw: editor)
    for name, val in {
        "issue_article_links": [a],
        "issue_run_inventory": [dict(a, status="existing_in_notion")],
        "fetch_summary": {"fetch_failed_count": 0},
    }.items():
        (logs / f"nikkei_{name}.json").write_text(json.dumps(val), encoding="utf8")

    assert stage.run_stage(logs, [a]) == 0
    summary = json.loads((logs / "nikkei_final_report_summary.json").read_text(encoding="utf8"))
    assert summary["mode"] == "index" and summary["body_failed"] == 1
    assert summary["verified_reduction"] and summary["indexed"] == 1
    assert not editor.client.calls


def test_delivery_keeps_index_if_screen_cache_cannot_be_read(tmp_path, monkeypatch):
    editor = ready(tmp_path, Fake())

    def invalid_cache(_items):
        raise ValueError("screen_schema")

    monkeypatch.setattr(editor, "screen", invalid_cache)
    html, _, summary = compose([sample()], [], editor, delivery=True)
    assert summary["mode"] == "index" and summary["reason"] == "screen_failure"
    assert summary["indexed"] == 1 and "配信停止" not in html
    assert not editor.client.calls


def test_rights_notice_is_not_a_fact():
    from src.nikkei_analysis import editorial_body

    banner = "企業での記事共有や会議資料への転載・複製、注文印刷などをご希望の方は、リンク先をご覧ください。"
    original = item(1)
    annotated = dict(original, body=banner + "\n\n" + original["body"])
    sample_text, offsets = source_passage(annotated, 850)
    assert sample_text == original["body"]
    assert sample_text == annotated["body"][slice(*offsets[0])]
    features(annotated)
    features(original)
    assert annotated["revision"] == original["revision"]
    assert banner not in grounded_fact(annotated)
    quoted = "社員は「" + banner + "」と説明した。"
    assert editorial_body(quoted) == quoted
