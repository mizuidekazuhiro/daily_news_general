import json
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace

import pytest
from src import intelligence_delivery as d, intelligence_pipeline as p, intelligence_budget as b
from src.intelligence_queue import Inbox
from src.intelligence_identity import EntityIndex
from test_intelligence_contract import article, create
from test_intelligence_pipeline import insight


def test_grant_is_shared_and_unknown_cost_stays_reserved(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    ledger = b.Budget(b.ledger_path())
    ledger.reserve("a", "test", b.LIMIT - 1)
    ledger.finish("a", None, "transport")
    monkeypatch.chdir(tmp_path)
    other = b.Budget(b.ledger_path())
    with pytest.raises(RuntimeError):
        other.reserve("b", "other", 2)
    with pytest.raises(RuntimeError):
        other.reserve("a", "other", 1)
    assert b.charge(dict(input_tokens=10, output_tokens=2, input_tokens_details=dict(cached_tokens=1))) == 15825


def test_legacy_shadow_and_review():
    op = create(article())
    assert d.mode({}) == "LEGACY"
    for name in ("off", "LEGACY", "shadow"):
        assert not d.gate(dict(mode=name), op, None, [])
    with pytest.raises(ValueError):
        d.mode(dict(mode="unrecognized"))
    assert d.gate(dict(mode="REVIEW"), op, None, []) == "review_only"
    n = p.NotionClient("offline")
    n.review_only = True
    n.inbox = True
    with pytest.raises(RuntimeError):
        n.update_page("p", {})


def test_risk_classes_and_identity():
    x = article()
    a = replace(x, body=x.body+" 2026-10-06")
    op = dict(create(a), event_date=a.published_at, latest_fact_level="confirmed_fact", what_changed="")
    old = replace(insight(), key_facts=op["key_facts"], stage="commissioned", fact="confirmed_fact",
                  last_updated="2026-10-01")
    config = dict(mode="LIMITED_AUTO", identities={op["insight_key"]:dict(
        entity="Company", asset="steel plant", page=old.page_id, verified_new=True)})
    level1 = dict(op, action="update")
    assert d.gate(config, level1, old, [a]) == "precision_gate"
    qualified = dict(independent=True, sample_size=299, errors=0, version="delivery-1")
    config["qualified"] = dict(confirmation=qualified, commissioned=qualified)
    assert d.gate(config, level1, old, [a]) == ""
    assert d.gate(config, level1, old, [x]) == "evidence_mismatch"
    assert d.gate(config, op, None, [a]) == "outside_limited_scope"
    assert d.gate(dict(config, mode="live"), op, None, [a]) == ""
    assert d.gate(config, dict(level1, insight="JV"), old, [a]) == "material_change"
    assert d.gate(config, dict(level1, event_date="2025-01-01"), old, [a]) == "chronology"


def test_followup_and_nested_alias():
    assert EntityIndex({"A":["Alpha"], "B":["Alpha Europe"]}).resolve("Alpha Europe equipment") == ["B"]
    tracked=d.anchors({"identities":{"p":{"entity":"Alpha","asset":"Kitakyushu","sites":["九州製鉄所"]}}})
    notion=SimpleNamespace(tracked=tracked)
    assert d.discovery_filter(tracked, 4)["or"][0]["property"] == "Importance Score"
    low=replace(article(), source="nikkei", importance_score=0, title="Alpha 九州製鉄所の電炉")
    assert d.followup(notion, low) == ["p"]
    assert not d.followup(notion, replace(low,title="Alpha press conference"))


class Crash(BaseException):
    pass


@pytest.mark.parametrize("stage", ["decided", "project", "verified", "marker", "done", "published", "export"])
def test_crash_recovery(tmp_path, stage):
    state=tmp_path / "queue.db"
    a=article()
    op=create(a)
    saved=[]
    markers=set()
    def stop(where):
        if where == stage:
            raise Crash()
    def marker(page, props):
        markers.add(page)
    def store(props):
        actual={}
        for name, prop in props.items():
            kind, value=next(iter(prop.items()))
            if kind in ("rich_text","title"):
                value=[{"plain_text": v["text"]["content"]} for v in value]
            actual[name]={"type":kind,kind:value}
        saved.append(dict(id="page",properties=actual))
    remote=SimpleNamespace(query_database=lambda *a,**kw:saved, update_page=marker,
                           source_ids=lambda r,k:[v["id"] for v in r["properties"][k]["relation"]])
    with closing(Inbox(state)) as q, pytest.raises(Crash):
        d.initialize(q)
        q.add(a.page_id,a.source)
        assert q.claim(a.page_id)
        props=p._properties_for_operation(op,"mock")
        event=d.begin(q, op, "LEGACY", props, stop)
        store(props)
        stop("project")
        assert p.confirmed(remote,"db",op["insight_key"],props)
        d.project_verified(q,event,"page",stop)
        q.set(a.page_id,"ack","ok")
        marker(a.page_id,{})
        stop("marker")
        q.set(a.page_id,"done","ok")
        d.publish(q,stop)
        d.export(q,tmp_path/"approved.json","2026-10-06","2026-01-01")
        stop("export")
    with closing(Inbox(state)) as q:
        q.recover()
        if stage=="decided":
            with pytest.raises(RuntimeError):
                p.reconcile(remote,"db",q)
            assert not saved and not markers and q.get(a.page_id)["state"]=="technical_error"
            return
        for _ in range(2):
            p.reconcile(remote,"db",q)
            d.publish(q)
        assert len(saved)==len(markers)==1 and not q.claim(a.page_id)
        out=d.export(q,tmp_path/"approved.json","2026-10-06","2026-01-01")
        assert len(out["events"])==1 and out["events"][0]["page"]=="page"


def test_alerts():
    assert d.alerts([],100)==["missed_run"]
    day=dict(finished=100,loaded=2,candidates=0,pending=0)
    assert d.alerts([day]*7,101)==[]
    rows=[dict(day,loaded=0,pending=i,candidates=4,processed=0,cost=1,errors=1) for i in range(7)]
    rows[-1].update(cost=10,mismatch=1,oldest_days=10)
    assert set(d.alerts(rows,101))=={"empty_feed","no_progress","queue_growth","no_commits",
        "cost_spike","repeated_error","processing_failed","source_mismatch","stale_queue"}


def test_secondary_review_cannot_dismiss_acquisition_or_confuse_milestones():
    from src.intelligence_opinion import constrain, secondary
    with pytest.raises(ValueError):
        secondary({"article":"Unscreened"})
    for title in ("A acquires rolling mill", "A withdraws from project", "合弁契約を締結"):
        assert constrain({"article":title}, {"decision":"REJECT","project":""})["decision"]=="HUMAN"
    case={"article":"A commissions mill","history":{"p":"A mill"}}
    suggestion=dict(project="A mill",quote=case["article"],event="build",decision="LINK")
    assert constrain(case,suggestion)["decision"]=="EVIDENCE"
    assert constrain(case,dict(suggestion,event="start"))["project"]=="p"
    assert constrain(case,dict(suggestion,event="start",project="unknown"))["decision"]=="EVIDENCE"


def test_undated_headline_does_not_inherit_processing_day():
    from src.intelligence_opinion import constrain
    result=dict(decision="NEW",project="",event="start",date="2026-01-01",quote="A opens plant")
    assert constrain({"article":result["quote"]},result)["date"]==""
    assert constrain({"article":result["quote"]+" on 2026-01-01"},result)["date"]==result["date"]
    capital=constrain({"article":"A announces share buyback"},dict(result,quantity="1000"))
    assert capital["decision"]=="HUMAN" and not capital["quantity"]
