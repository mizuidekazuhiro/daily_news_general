import json
import subprocess
import sys
from types import SimpleNamespace

import pytest
from src import intelligence_pipeline as p
from src.intelligence_queue import Inbox, authorize, exclusive
from src.intelligence_review import assess, ai_review, fact_key
from test_intelligence_pipeline import article


def test_host_and_ci_guard(monkeypatch):
    for name in ("CI", "GITHUB_ACTIONS"):
        monkeypatch.delenv(name, raising=False)
    config = {"host": "A", "database": "db"}
    authorize(config, "db", "a")
    for db, host in (("other", "A"), ("db", "B")):
        with pytest.raises(RuntimeError):
            authorize(config, db, host)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    with pytest.raises(RuntimeError):
        authorize(config, "db", "A")
    with pytest.raises(RuntimeError):
        p.NotionClient("fake").create_page("db", {})


def test_process_exclusion_and_crash(tmp_path):
    code = """from src.intelligence_queue import exclusive, Inbox
from pathlib import Path
import os,sys
root=Path(sys.argv[1])
with exclusive(root):
    q=Inbox(root/'state')
    q.add('a','general')
    assert q.claim('a')
    os._exit(17)
"""
    cmd = [sys.executable, "-c", code, str(tmp_path)]
    with exclusive(tmp_path):
        other = subprocess.run(cmd, capture_output=True)
        assert b"Writer already running" in other.stderr
    assert subprocess.run(cmd).returncode == 17
    with exclusive(tmp_path):
        q = Inbox(tmp_path / "state")
        q.recover()
        assert q.get("a")["state"] == "retry"
        q.close()


def test_limit_retry_and_restore(tmp_path):
    t = [0]
    q = Inbox(tmp_path / "state", lambda: t[0])
    selected = p.backlog(None, q, [article("a"), article("b")], [], 1, 3000)
    assert len(selected) == 1 and len(q.due(5)) == 1
    first = selected[0].page_id
    q.set(first, "done", "applied")
    second = q.due(1)[0]["article"]
    t[0] += 90 * 86400
    page = {"properties": {"Intelligence Processed": {"checkbox": False},
                           "ImportanceScore": {"number": 7}, "PublishedAt": {"date": {"start": "2025-02-01"}}}}
    remote = SimpleNamespace(_request=lambda *args: SimpleNamespace(json=lambda: page),
                             get_page_text=lambda *args: "steel project in India " * 50)
    assert p.backlog(remote, q, [], [], 1, 3000)[0].page_id == second
    for attempt in range(3):
        if attempt:
            assert q.claim(second)
        q.set(second, "retry", "api")
        q.add(second, "general")
        assert not q.claim(second)
        t[0] += 99999
    assert q.get(second)["state"] == "technical_error"
    q.snapshot(tmp_path / "copy")
    restored = Inbox(tmp_path / "copy")
    assert list(map(tuple, q.db.execute("SELECT * FROM inbox"))) == list(map(tuple, restored.db.execute("SELECT * FROM inbox")))
    restored.close()
    q.close()


@pytest.mark.parametrize("found", [True, False])
def test_unacknowledged_create_reconciled_without_second_post(tmp_path, found):
    q = Inbox(tmp_path / "state")
    q.add("a", "general")
    q.claim("a")
    q.intent([{"page_id": "a"}], "key", {"General Sources": p._relation_prop(["a"]), "Source Count": {"number": 1}})
    writes = []
    remote = SimpleNamespace(query_database=lambda *args, **kw: [
        {"id": "project", "properties": {"General Sources": {}, "Source Count": {"number": 1}}}],
        source_ids=lambda *args: ["a"] if found else ["other"],
        update_page=lambda *args: writes.append(args))
    q.recover()
    assert not q.claim("a")
    if found:
        p.reconcile(remote, "db", q)
        assert q.get("a")["state"] == "done" and len(writes) == 1
    else:
        with pytest.raises(RuntimeError):
            p.reconcile(remote, "db", q)
        assert q.get("a")["state"] == "technical_error" and not writes
    q.close()


