from contextlib import closing
from collections import Counter
from datetime import datetime
import json
import pytest

from src.intelligence_watch_local import (connect, upsert, evaluate, invalidate, pull, seed, JST,
                                         Inbox, Monitor, key_for, read_feed, metrics)
from src.intelligence_watch_reports import publish
from src.intelligence_watch_settings import Settings
from src.intelligence_watch_evidence import check
from test_intelligence_watch import sample, doc, DAY


def test_host_identity():
    raw = sample()
    raw["targets"].append({"id":"A","Kind":"rss","Enabled":False,"Watch Feed":True})
    raw["entities"][0].update(Status=None, Aliases="Also")
    raw["rules"].append(dict(id="1",RuleType="importance",Keywords="Example",Enabled=True,TagName="firm",Weight=3))
    cfg = Settings(raw)
    assert not cfg.targets and len(cfg.feeds)==1
    assert Monitor(cfg,{}).route(doc("Also"),DAY)["score_delta"]==3
    raw["targets"][0]["Enabled"]=True
    with pytest.raises(ValueError):
        Settings(raw)
    with pytest.raises(ValueError):
        read_feed({"RSS":"https://other.test/"},[])


def test_invalidation_deletion_and_replay(tmp_path):
    raw = sample()
    cfg = Settings(raw)
    stats = dict(errors=[], alerts=[], sources={}, added=0, evaluated=Counter(),entities=[])
    path = tmp_path/"watch.db"
    with closing(Inbox(path)) as q:
        db = connect(q)
        invalidate(db,cfg,{})
        for i,s in enumerate(["Alias site confirmed", "unrelated", "Alias site confirmed"]):
            upsert(db, dict(doc(s,str(i)),seen=DAY))
        evaluate(db,Monitor(cfg,{}),DAY,stats,1)
        raw["entities"][0].update(Aliases="Alias")
        cfg = Settings(raw)
        invalidate(db,cfg,{})
        assert db.execute("SELECT sum(dirty) FROM archive").fetchone()[0]==2
        evaluate(db,Monitor(cfg,{}),DAY,stats,1)
        assert stats["added"]==2
    with closing(Inbox(path)) as q:
        db = connect(q)
        now = datetime.fromisoformat(DAY).replace(tzinfo=JST)
        metrics(db,stats,now)
        assert stats["pending"]==2 and stats["duplicates"]==1
        assert len(publish(tmp_path,db,stats,now,cfg))==3
        raw["entities"][0]["Watch"]="Stop"
        cfg=Settings(raw)
        invalidate(db,cfg,{})
        evaluate(db,Monitor(cfg,{}),DAY,stats,1)
        assert db.execute("SELECT count(*) FROM candidates WHERE state='proposal'").fetchone()[0]==0
        # Open discovery before registration, alias hit, then explicit stop.
        for key in ("0","2"):
            history = db.execute("SELECT result FROM history WHERE uid=? ORDER BY rowid",(key,))
            assert [json.loads(z[0])["primary"] for z in history] == ["T3","T1",None]


def test_cursor_rollback(tmp_path):
    def broken():
        yield doc("ok")
        raise RuntimeError()
    with closing(Inbox(tmp_path/"watch.db")) as q:
        db = connect(q)
        with pytest.raises(RuntimeError):
            pull(db, "x",broken(),1,{})
        assert not db.execute("SELECT * FROM archive").fetchone()
        f=tmp_path/"bad"
        f.write_text("test")
        with pytest.raises(ValueError):
            seed(db,f,"bad",DAY)


def test_reject_country_government_or_added_text():
    raw=sample()
    raw["rules"].append(dict(id="x",RuleType="country",TagName="West",Keywords="Western",Enabled=True,Weight=0))
    cfg=Settings(raw)
    r=dict(quote="West operations",subject="West",kind="company",quantities=[],material=True)
    for v in (r,dict(r,kind="government"),dict(r,subject="West PLC")):
        assert not check(r["quote"],v,cfg)["investigate"]


def test_committed_only_and_profiles(tmp_path):
    from src.intelligence_watch_reports import confirmed_section, profiles
    from src.intelligence_watch_local import brief
    event = dict(ProcessingStatus="Committed",Article=["a"],Project=["p"],EventId="1",
                 id="b",EventDate=DAY,Name="Example <confirmed>")
    rows = [event,event,dict(event,EventId="2",ProcessingStatus="NeedsReview",Name="bad"),
            dict(event,EventId="3",Article=[],Name="bad")]
    section = confirmed_section(rows,DAY,DAY)
    assert section.count("&lt;confirmed&gt;")==1 and "bad" not in section
    assert "不明" in confirmed_section(None,DAY,DAY)
    with closing(Inbox(tmp_path/"watch.db")) as q:
        db = connect(q)
        cfg = Settings(sample())
        upsert(db,doc("Example <site>"))
        records = list(brief(db,cfg,Monitor(cfg,{}),[]))
        html = "".join(profiles(records))
        assert "&lt;site&gt;" in html and "<site>" not in html
