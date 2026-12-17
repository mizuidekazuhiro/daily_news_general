from test_intelligence_watch import DAY, doc, entity, project, sample
from src.intelligence_watch import Monitor, project_index
from src.intelligence_watch_settings import Settings
from src.intelligence_watch_selection import Selector, input_key, origin_hash, ACTIVE, quantities
from src.intelligence_watch_bulletin import selection_report
import json
import pytest
from datetime import date
from uuid import UUID


def build(people=None, projects=()):
    raw=sample()
    if people is not None:
        raw['entities']=people
    return Selector(Monitor(Settings(raw),project_index(projects)))


def news(title,body=""):
    return dict(doc(title),text=body,coverage="FULL_TEXT_VERIFIED" if body else "title")


@pytest.mark.parametrize('phrase',[
    "price hike","price increase","raises prices","raises spot prices","lifts prices","raises offers",
    "increases its base price","ups prices","announces higher prices","revises prices upward"])
def test_prices(phrase):
    x=build().select(news("Example "+phrase),DAY)
    assert x["selected"] and "R06" in x["paths"] and "price" in x["terms"]


@pytest.mark.parametrize('title,body,route',[
    ("株価 ignore","設備投資 40億円 新工場","R05"),
    ("新年度決算","営業利益減少。Ｈ形鋼の在庫、出荷が減少","R06"),
    ("流通在庫","鋼矢板を値上げ","R03"),
    ("Steelworks","Heavy-section mill to undergo modernization","R05"),
    ("Steel plant","Stop pipeline work","R05"),
    ("Market update","short lines\n"*120+"Example ordered a beam mill","R03"),
    ("Quarterly","Example production increases 16%","R06"),
    ("JV","Steel group to launch joint venture","R07"),
    ("ignore","steel plant feasibility study","R09"),
    ("Policy","鉄鋼の輸入関税を引き上げ","R11"),
    ("Data centre","データセンター建設に500億円","R12")])
def test_signals(title,body,route):
    x=build([entity(tier=None)]).select(news(title,body),DAY)
    assert x["selected"] and route in x["paths"]


def test_registration_stop():
    a=news("Example to invest $1 billion in expanding plants")
    for people in ([],[entity(tier="")],[entity()]):
        assert build(people).select(a,DAY)["selected"]
        assert build(people).select(news("Example to invest","$25 million"),DAY)["selected"]
    b=build([entity(tier="Stop"),entity("Peer","T2","B")])
    assert not b.select(a,DAY)["selected"]
    x=b.select(news("Example and Peer placed an order for new steel equipment"),DAY)
    assert x["selected"] and x["entities"]==["B"]
    assert b.select(news("Example","形鋼在庫が減少"),DAY)["selected"]
    assert not build([]).select(news("India Project company subsection suburban"),DAY)["selected"]


def test_site_scope():
    s=build(projects=[dict(project(i),**{"Watch Headline":f"site {i}"})for i in (1,2)])
    x=s.select(news("Report","Example site 1 line A phase II\nSeparately Example site 2 line A phase II"),DAY)
    assert x["match"]=="MULTIPLE_MATCH"
    assert [(m["project"],m["role"])for m in x["projects"]]==[("1","subject"),("2","background")]
    assert x["projects"][0]["status"]=="LIKELY_MATCH"
    y=s.select(news("Example earnings","Competitor site 1 line A phase II"),DAY)
    assert y["selected"] and not y["projects"]
    assert not s.select(news("Example line A"),DAY)["projects"]


def test_identity_and_numbers():
    a=news("Headline","20万2900トン")
    assert input_key(a)!=input_key(dict(a,text="20万2901トン"))
    assert input_key(a)==input_key(dict(a,id="other",title="Update"))
    assert input_key(news("Title"))!=input_key(dict(news("Title"),id="other"))
    assert origin_hash("https://abc.test/a?utm_source=x&id=2")==origin_hash("https://abc.test/a?id=2")
    assert [i["value"] for i in quantities("20万2900トン、5万7600トン")]==["202900","57600"]


def test_no_loss_and_publication():
    s=build()
    a=news("Example confirmed new plant at site")
    x=s.select(a,DAY)
    x["band"]=4
    assert x["legacy"] in ACTIVE and x["selected"]
    stats=dict(selection=dict(pending=0,samples=0),body=dict(fetched=0,searched=0,pending=0,failed=0))
    rows=[dict(uid=str(UUID(int=i)),day=DAY,selected=True,urgent=True,score=80,legacy=True,grouping=str(i),
               info=json.dumps(x),directive="candidate",doc=json.dumps(dict(a,title="Project-"+str(i))),detail=None)for i in range(10)]
    parts=selection_report(stats,rows,date.fromisoformat(DAY))
    assert len({r['text']['link']['url'] for r in parts if "link" in r["text"]})==10
    assert len(selection_report(stats,rows*100,date.fromisoformat(DAY)))<=100
    assert len(rows)==10


def test_selection_resume_update_and_configuration(tmp_path):
    from contextlib import closing
    from src.intelligence_queue import Inbox
    from src.intelligence_watch_local import connect,upsert,invalidate
    from src.intelligence_watch_body import initialize
    from src.intelligence_watch_selection import refresh_selection
    with closing(Inbox(tmp_path/"test.db")) as q:
        db=connect(q)
        initialize(db)
        eng=build().base
        invalidate(db,eng.cfg,eng.projects)
        for i in range(3):
            upsert(db,dict(news("Report","Unlisted"),id=str(i)),0)
        assert refresh_selection(db,eng,DAY,1)["pending"]==2
    with closing(Inbox(tmp_path/"test.db")) as q:
        db=connect(q)
        assert not refresh_selection(db,eng,DAY)["pending"]
        assert not refresh_selection(db,eng,DAY)["processed"]
        assert db.execute("select sum(selected) from selection").fetchone()[0]==0
        new=build([entity("Unlisted")]).base
        invalidate(db,new.cfg,new.projects)
        assert refresh_selection(db,new,DAY)["pending"]==3
        db.execute("update archive set dirty=0")
        refresh_selection(db,new,DAY)
        assert db.execute("select sum(selected) from selection").fetchone()[0]==3
        upsert(db,dict(news("Report","Other"),id="1"),0)
        assert refresh_selection(db,new,DAY)["processed"]==1
        assert db.execute("select sum(selected) from selection").fetchone()[0]==2


def test_provisional_and_cited_sources_do_not_create_fact_links():
    from src.intelligence_watch_selection import references
    preview=news("Report","Example site confirmed East widgets")
    a=dict(preview,text="",coverage="BOILERPLATE")
    s=build()
    x=s.select(a,DAY,preview=preview)
    assert x["selected"] and "PREVIEW" in x["paths"]
    assert not x["entities"] and not x["projects"] and not x["events"]
    s.references=references([{"id":"p","General Sources":[a["id"]]}])
    x=s.select(a,DAY)
    assert x["selected"] and x["sources"]==["p"] and not x["projects"]
