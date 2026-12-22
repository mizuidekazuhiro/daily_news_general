import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from types import SimpleNamespace as NS
import pytest
from src.nikkei_budget import Journal, JPY, JST, LUNA, SOL, cost
from src.nikkei_editor import CATEGORIES, Editor, config, excerpt, request, digest
from src.nikkei_briefing import compose
from src.nikkei_analysis import supported, safe
from src.nikkei_ranking import rank, History


def sample(i=0):
    return dict(
        page_id=f"{i:032x}",
        notion_url=f"https://www.notion.so/{i:032x}",
        url=f"https://www.nikkei.com/article/ABC{i:08d}/",
        edition="evening",
        date="2026-12-18",
        title=f"工場{i}の新設を発表",
        body=f"東西工業が工場{i}を新設すると発表した。",
        legacy=-2,
    )


def evaluation(i=0):
    return dict(
        i=i,
        category=3,
        urgent=True,
        actor="東西工業",
        region="",
        event=f"工場{i}",
        stage="正式発表",
        points=[18, 18, 15, 10, 5, 7],
        why="供給増",
        fact=sample(i)["body"],
        short="東西工業が新設",
        discovery="",
    )


def answer(req):
    data = json.loads(req["input"])
    if req["model"] == LUNA:
        return dict(rows=[evaluation(i) for i, _, _ in data])
    return dict(
        key=[1],
        deep=[dict(i=1, text="工場の新設で供給余力が増せば価格交渉が変わる。")],
        summary=[dict(ids=[1], text="東西工業の新設で調達先が増え得る。")],
        insights=[],
    )


class Fake:
    def __init__(self, reply=answer):
        self.calls = []
        self.reply = reply
        self.responses = self

    def with_options(self, **kwargs):
        assert kwargs == dict(max_retries=0)
        return self

    def create(self, **kw):
        self.calls.append(kw)
        data = self.reply(kw)
        return NS(
            model=kw["model"],
            service_tier="default",
            status="completed",
            usage=NS(
                input_tokens=500,
                output_tokens=100,
                input_tokens_details=NS(cached_tokens=0, cache_write_tokens=0),
                output_tokens_details=NS(reasoning_tokens=20),
            ),
            output_text=data if isinstance(data, str) else json.dumps(data),
        )


def ready(path, client, spent=0, **options):
    e = Editor(path / "cache", dict(config(), **options), client)
    e.journal.clock = lambda: datetime(2026, 12, 18, 15, tzinfo=JST)
    if not e.journal.path.exists():
        e.journal.initialize(
            "2026-12", dict(legacy=spent * JPY, tests=0), exclusive=True
        )
    return e


def test_budget_modes_and_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("NIKKEI_FINAL_REPORT_MODEL", "other")
    for spent, mode, n in [(0, "normal", 2), (449, "simple", 1), (450, "index", 0)]:
        path = tmp_path / str(spent)
        client = Fake()
        editor = ready(path, client, spent)
        html, msg, m = compose([sample()], [], editor)
        assert (m["mode"], len(client.calls)) == (mode, n)
        assert m["budget"]["spent"] == pytest.approx(
            spent + sum(cost(r["model"], 500, 100) for r in client.calls) / JPY
        )
        if n:
            assert client.calls[0]["model"] == LUNA
            assert client.calls[0]["reasoning"]["effort"] == "none"
        if n == 2:
            assert client.calls[-1]["model"] == SOL
            assert client.calls[-1]["reasoning"]["effort"] == "low"
            assert "Executive Summary" in html
        if not n:
            assert "予算制限・AI分析なし" in html
        assert all(
            r["store"] is False
            and r["text"]["format"]["strict"]
            and r["prompt_cache_options"] == {"mode": "explicit"}
            for r in client.calls
        )
        again = ready(path, client)
        compose([sample()], [], again)
        assert len(client.calls) == n
        again.cache.unlink()
        assert ready(path, client).balance()["spent"] == m["budget"]["spent"]


@pytest.mark.parametrize(
    "failure", ["", "null", "{", "{}", '{"rows":[]}', TimeoutError()]
)
def test_no_retry_or_silent_fallback(tmp_path, failure):
    def reply(req):
        if isinstance(failure, Exception):
            raise failure
        return failure

    client = Fake(reply)
    e = ready(tmp_path, client)
    a = sample()
    _, _, m = compose([a], [], e)
    assert m["mode"] == "blocked" and len(client.calls) == 1 and a["score"] is None
    assert (ready(tmp_path, client).balance()["reserved"] > 0) == isinstance(
        failure, Exception
    )


