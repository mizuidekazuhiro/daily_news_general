from contextlib import closing
from copy import deepcopy
import json
from types import SimpleNamespace
import pytest

from src.intelligence_queue import Inbox
from src.intelligence_watch import Monitor, project_index
from src.intelligence_watch_bridge import suggestions, channels, exchange, offer, bind
from src.intelligence_watch_settings import Settings, Reader, refresh, previous, DIMENSIONS, encode
from src.intelligence_watch_store import Journal, capacity
from src.intelligence_watch_run import cycle, public_feed


DAY = "2026-04-20"


def entity(name="Example", tier="T1", key="A"):
    return {"id": "page-"+key, "Name": name, "Status": "on", "Watch": tier, "EntityKey": key, "Aliases": ""}


def section(key, value):
    return {"id":key, "Rule ID":"WATCH/"+key, "Enabled":False, "Watch Enabled":True, "Condition":encode(value)}


def sample():
    settings = dict(active="on", tracking="tracking", cutoff=70, weights=dict(zip(DIMENSIONS,[20,20,20,15,15,10])),
        stage_order=["decision","study"], stages={"decision":"approved","study":"test"}, firm_stages=["decision"],
        early=["test"], evidence=["asset"], material=["approved","test"], exclude=["ignore"],
        importance={"High":"approved"}, importance_order=["High"], otherwise="Low", notify=["High"],
        days=dict(T1=1,T2=3,T3=7,T4=10), followup_route="T2", explore_percent=0, batch=4, shortlist=3,
        order=["T1","T2","T3","T4"])
    return dict(entities=[entity()],rules=[],targets=[],policy=[section("config",settings),
        section("topic/priority",[["region"],["product"],["approved"]]),
        *[section("term/"+k,v.split("|")) for k,v in dict(approved="confirmed", test="study|MOU|FS",
        asset="site", region="East", product="widgets", ignore="ignore").items()]])


def doc(title, tag="a"):
    return dict(id=tag, title=title, text="", score=0, source="nikkei", published=DAY, processed=False)


def route(raw, text, projects=(), opinion=None):
    return Monitor(Settings(raw), project_index(projects)).route(doc(text), DAY, opinion)


def project(i=1):
    return {"id":str(i), "Insight":"Example", "Insight Key":"k"+str(i), "created":"2026-01-01",
            "Watch Entities":["A"], "Watch Anchors":f"site {i}\nline A\nphase II", "Status":"tracking"}


@pytest.fixture
def journal(tmp_path):
    with closing(Inbox(tmp_path/"q")) as q:
        yield Journal(q)


def test_01_register_from_notion(journal):
    raw=sample()
    assert not route(raw,"Atlas")["paths"]
    raw["entities"].append(entity("Atlas","T1","B"))
    cfg,_,_=refresh(journal.db,lambda:raw)
    assert route(raw,"Atlas")["primary"]=="T1"
    assert "Atlas" in {r["query"] for r in cfg.plan()}
    assert route(raw,"Atlas")["importance"]=="Low"


def test_02_manual_demotion_and_restore(journal):
    raw=sample()
    assert route(raw,"Example")["primary"]=="T1"
    assert journal.move("p","T1","manual",["a"],"1",approved=True)
    assert not journal.move("p","T2","other",["b"],"2",validated=True)
    raw["entities"][0]["Watch"]="T2"
    assert route(raw,"Example")["primary"]=="T2"
    assert journal.move("p","T2","manual",["b"],"2",approved=True)
    assert journal.undo("p",approved=True)


def test_03_alias_conflict():
    raw=sample()
    raw["entities"][0]["Aliases"]="Xyz|Alternative"
    assert route(raw,"Xyz")["entities"]==["A"]
    raw["entities"].append(entity("Xyz","T2","B"))
    assert route(raw,"Xyz")["decision"]=="check_identity"


def test_04_affiliation_is_not_an_alias():
    raw=sample()
    raw["entities"].append(dict(entity("Example East",None,"B"),Parent=["page-A"],Evidence="fixture",Checked=DAY))
    r=route(raw,"Example East site confirmed")
    assert r["entities"]==["B"] and r["related"]==["A"] and r["primary"]=="T1"
    raw["entities"][1]["Checked"]="2027-01-01"
    assert not route(raw,"Example East site confirmed")["related"]


