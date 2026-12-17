from contextlib import closing
from datetime import datetime, timedelta
import json
import time

import pytest
from src.intelligence_watch_cases import decide, capacity, assess
from src.intelligence_watch_local import connect, Inbox, evaluate, invalidate, Monitor, upsert, JST
from src.intelligence_watch_trial import review, validate, company
from src.intelligence_budget import Budget, TRIAL, PHASE_LIMIT
from src.intelligence_watch_preview import issue, stage_preview
from src.intelligence_watch_settings import Settings
from test_intelligence_watch import sample, doc, DAY
from collections import Counter


def test_preserve_thousands_in_anchor():
    from src.intelligence_watch import alternatives, Lexicon
    tokens = alternatives("12,000 units|別名、A,B,1,234,567")
    assert tokens == ["12,000 units", "別名", "A", "B", "1,234,567"]
    index = Lexicon({"target": tokens})
    assert not index.find("12 unrelated 70,000 units")
    assert index.find("12,000 units") == {"target"}


def fact(**kw):
    v=dict(project="P",asset="furnace",product="product",as_of="2026-01-01",stage="投資決定",
           existing=450,after=950,status="Committed",source="S",unit="10kt/y",country="A",kind="capacity")
    return {**v,**kw}


@pytest.mark.parametrize("stage,num",[("中止",None),("延期",None),("閉鎖",-450),
                                     ("着工",500),("試運転",500),("商業稼働",500),("基本合意",None)])
def test_capacity(stage,num):
    v=fact(stage=stage,as_of="2026-01-02",after=0 if stage=="閉鎖" else 950)
    r=list(capacity([v,fact(),v,fact(early=True,after=4000),fact(status="NeedsReview",after=200)]))
    assert len(r)==1 and r[0]["net"]==num


def test_shrinking_conflict():
    assert list(capacity([fact(after=200)]))[0]["net"]==-250
    assert list(capacity([fact(),fact(after=200)]))[0]["conflict"]
    assert len(list(capacity([fact(),fact(product="other")])))==2
    assert list(capacity([fact(kind="actual")]))[0]["net"] is None


def test_offline_sink_and_edition():
    class Fake:
        scope="fixture"
        count=0
        data=None
        def read(self,target):
            return self.data
        def replace(self,target,data):
            self.count+=1
            self.data=data
    sink=Fake()
    sent=set()
    e=dict(project="P",revision="v",sources=["s"],status="Committed",available=DAY+"T09:00:00+09:00",
           channels=["am","pm"],previous="a",change="b",meaning="c",next="d")
    assert not list(issue([e],sent,DAY+"T06:00:00+09:00","am"))
    data=list(issue([e,e],sent,DAY+"T17:00:00+09:00","pm"))
    assert len(data)==1
    for _ in range(2):
        stage_preview(sink,"fixture","fixture",data)
    assert sink.count==1
    with pytest.raises(ValueError):
        stage_preview(sink,"other","fixture",data)


def test_state_old_and_multiple():
    r=dict(links=["p"],decision="analyze")
    p={"p":{"id":"p","General Sources":[],"Nikkei Sources":[],"Last Updated":DAY}}
    a=dict(id="a",published="2001-01-01")
    assert decide(a,r,p,False)[0]=="参考情報"
    assert decide(dict(a,published=DAY),r,p,False)[0]=="続報候補"
    assert decide(a,dict(r,links=["p","q"]),p,False)[0]=="人間確認"
    assert decide(a,r,p,True)[0]=="重複"


def test_durable_replay(tmp_path):
    cfg=Settings(sample())
    stats=dict(evaluated=Counter(),added=0,alerts=[],queue=0)
    now=datetime.now(JST)
    with closing(Inbox(tmp_path/"x")) as q:
        db=connect(q)
        invalidate(db,cfg,{})
        upsert(db,dict(doc("Example site confirmed"),processed=True))
        evaluate(db,Monitor(cfg,{}),DAY,stats,1)
        assess(db,stats,now,[])
        assert stats["processed_local"]==1
        assess(db,stats,now+timedelta(days=1),[])
        assert stats["processed_local"]==0


def test_trial_fence(tmp_path):
    b=Budget(tmp_path/"local")
    with closing(b.connect()) as db:
        db.execute("CREATE TABLE trial(id,start,end)")
        db.execute("INSERT INTO trial values(1,?,?)",(time.time()-10,time.time()+100))
    b.reserve("1",TRIAL,10000)
    with pytest.raises(RuntimeError):
        b.reserve("2",TRIAL,100)
    b.finish("1",dict(input_tokens=2,output_tokens=1),"ok",{"x":1})
    assert b.reserve("1",TRIAL,10000)=={"x":1}
    with pytest.raises(RuntimeError):
        b.reserve("cost",TRIAL,PHASE_LIMIT)
    for n in range(2,11):
        b.reserve(str(n),TRIAL,10000)
        b.finish(str(n),dict(input_tokens=1,output_tokens=1),"ok",{})
    with pytest.raises(RuntimeError,match="Daily"):
        b.reserve("11",TRIAL,5000)
    with closing(b.connect()) as db:
        db.execute("UPDATE trial SET end=0")
    with pytest.raises(RuntimeError,match="Trial"):
        b.reserve("12",TRIAL,5000)


def test_invalid_evidence():
    with pytest.raises(ValueError):
        review("unapproved",set())
    v=dict(actor="Area",entity_type="place",source="Area $200M",value="20",unit="M",
           partner="",period="",product="",place="",asset="")
    assert "value" in validate(v["source"],v)
    assert "unit" in validate(v["source"],v)
    assert not company(v["source"],v,[])

@pytest.mark.parametrize("amount,unit", [("$59M","$M"),("NT$59bn","NT$bn"),("$59 billion","$ billion"),("59%","%")])
def test_currency_and_scale_bound_to_source(amount,unit):
    from src.intelligence_watch_trial import literal_pair
    v=dict(actor="",entity_type="other",source=amount,value="59",unit="",
           partner="",period="",product="",place="",asset="")
    assert literal_pair(amount,v)==("59",unit)
    assert "unit" in validate(amount,dict(v,unit=unit.lstrip("NT$%")))
    assert validate(amount,dict(v,unit=unit))==[]
    assert literal_pair(amount+" 59",v) is None
    assert literal_pair(amount+"/ton",v) is None