def test_screen_batch_recovery(tmp_path):
    # One complete batch, one output cutoff, two with an invalid axis or category.
    class Mixed(Fake):
        def create(self, **kw):
            response = super().create(**kw)
            batch = json.loads(kw["input"])
            first = batch[0][1]
            if (
                "axes"
                in kw["text"]["format"]["schema"]["properties"]["rows"]["items"][
                    "properties"
                ]
            ):
                rows = answer(kw)["rows"]
                for row in rows:
                    row["axes"] = dict(zip("abcdef", row.pop("points")))
                response.output_text = json.dumps({"rows": rows})
            elif first == sample(12)["title"]:
                response.status = "incomplete"
                response.incomplete_details = NS(reason="max_output_tokens")
                response.usage.output_tokens = kw["max_output_tokens"]
                response.output_text = "{"
            elif first in (sample(24)["title"], sample(36)["title"]):
                rows = answer(kw)["rows"]
                if first == sample(24)["title"]:
                    rows[-1]["points"][-1] = 11
                else:
                    rows[-1]["category"] = 11
                response.output_text = json.dumps({"rows": rows})
            return response

    cl = Mixed()
    e = ready(tmp_path, cl)
    items = [sample(i) for i in range(44)]
    e.screen(items)
    assert e.mode == "normal" and all("evaluation" in a for a in items)
    assert sorted(len(json.loads(r["input"])) for r in cl.calls) == [
        2,
        6,
        6,
        8,
        12,
        12,
        12,
    ]
    assert all(r["model"] == LUNA for r in cl.calls)
    for req in cl.calls:
        props = req["text"]["format"]["schema"]["properties"]["rows"]["items"][
            "properties"
        ]
        assert props["category"]["enum"] == list(range(len(CATEGORIES)))
        for i, name in enumerate(CATEGORIES):
            assert f"{i}={name}" in req["instructions"]
    assert {u.get("validation") for u in e.usage} >= {
        "screen_points",
        "screen_category",
        "output_limit",
    }
    assert e.balance()["reserved"] == 0
    assert e.balance()["spent"] == pytest.approx(sum(u["cost"] for u in e.usage))
    restarted = ready(tmp_path, cl)
    restarted.screen([sample(i) for i in range(44)])
    assert restarted.hits == 44 and len(cl.calls) == 7


def test_refuse_bad_repair_and_preserve_valid_rows(tmp_path):
    def bad(req):
        rows = answer(req)["rows"]
        rows[-1]["points"][0] = 26
        return dict(rows=rows)

    cl = Fake(bad)
    items = [sample(i) for i in range(3)]
    e = ready(tmp_path, cl)
    e.screen(items)
    assert e.mode == "blocked" and len(cl.calls) == 2
    assert ["evaluation" in a for a in items] == [True, True, False]
    assert e.balance()["reserved"] == 0
    e = ready(tmp_path / "limited", Fake(bad), max_calls=1)
    e.screen([sample()])
    assert e.mode == "blocked" and len(e.usage) == 1


def test_invalid_id_and_capacity(tmp_path):
    cl = Fake(
        lambda req: answer(req) if req["model"] == LUNA else dict(answer(req), key=[99])
    )
    assert compose([sample()], [], ready(tmp_path, cl))[2]["mode"] == "blocked"
    cl = Fake()
    assert (
        compose(
            [sample(i) for i in range(13)],
            [],
            ready(tmp_path / "limit", cl, max_calls=1),
        )[2]["mode"]
        == "blocked"
    )
    assert not cl.calls
    assert "ただし" in excerpt("あ" * 900 + "ただし未定" + "い" * 900, 850)

    def key(model=LUNA, p="a", d="x", effort="low", schema=None):
        return digest(request(model, p, d, effort, schema or {}))

    assert (
        len(
            {
                key(),
                key(SOL),
                key(p="b"),
                key(d="y"),
                key(effort="none"),
                key(schema={"new": True}),
            }
        )
        == 6
    )
    with pytest.raises(ValueError):
        key(SOL, effort="none")