def test_05_stop_preserves_history(journal):
    raw=sample()
    a=doc("Example site confirmed")
    journal.record(a,route(raw,a["title"]))
    raw["entities"][0]["Watch"]="Stop"
    journal.record(a,route(raw,a["title"]))
    assert journal.take(Settings(raw))==[]
    assert journal.db.execute("select count(*) from screening").fetchone()[0]==2


def test_06_resume_preserves_project(journal):
    raw=sample()
    a=doc("Example site 1 line A phase II")
    for tier in ("T1","Stop","T1"):
        raw["entities"][0]["Watch"]=tier
        result=route(raw,a["title"],[project()])
        journal.record(a,result)
    assert result["links"]==["1"] and len(journal.take(Settings(raw)))==1


def test_07_change_conditions():
    raw=sample()
    assert "T2" in route(raw,"East widgets confirmed")["paths"]
    raw["policy"].append(section("term/fresh",["West"]))
    raw["policy"][1]=section("topic/priority",[["fresh"],["product"],["approved"]])
    assert "T2" not in route(raw,"East widgets confirmed")["paths"]
    assert "T2" in route(raw,"West widgets confirmed")["paths"]


def test_08_discovery_with_no_existing_company():
    raw=sample()
    op=dict(entity="Zenith", quote="Zenith orders", specific=True,ratings=dict.fromkeys(DIMENSIONS,1))
    r=route(raw,"Zenith orders prototype",opinion=op)
    assert r["discovery"] and r["primary"]=="T3" and r["discovery_score"]==100
    op["ratings"]=dict.fromkeys(DIMENSIONS,0.69)
    assert not route(raw,"Zenith orders prototype",opinion=op)["discovery"]
    op.update(entity="Example",quote="Example orders",ratings=dict.fromkeys(DIMENSIONS,1))
    assert not route(raw,"Example orders",opinion=op)["discovery"]


@pytest.mark.parametrize("step",["MOU","FS","study"])
def test_09_unconfirmed_signals_never_supply(step):
    row=route(sample(),"Example site "+step)
    assert row["paths"]==["T1","T4"] and row["early"] and not row["notify"]
    assert not capacity([row],["study"])


def test_10_decision_retains_signal_history(journal):
    prior=route(sample(),"Example site 1 line A phase II study",[project()])
    later=route(sample(),"Example site 1 line A phase II confirmed",[project()])
    assert prior["links"]==later["links"]==["1"]
    assert not later["early"] and later["notify"]
    for day,r in [("2026-04-01",prior),(DAY,later)]:
        journal.fact(dict(r,project="1",occurred=day,level="reported",fact_id=day),["a"])
    assert [r["stage"] for r in journal.feed("2026-04-01",DAY)]==["study","decision"]


def test_11_separate_assets_and_phases():
    for t in ("site 2 line A phase II","site 1 line B phase II","site 1 line A phase III"):
        assert not route(sample(),"Example "+t,[project()])["links"]


def test_background_reference_to_different_supplier():
    p = dict(project(), **{"Watch Headline": "maker A"})
    engine = Monitor(Settings(sample()), project_index([p]))
    a = dict(doc("Example awards maker B"), text="Previous maker A site 1 line A phase II")
    assert not engine.route(a, DAY)["links"]
    assert engine.route(dict(a, title="Example awards maker A"), DAY)["links"] == ["1"]


def test_signal_needs_configured_subject_when_specified():
    raw = sample()
    c = json.loads(raw["policy"][0]["Condition"])
    raw["policy"][0] = section("config", dict(c, signal_context=["product"]))
    assert "T4" not in route(raw, "site study")["paths"]
    assert route(raw, "site study widgets")["decision"] == "signal"


def test_12_multiple_sources_one_capacity(journal):
    e=dict(project="p",occurred=DAY,level="confirmed_fact",stage="decision",status="Committed",early=False,
           fact_id="p1",country="c",product="x",process="f",startup="later",unit="t",
           capacity=dict(verified=True,source="a",before=10,after=15,net=5))
    for s in ("a","a","b"):
        journal.fact(e,[s])
    events=list(journal.feed(DAY,DAY))
    assert len(events)==1 and events[0]["sources"]==["a","b"]
    assert list(capacity(events,["decision"]).values())==[5]
    with pytest.raises(ValueError):
        journal.fact(dict(e,stage="different"),["a"])
    assert len(channels(events,0,1e12)["confirmed"])==len(list(exchange(events)))==1