def test_second_opinion_and_evidence_gates(monkeypatch):
    fact = "Alpha commissioned Mill A at 10 tonnes"
    case = dict(body=fact * 4, fact=fact, entities=["a"], projects=["p"], kind="commissioned")
    opinion = dict(quote=fact, supported=True, project="p", conflict=False, novel=False, reason="matched")
    with pytest.raises(ValueError):
        ai_review(None, case, budget_microusd=0)
    stub = SimpleNamespace(with_options=lambda **kw: SimpleNamespace(responses=SimpleNamespace(
        create=lambda **args: SimpleNamespace(status="completed", output_text=json.dumps(opinion)))))
    monkeypatch.setattr("src.intelligence_budget.call", lambda *a, **kw: opinion)
    assert assess(case, ai_review(stub, case, budget_microusd=12000))[0] == "LINK_EXISTING"
    assert assess(case, {})[0] == "TECHNICAL_ERROR"
    assert assess(case, dict(opinion, quote="not present"))[0] == "NEED_MORE_EVIDENCE"
    assert assess(dict(case, kind="transaction"), opinion)[0] == "HUMAN_REVIEW"
    assert assess(dict(case, projects=["p", "q"]), opinion)[0] == "HUMAN_REVIEW"
    assert assess(dict(case, duplicate=True))[0] == "DUPLICATE"
    assert assess(dict(case, projects=[], catalog_complete=True), dict(opinion, project="", novel=True))[0] == "CREATE_NEW"
    assert fact_key("A", "p", "approved", "2026-01-01", "mill", fact) != fact_key(
        "A", "p", "approved", "2026-01-01", "mill II", fact)


def test_paid_replay_reserves_first_and_caches(monkeypatch, tmp_path):
    from scripts import review_intelligence as worker
    calls = []
    def opinion(client, prompt, **limits):
        calls.append(prompt)
        return dict(quote=prompt["body"], project="p", novel=False, supported=True, conflict=False, reason="ok")
    monkeypatch.setattr(worker, "ai_review", opinion)
    cases = [dict(article=str(j), event=str(j), case=dict(body="mill commissioned " * 10, fact="mill" * j,
                                                        projects=["p"], entities=["e"], kind="approved")) for j in (1, 2)]
    q = Inbox(tmp_path / "q")
    for _ in range(2):
        assert len(list(worker.replay(q, cases, cap=12000, client=True))) == 2
    assert len(calls) == 1
    q.close()


def test_same_fact_multiple_publishers(tmp_path):
    q = Inbox(tmp_path / "q")
    for event, source in [("e1", "a"), ("e2", "b"), ("e1", "a")]:
        q.record_fact("fact", source, event)
    assert [tuple(r) for r in q.groups()] == [("fact", 2)]
    q.close()


def test_readback_checks_the_full_analysis(tmp_path):
    expected = {"Key Facts": p._rich_prop("new fact"), "Source Count": {"number": 2},
                "General Sources": p._relation_prop(["a"]), "Nikkei Sources": p._relation_prop(["b"])}
    props = {"Key Facts": {"type": "rich_text", "rich_text": [{"plain_text": "new fact"}]},
             "Source Count": {"number": 2}, "General Sources": {}, "Nikkei Sources": {}}
    remote = SimpleNamespace(query_database=lambda *args, **kwargs: [{"id": "project", "properties": props}],
                             source_ids=lambda row, name: ["a" if name.startswith("General") else "b"])
    assert p.confirmed(remote, "db", "project", expected)["id"] == "project"
    props["Key Facts"]["rich_text"][0]["plain_text"] = "stale"
    assert p.confirmed(remote, "db", "project", expected) is None


def test_transaction_target_requires_exchange_and_full_counterparty():
    from dataclasses import replace
    from src.intelligence_safety_legacy import _update_identity_guard
    from test_intelligence_pipeline import insight

    old = replace(insight(key="tata-steel|india|apl-apollo"), company="Tata Steel")
    a = replace(article("new"), title="Tata Steel revises terms for India's APL Apollo",
                body="Tata Steel (BSE) revised the agreement with APL Apollo Tubes.")
    assert _update_identity_guard(old, [a])[0]
    assert not _update_identity_guard(old, [replace(a, body="Tata Steel has an overseas plant")])[0]
    assert not p._is_useful_text("Data Source Statement: Except for publicly available information " * 10)


def test_portable_entrypoint_exports_run_without_import_side_effects_in_test_process():
    result = subprocess.run([sys.executable, "-c",
                             "from scripts.run_intelligence_pipeline import run, main; "
                             "assert callable(run) and callable(main)"], capture_output=True)
    assert result.returncode == 0