def test_concurrent_unknown_rollover_and_corruption(tmp_path):
    e = ready(tmp_path, Fake(), 449)
    j = e.journal
    with pytest.raises(FileExistsError):
        j.initialize("2026-12", dict(legacy=0, tests=0), exclusive=True)
    with ThreadPoolExecutor(4) as pool:
        holds = [
            h
            for result, _ in pool.map(
                lambda _: j.reserve(LUNA, [(30000, 2500)]), range(8)
            )
            for h in result
        ]
    assert len(holds) == 1
    j.authorize(holds[0])
    with pytest.raises(ValueError):
        j.authorize(holds[0])
    assert ready(tmp_path, Fake()).balance()["reserved"] > 0
    j.clock = lambda: datetime(2027, 1, 1, tzinfo=JST)
    assert j.snapshot()["remaining"] == 450
    with pytest.raises(ValueError):
        j.authorize(holds[0])
    j.path.write_bytes(b"broken")
    assert compose([sample()], [], e)[2]["mode"] == "blocked" and not e.client.calls


def test_all_or_zero(tmp_path):
    e = ready(tmp_path, Fake(), 449)
    assert not e.journal.reserve(LUNA, [(30000, 2500)] * 2)[0]
    assert e.balance()["reserved"] == 0
    assert not e.journal.reserve(SOL, [(8000, 1500)])[0]
    assert not e.client.calls


def test_industry_neutral_and_distinct():
    items = [
        dict(sample(i), title=t, evaluation=dict(evaluation(i), urgent=False))
        for i, t in enumerate(
            [
                "製鉄所の電炉新設",
                "薬品工場の新設",
                "東西工業の大阪工場で鋼板を製造",
                "東西工業の神戸工場で厚板を製造",
            ]
        )
    ]
    rank(items, History([]), "evening")
    assert len({a["score"] for a in items}) == 1 and not any(a["group"] for a in items)


@pytest.mark.parametrize(
    ("src", "wrong"),
    [
        ("融資を協議中", "融資した"),
        ("署名すれば成立する法案", "法案は成立した"),
        ("投資家の見通し", "市場の総意"),
        ("生産は年産5万トン", "生産は月産5万トン"),
        ("工場の着工を否定", "工場は着工"),
        ("契約額は3億ドル", "契約額は3億円"),
    ],
)
def test_provenance(src, wrong):
    assert not supported(wrong, src)


def test_tags_unchanged(tmp_path, monkeypatch):
    from scripts.nikkei_update_notion_scores import build_props_payload
    from src.classifiers.saved_article_classification import (
        classify_article,
        classification_properties,
        NOTION_FIELDS,
    )
    import requests

    monkeypatch.setattr(
        requests, "request", lambda *a, **k: pytest.fail("unexpected write")
    )
    schema = {k: {"type": v} for k, v in NOTION_FIELDS.items()}
    schema.update(
        {
            k: {"type": "multi_select"}
            for k in [
                "Tags",
                "Country Tags",
                "Sector Tags",
                "Importance Tags",
                "Parallel",
            ]
        }
    )
    schema["Importance Score"] = {"type": "number"}

    def payload(a):
        current = {"Parallel": {"multi_select": [{"name": "protected"}]}}
        classification = classify_article(a["title"], a["body"]).as_record()
        return build_props_payload(a, schema, set()) | classification_properties(
            classification, schema, current
        )

    for i, (client, spent) in enumerate(
        [(Fake(), 0), (Fake(lambda r: ""), 0), (Fake(), 450)]
    ):
        rows = [
            dict(
                sample(j),
                tags=["A", "B"] if j else [],
                country_tags=["日本"],
                importance_score=-2,
                matched_rules=["Rule"],
                Parallel=["protected"],
            )
            for j in range(3)
        ]
        before = [payload(a) for a in rows]
        for _ in range(2):
            compose(
                rows,
                [dict(sample(2), edition="morning")],
                ready(tmp_path / str(i), client, spent),
            )
            assert [payload(a) for a in rows] == before
            assert all(a["Parallel"] == ["protected"] for a in rows)
            assert all("Parallel" not in props for props in before)


def month(path, articles, issues):
    today = [datetime(2026, 12, 1, 6, tzinfo=JST)]
    journal = Journal(path, lambda: today[0])
    journal.initialize("2026-12", {"legacy": 0, "tests": 0}, exclusive=True)
    counts = {"normal": 0, "simple": 0, "index": 0, "short": 0}
    total = 0
    for i in range(issues):
        day = i * 31 // issues + 1
        today[0] = today[0].replace(
            day=day, hour=15 if i and (i - 1) * 31 // issues + 1 == day else 6
        )
        n = (i + 1) * articles // issues - total
        total += n
        sizes = [min(12, n - k) for k in range(0, n, 12)]
        holds, _ = journal.reserve(
            LUNA, [(3200 * s + 4200, 360 * s + 160) for s in sizes], articles=n
        )
        if not holds:
            counts["index"] += 1
            continue
        assert len(holds) == len(sizes)
        assert journal.snapshot()["remaining"] >= 0
        for h, s in zip(holds, sizes):
            journal.authorize(h)
            journal.settle(h, 1000 * s, 160 * s)
        holds, _ = journal.reserve(SOL, [(19600, 1950)])
        if not holds:
            counts["simple"] += 1
            continue
        h = holds[0]
        snap = journal.snapshot()
        assert snap["spent"] + snap["reserved"] <= 450
        journal.authorize(h)
        journal.settle(h, 6000, min(1500, h[4]))
        counts["short"] += int(h[4] < 1500)
        counts["normal"] += 1
    snap = journal.snapshot()
    assert snap["spent"] <= 450 and not snap["reserved"]
    return counts, snap["spent"]