def test_13_no_starvation_or_project_limit(journal):
    cfg=Settings(sample())
    m=Monitor(cfg,project_index([project(i) for i in range(130)]))
    assert m.route(doc("Example site 123 line A phase II"),DAY)["links"]==["123"]
    for i in range(20):
        a=doc(f"Example site confirmed {i}",str(i))
        r=m.route(a,DAY)
        r["primary"]="T1" if i<17 else "T"+str(i-15)
        journal.record(a,r)
    first=journal.take(cfg)
    assert len(first)==4 and {json.loads(journal.q.get(i)["payload"])["id"] for i in first} >= {"17","18","19"}
    assert len(first)+sum(len(journal.take(cfg)) for _ in range(5))==20


def test_14_failure_cache_stop_and_crash(journal):
    raw=sample()
    old=refresh(journal.db,lambda:raw,10)[0]
    a=doc("Example site confirmed")
    key=journal.record(a,route(raw,a["title"]))
    assert journal.take(old)==[key]
    def unavailable(*args):
        raise RuntimeError("offline")
    with pytest.raises(RuntimeError):
        journal.complete(key,unavailable)
    journal.db.execute("UPDATE inbox SET due=0")
    journal.take(old)
    journal.q.recover()
    assert journal.q.get(key)["state"]=="retry"
    raw["entities"][0]["Watch"]="Stop"
    current=refresh(journal.db,lambda:raw,20)[0]
    saved,stale,stamp=refresh(journal.db,unavailable,30)
    assert saved.version==current.version and "A" in saved.paused and stale and stamp==20
    assert previous(journal.db,old.version).version==old.version


def test_15_different_industry():
    raw=sample()
    raw["entities"].append(entity("Ocean Labs","T1","B"))
    raw["policy"].append(section("term/lab",["biopolymers"]))
    raw["policy"][1]=section("topic/priority",[["lab"],["region"]])
    assert route(raw,"Ocean Labs East biopolymers")["paths"]==["T1","T2"]


def test_partial_read_no_advance_and_old_api_drop(journal):
    raw=sample()
    def rows(table,where=None):
        if table=="nikkei":
            raise RuntimeError()
        return []
    result=cycle(journal.q,SimpleNamespace(config=lambda:raw,rows=rows),DAY)
    assert result["errors"] and not journal.db.execute("select 1 from cursor_state where k='source:nikkei'").fetchone()
    reader=Reader(lambda path,data: {"parent":{"database_id":"b"},"properties":{}} if data is None else
                  {"has_more":True,"next_cursor":None,"results":[]},{"general":{"database":"b","source":"s"}})
    with pytest.raises(ValueError):
        list(reader.rows("general"))


def test_same_lock_queue_handoff_and_failure(journal,tmp_path):
    raw=sample()
    cfg=refresh(journal.db,lambda:raw)[0]
    a=doc("Example site confirmed")
    key=journal.record(a,route(raw,a["title"]))
    journal.take(cfg)
    journal.complete(key,lambda payload:{"status":"reviewed"})
    with closing(Inbox(tmp_path/"owner")) as owner:
        assert offer(journal,owner,cfg,[key])==1
        assert offer(journal,owner,cfg,[key])==0
        assert owner.get(a["id"])["reason"]=="watch_followup"
        refresh(journal.db,lambda:None)
        with pytest.raises(ValueError):
            offer(journal,owner,cfg,[key])


def test_public_feed_does_not_accept_surprise_hosts():
    with pytest.raises(ValueError):
        list(public_feed("https://wrong.test/news",{"approved.test"}))


def test_cycle_review_change_and_sanitized_input(journal):
    raw = sample()
    c = json.loads(raw["policy"][0]["Condition"])
    raw["policy"][0] = section("config", dict(c, objective="test"))
    name = "Example site confirmed"
    def rows(table, where=None):
        if table == "nikkei":
            yield {"Title": name, "id": "a", "created": DAY, "Summary": "private"}
    reader = SimpleNamespace(config=lambda:raw, rows=rows)
    calls = []
    def analyze(data, purpose, screened):
        calls.append(data)
        return dict(entity="Example", quote=name, specific=True, ratings=dict.fromkeys(DIMENSIONS,1))
    def run():
        return cycle(journal.q, reader, DAY, screened={"a":name}, analyzer=analyze)
    assert run()["proposals"][0]["decision"]["primary"] == "T1"
    assert not run()["proposals"]
    raw["entities"][0]["Watch"] = "T2"
    assert run()["proposals"][0]["decision"]["primary"] == "T2"
    assert calls == [{"article": name}]
    raw["entities"][0]["Watch"] = "Stop"
    assert not run()["proposals"]
