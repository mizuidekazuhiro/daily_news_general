import json
from types import SimpleNamespace

import pytest
import requests

from src.classifiers.saved_article_classification import NOTION_FIELDS, classify_article


def test_update_uses_page_id_first(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs/nikkei_articles_scored.json").write_text(json.dumps([
        {"url": "https://example.com/a", "page_id": "page-1", "importance_score": 5, "priority": 1, "tags": [], "matched_rules": []}
    ]), encoding="utf-8")
    monkeypatch.setenv("NIKKEI_ENABLE_NOTION_SCORE_UPDATE", "true")
    monkeypatch.setenv("NOTION_TOKEN", "t")
    monkeypatch.setenv("NIKKEI_ARTICLES_DB_ID", "db")

    import scripts.nikkei_update_notion_scores as mod

    calls = []

    class Resp:
        def __init__(self, data):
            self._data = data
        def json(self):
            return self._data

    def fake_req(token, method, url, **kwargs):
        calls.append((method, url))
        if method == "GET":
            return Resp({"properties": {"URL": {"type": "url"}, "Importance Score": {"type": "number"}, "Priority": {"type": "number"}}})
        if method == "POST":
            return Resp({"results": []})
        return Resp({})

    monkeypatch.setattr(mod, "notion_req", fake_req)
    assert mod.main() == 0
    out = capsys.readouterr().out
    assert "score_update_existing_page_id_count: 1" in out
    assert "score_update_url_lookup_count: 0" in out
    assert any(m == "PATCH" and u.endswith("/pages/page-1") for m, u in calls)


@pytest.mark.parametrize("schema_ready", [True, False])
def test_flagged_classification_extends_existing_page_patch(tmp_path, monkeypatch, schema_ready):
    from scripts import nikkei_update_notion_scores as updater

    article = {
        "url": "https://example.com/a", "page_id": "page-1", "importance_score": 7,
        "saved_article_classification": classify_article("インドで新工場", "新工場を建設する。").as_record(),
    }
    input_path = tmp_path / "scores.json"
    input_path.write_text(json.dumps([article]), encoding="utf-8")
    monkeypatch.setattr(updater, "INPUT_JSON", input_path)
    monkeypatch.setattr(updater.time, "sleep", lambda _: None)
    monkeypatch.setenv("NIKKEI_ENABLE_NOTION_SCORE_UPDATE", "true")
    monkeypatch.setenv("ARTICLE_CLASSIFICATION_ENABLED", "true")
    monkeypatch.setenv("NOTION_TOKEN", "mock")
    monkeypatch.setenv("NIKKEI_ARTICLES_DB_ID", "db")

    schema = {"URL": {"type": "url"}, "Importance Score": {"type": "number"}}
    if schema_ready:
        schema.update({name: {"type": kind} for name, kind in NOTION_FIELDS.items()})
    patched = []

    def fake_req(_, method, url, **kwargs):
        if method == "GET":
            return SimpleNamespace(json=lambda: {"properties": schema})
        if method == "POST":
            return SimpleNamespace(json=lambda: {"results": [{"id": "page-1", "properties": {}}]})
        assert url.endswith("/pages/page-1")
        patched.append(kwargs["json"]["properties"])

    monkeypatch.setattr(updater, "notion_req", fake_req)
    assert updater.main() == 0
    assert patched[0]["Importance Score"] == {"number": 7.0}
    if schema_ready:
        assert patched[0]["Article Geography"] == {"select": {"name": "India"}}
        assert patched[0]["Topics"] == {"multi_select": [{"name": "設備投資・増産"}]}
    else:
        assert patched == [{"Importance Score": {"number": 7.0}}]


def test_score_update_falls_back_to_exact_url_after_invalid_page_cursor(tmp_path, monkeypatch):
    from scripts import nikkei_update_notion_scores as updater

    url = "https://example.com/issue-article"
    input_path = tmp_path / "scores.json"
    input_path.write_text(json.dumps([{"url": url, "issue_date": "2026-11-28", "importance_score": 5}]))
    monkeypatch.setattr(updater, "INPUT_JSON", input_path)
    monkeypatch.setattr(updater.time, "sleep", lambda _: None)
    monkeypatch.setenv("NIKKEI_ENABLE_NOTION_SCORE_UPDATE", "true")
    monkeypatch.setenv("NOTION_TOKEN", "mock")
    monkeypatch.setenv("NIKKEI_ARTICLES_DB_ID", "test-db")
    schema = {
        "Issue Date": {"type": "date"}, "URL": {"type": "url"}, "Importance Score": {"type": "number"},
    }
    reads = []
    patches = []

    def fake_req(_, method, endpoint, **kwargs):
        if method == "GET":
            return SimpleNamespace(json=lambda: {"properties": schema})
        if method == "PATCH":
            patches.append(endpoint)
            return None
        query = kwargs["json"]
        reads.append(query)
        if query.get("start_cursor"):
            response = requests.Response()
            response.status_code = 400
            raise requests.HTTPError(response=response)
        if query["filter"] == {"property": "URL", "url": {"equals": url}}:
            return SimpleNamespace(json=lambda: {"results": [{"id": "matched-article", "properties": {}}]})
        return SimpleNamespace(json=lambda: {"results": [], "has_more": True, "next_cursor": "old-cursor"})

    monkeypatch.setattr(updater, "notion_req", fake_req)
    assert updater.main() == 0
    assert reads[0]["filter"]["and"][0]["property"] == "Issue Date"
    assert reads[1]["start_cursor"] == "old-cursor"
    assert reads[2]["filter"] == {"property": "URL", "url": {"equals": url}}
    assert patches == ["https://api.notion.com/v1/pages/matched-article"]