@pytest.mark.parametrize("articles,issues", [(4600, 47), (5980, 47), (6076, 62)])
def test_month(tmp_path, articles, issues):
    counts, spent = month(tmp_path / "month.sqlite", articles, issues)
    print(articles, issues, counts, spent)
    if articles == 4600:
        assert counts["normal"] >= 45


def test_edition_recovery_and_discovery(tmp_path):
    # Synthetic challenge: deliberately low first-pass score, one known negative.
    titles = [
        "中央銀行が政策金利を引き上げ決定",
        "自動車禁止法案が議会を通過",
        "造船能力不足との見方",
        "株式相場とAI設備投資",
        "伝統工芸の保存技術",
    ]
    facts = [
        "中央銀行は政策金利の引き上げを決定した。",
        "議会で法案が通過し署名すれば成立する。",
        "造船会社の社長は能力が不足するとの見方を示した。",
        "研究員は株式市場でAI設備投資に関心が集まったと話す。",
        "伝統工芸の復元に新たな保存技術を使った。",
    ]
    rows = [
        dict(sample(i), title=t, body=facts[i], legacy=[-2, 0, 0, 5, 0][i])
        for i, t in enumerate(titles)
    ]

    def reply(req):
        if req["model"] == LUNA:
            assert len(json.loads(req["input"])) == 5
            return dict(
                rows=[
                    dict(
                        evaluation(i),
                        points=[6, 5, 4, 3, 2, 1] if i != 0 else [24, 16, 12, 15, 8, 9],
                        fact=facts[i],
                        short="",
                        category=0 if i == 3 else 4,
                        discovery="新たな保存技術を伝統工芸の復元に使う道が開けた。"
                        if i == 4
                        else "",
                    )
                    for i in range(5)
                ]
            )
        data = json.loads(req["input"])
        ids = {title: i for i, title in data["headlines"]}
        selected = [ids[t] for t in titles[:3]]
        assert set(selected) <= {r[0] for r in data["candidates"]}
        return dict(
            key=selected,
            summary=[
                dict(
                    ids=selected[:1],
                    text="政策金利の引き上げで運転資金の負担が増し得る。",
                )
            ],
            deep=[dict(i=selected[0], text="金利の改定前に回収条件を見直したい。")],
            insights=[],
        )

    html, _, m = compose(rows, [], ready(tmp_path, Fake(reply)))
    assert m["mode"] == "normal" and m["rescued"] == 2 and m["other"] == 1
    assert [a["decision"] for a in rows] == ["TOP", "TOP", "TOP", "索引", "DISCOVERY"]
    assert "鉄鋼" not in rows[3]["category"] and "製鉄所" not in html
    assert rows[0]["legacy"] == -2


def test_empty_and_missing_major(tmp_path):
    cl = Fake(lambda r: dict(rows=[dict(evaluation(), points=[0] * 6, fact="")]))
    _, _, m = compose([sample()], [], ready(tmp_path, cl))
    assert m["top"] == 0 and m["screened"] == 1
    _, _, m = compose(
        [dict(sample(), body="")], [], ready(tmp_path / "missing", Fake())
    )
    assert m["mode"] == "blocked" and m["reason"] == "top_body_unavailable"


def test_budget_no_implicit_bootstrap_or_unknown_price(tmp_path):
    for model in (LUNA, "unknown"):
        cl = Fake()
        e = Editor(tmp_path / "cache", dict(config(), screen=model), cl)
        if model == LUNA:
            assert compose([sample()], [], e)[2]["mode"] == "blocked"
        else:
            with pytest.raises(ValueError, match="unsupported_request"):
                compose([sample()], [], e)
        assert not cl.calls


