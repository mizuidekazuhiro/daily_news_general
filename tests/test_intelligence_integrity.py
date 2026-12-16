from types import SimpleNamespace
from dataclasses import replace
from datetime import date

import pytest
from src import intelligence_pipeline as pipeline
from src import intelligence_processing as processing
from src.intelligence_safety_legacy import _update_identity_guard, safe_properties_for_operation
from test_intelligence_pipeline import article, insight
from test_intelligence_contract import create


def test_old_update_cannot_refresh_analysis_or_advance_dates():
    old = insight()
    change = create(article("source", published="2025-01-02"))
    change.update(action="update", insight_key=old.insight_key)
    props = safe_properties_for_operation(change, "model", old)
    assert set(props) == {"General Sources", "Nikkei Sources", "Source Count", "Last Processed"}
    change["article_refs"][0]["published_at"] = "2026-11-01"
    change["what_changed"] = old.what_changed
    assert "Last Updated" not in safe_properties_for_operation(change, "model", old)


def test_unprocessed_filter_precedes_body_lookup():
    def query(db, filter_obj, **kwargs):
        assert {"property": "Intelligence Processed", "checkbox": {"equals": False}} in filter_obj["and"]
        return []
    client = SimpleNamespace(query_database=query)
    for loader in [processing._load_general_unprocessed, processing._load_nikkei_unprocessed]:
        assert loader(client, "db", date.today(), 4, 2000) == []


def test_relation_cursor_and_limit():
    client = pipeline.NotionClient("fake")
    row = {"id": "p", "properties": {"g": {"relation": [], "id": "rel", "has_more": True}}}
    def response(method, url, params):
        more = not params
        return SimpleNamespace(json=lambda: {
            "results": [{"relation": {"id": str(i)}} for i in (range(25) if more else [25])],
            "has_more": more, "next_cursor": "n" if more else None})
    client._request = response
    assert len(client.source_ids(row, "g")) == 26
    with pytest.raises(ValueError):
        pipeline._relation_prop([str(i) for i in range(101)])


def test_linked_source_failure_recovers_without_reanalysis(monkeypatch):
    calls = []
    client = SimpleNamespace(linked_ids={"source"}, update_page=lambda *a: calls.append(a))
    monkeypatch.setattr(processing, "_is_dry_run", lambda: False)
    assert processing._recover_linked(client, [article("source")]) == []
    assert len(calls) == 1


def test_cross_site_contamination_is_blocked_for_each_reference():
    old = replace(insight(key="sail|bokaro|brownfield-expansion|2026"), company="Steel Authority of India")
    a = replace(article("a"), title="SAIL Bokaro brownfield expansion")
    b = replace(article("b"), title="SAIL IISCO Burnpur order")
    assert _update_identity_guard(old, [a])[0]
    assert not _update_identity_guard(old, [a, b])[0]


def test_create_and_conflicting_concurrent_write():
    op = create(article("source"))
    props = safe_properties_for_operation(op, "model")
    assert props["Latest Event Type"]["select"]["name"] == "commissioned"
    assert props["Latest Fact Level"]["select"]["name"] == "reported"
    client = SimpleNamespace(query_database=lambda *args, **kwargs: [{"id": "winner"}])
    result = pipeline.apply_operations(client, "db", [op], [], "model", False)
    assert result["errors"] and not result["applied"]


def test_no_blind_retry_after_ambiguous_insert():
    client = pipeline.NotionClient("test")
    client.inbox = object()  # Simulate the exclusive session for this transport test.
    calls = []
    def request(*args, **kwargs):
        calls.append(args)
        raise TimeoutError()
    client.session.request = request
    with pytest.raises(TimeoutError):
        client.create_page("db", {})
    assert len(calls) == 1


def test_counterparty_reversal_and_site_review():
    row = replace(insight(key="tata-steel|india|apl-apollo"), company="Tata Steel / APL Apollo")
    change = replace(article("x", score=2), title="Tata Steel cancels asset sales to APL Apollo")
    assert processing.filter_intelligence_entry_candidates([change], 4) == [change]
    assert pipeline.select_candidates([article("y"), change], [row], 1)[0] == [change]
    site = replace(insight(key="vinmetal|ha_tinh_integrated_complex"), company="VinMetal / Primetals")
    op = dict(action="create", insight_key="vinmetal|vietnam|ha_tinh", company="VinMetal")
    assert pipeline.review_reason(op, [site]) == "possible_existing_project"
    assert not pipeline.review_reason(dict(op, insight_key="vinmetal|vietnam|danang"), [site])


def test_dry_run_cannot_provision_missing_db(monkeypatch):
    from scripts import setup_intelligence_database as setup
    monkeypatch.delenv("NOTION_INTELLIGENCE_DB_ID", raising=False)
    monkeypatch.setenv("INTELLIGENCE_ALLOW_SETUP", "1")
    monkeypatch.setenv("INTELLIGENCE_DRY_RUN", "true")
    with pytest.raises(RuntimeError, match="Container missing"):
        setup.resolve_database_id(SimpleNamespace(query_database=lambda *args: {"results": []}))


def test_japanese_jv_requires_asset_and_geography():
    row = replace(insight(key="jsw-jfe|india|bpsl-plant"), company="JSW Steel | JFE")
    a = replace(article("a"), title="JSWスチールのインド合弁がBPSLに高炉を新設")
    assert _update_identity_guard(row, [a])[0]
    assert not _update_identity_guard(row, [replace(a, title="JSWスチールのインド合弁が別拠点に投資")])[0]


def test_eaf_same_company_different_site():
    row = replace(insight(key="nippon_steel|japan|kyushu_eaf"), company="Nippon Steel")
    a = replace(article("a"), title="Nippon Steel Japan selects EAF equipment for Kyushu Works")
    assert _update_identity_guard(row, [a])[0]
    assert not _update_identity_guard(row, [replace(a, title="Nippon Steel Japan selects EAF for Slovakia")])[0]


def test_no_implicit_project_target(monkeypatch):
    monkeypatch.delenv("NOTION_INTELLIGENCE_DB_ID", raising=False)
    monkeypatch.setenv("NOTION_TOKEN", "fake")
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    with pytest.raises(RuntimeError, match="Resolve NOTION_INTELLIGENCE_DB_ID"):
        pipeline.run()