def test_sdk_request_offline():
    try:
        import httpx2 as httpx
    except ImportError:
        import httpx
    import openai
    from src.nikkei_editor import screen_format

    invocations = []

    def transport(req):
        invocations.append(json.loads(req.content))
        return httpx.Response(400, json={"error": {"message": "offline"}})

    with openai.OpenAI(
        api_key="mock",
        base_url="https://example.invalid",
        max_retries=0,
        http_client=httpx.Client(transport=httpx.MockTransport(transport)),
    ) as client:
        with pytest.raises(openai.BadRequestError):
            client.responses.create(
                **request(LUNA, "test", [], "none", screen_format()),
                max_output_tokens=100,
            )
    assert len(invocations) == 1 and invocations[0]["prompt_cache_options"] == {
        "mode": "explicit"
    }


def test_unreconciled_transition_is_index_only_until_jst_rollover(tmp_path):
    from datetime import timezone

    at = [datetime(2026, 12, 19, 0, tzinfo=timezone.utc)]
    cl = Fake()

    def new_editor():
        e = Editor(tmp_path / "cache", config(), cl)
        e.journal.clock = lambda: at[0]
        return e

    j = new_editor().journal
    with pytest.raises(ValueError):
        j.initialize_frozen("2026-12")
    with pytest.raises(ValueError):
        j.initialize_frozen("2027-01", exclusive=True)
    j.initialize_frozen("2026-12", exclusive=True)
    with pytest.raises(FileExistsError):
        j.initialize("2026-12", {"legacy": 0, "tests": 0}, exclusive=True)
    for ed in ("morning", "evening"):
        html, _, m = compose([dict(sample(), edition=ed)], [], new_editor())
        assert m["mode"] == "index" and "予算制限・AI分析なし" in html
        assert m["budget"]["spent"] is None and m["budget"]["remaining"] == 0
        assert m["budget"]["reserved"] == 450 and not cl.calls
        assert not j.reserve(SOL, [(100, 1500)])[0]
        at[0] = datetime(2026, 12, 31, 14, 59, tzinfo=timezone.utc)
    at[0] = datetime(2026, 12, 31, 15, 0, tzinfo=timezone.utc)
    assert j.snapshot()["month"] == "2027-01" and j.snapshot()["remaining"] == 450
    _, _, m = compose([sample()], [], new_editor())
    assert m["mode"] == "normal" and len(cl.calls) == 2
    assert 0 < j.snapshot()["remaining"] < 450


def test_explicit_prorated_transition(tmp_path):
    at = [datetime(2026, 12, 19, 9, tzinfo=JST)]
    client = Fake()

    def editor():
        e = Editor(tmp_path / "cache", config(), client)
        e.journal.clock = lambda: at[0]
        return e

    j = editor().journal
    j.initialize_frozen("2026-12", exclusive=True)
    with pytest.raises(ValueError):
        j.enable_prorated_transition("2026-12")
    with pytest.raises(ValueError):
        j.enable_prorated_transition("2027-01", authorized=True)
    assert j.snapshot()["remaining"] == 0
    j.enable_prorated_transition("2026-12", authorized=True)
    assert editor().balance()["remaining"] == 167
    for i, edition in enumerate(("evening", "morning")):
        a = sample(i)
        a["edition"] = edition
        a["title"] += edition
        html, _, m = compose([a], [], editor())
        assert m["mode"] == "normal" and "予算制限" not in html
        assert m["budget"]["spent"] is None
        assert m["budget"]["tracked_spend"] > 0 and m["budget"]["reserved"] == 283
        assert 0 < m["budget"]["remaining"] < 167
    assert len(client.calls) == 4
    with pytest.raises(ValueError):
        j.enable_prorated_transition("2026-12", authorized=True)
    # Large batch and concurrent processes cannot use the legacy provision.
    assert not j.reserve(LUNA, [(200000, 2000)] * 50)[0]
    with ThreadPoolExecutor(max_workers=4) as pool:
        holds = [
            h
            for group, _ in pool.map(
                lambda _: editor().journal.reserve(LUNA, [(200000, 2000)] * 10),
                range(8),
            )
            for h in group
        ]
    assert len(holds) == 40
    balance = j.snapshot()
    assert (
        balance["remaining"] >= 0
        and balance["reserved"] + balance["tracked_spend"] <= 450
    )
    assert not editor().journal.reserve(SOL, [(1000, 1000)])[0]
    at[0] = datetime(2027, 1, 1, 0, tzinfo=JST)
    assert j.snapshot()["remaining"] == 450 and j.snapshot()["prior_reserve"] == 0
    with pytest.raises(ValueError):
        j.authorize(holds[0])
    with pytest.raises(ValueError):
        j.enable_prorated_transition("2027-01", authorized=True)
