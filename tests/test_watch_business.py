import json
import sqlite3
from datetime import date
import pytest

from src.intelligence_watch_themes import combine,INPUTS,following,integrate
from src.intelligence_watch_insights import answer,assessment,comparable
from src.intelligence_watch_inquiry import interpret,compile_query,locate,norm,matcher


def config(**kw):
    return {**dict.fromkeys(INPUTS,""),"調査したいこと":"セメント業界の設備投資を調べたい。",**kw}


@pytest.mark.parametrize("field",["国・地域","対象企業","業界・製品","補足条件","優先度","頻度"])
def test_independent(field):
    rows={str(i):config(**{field:x}) for i,x in enumerate(["Vietnam","Indonesia","Vietnam"])}
    assert len(combine({},rows,{}))==3
    rows["0"]["状態"]="Paused"
    assert set(combine({},rows,{}))=={"1","2"}
    rows["0"]["状態"]="Active"
    assert len(combine({},rows,{}))==3


def test_scope():
    for site,other in [("Vietnam","Indonesia"),("Indonesia","Vietnam")]:
        f=combine({},{"a":config(**{"国・地域":site})},{})["a"]
        p=interpret(f,{})
        def check(t):
            return locate([norm(t)],compile_query(p),matcher([]),matcher([]))
        assert check(site+" cement investment")
        assert not check(site)
        assert not check(other+" cement investment")


def test_new_words():
    p=interpret(["XYZのDeltaにおける形鋼の光通信材料と新技術","","","",""],{})
    assert "光通信材料" in str(p["groups"])
    assert not p["entities"]


def test_missing_row():
    db=sqlite3.connect(":memory:")
    snapshot={x:config() for x in ["a","b"]}
    db.execute("create table theme_config(t real primary key,data text)")
    db.execute("insert into theme_config values(1,?)",(json.dumps(snapshot),))
    db.commit()
    def read(*_):
        return dict(has_more=False,results=[dict(id="c",parent=dict(data_source_id="s"),
                properties={k:dict(id=k,type="rich_text",rich_text=[dict(plain_text=v)]) for k,v in config().items()})])
    assert set(integrate(db,read,dict(source="s",columns={k:k for k in INPUTS},migrated={}),{},2))=={"a","b","c"}


def test_cross_sentence_exclusion():
    f=["North Siteの設備発注","North Site+arc furnace","","",""]
    def classify(text):
        d=dict(weak=False,lines=[(7,text)],url="https://example.org/doc",page=2)
        return answer(f,interpret(f,{}),[],[d],{"answer":"従来計画"})
    assert not classify("North Site arc furnace is in planning. South Site placed an order.")["claims"]
    good="North Site arc furnace order was postponed."
    assert "再確認" in classify(good)["text"]
    assert "従来計画" in classify(good)["text"]
    assert classify(good)["signal"]==classify(good+" "+good)["signal"]


def test_no_headline():
    f=["協業可能な会社","foo","","",""]
    h=dict(uid="x",weak=False,title="foo会長受賞",lines=[(1,"foo 1万トン")])
    a=answer(f,interpret(f,{}),[h],[],{})
    assert "受賞" not in a["text"] and a["ledger"][0][1]=="E" and "判断保留" in a["text"]


def test_calendar_and_comparisons():
    assert following({"頻度":"毎月"},date(2024,1,31))=="2024-02-29"
    assert comparable("出荷は前月末比6100トン（9.6%）減の5万7600トン。","d")["data"]==[["出荷",63700,57600]]
    assert not comparable("出荷は前月比5台減の10トン。","d")
    assert not assessment([dict(id="b",observed="2026-06",side="against")],"2026-05")["evidence"]



def test_second_edition_and_lost_creation_receipt(tmp_path,monkeypatch):
    from src import intelligence_watch_digest as d
    from uuid import uuid4
    from datetime import datetime
    parent=str(uuid4())
    ptr=str(uuid4())
    text=[d.rich("old")]
    pages={}
    class Api:
        calls=0
        lost=True

        def children(self,pid):
            if pid==parent:
                return [dict(type="child_page",id=i,child_page=dict(title=v[0])) for i,v in pages.items()]
            return pages[pid][1]

        def send(self,path,body=None,method=None):
            if path=="pages":
                uid=str(uuid4())
                pages[uid]=(body["properties"]["title"]["title"][0]["text"]["content"],body["children"])
                if self.lost:
                    self.lost=False
                    raise TimeoutError()
                return dict(id=uid)
            if path=="blocks/"+ptr:
                if body:
                    text[:]=body["paragraph"]["rich_text"]
                return dict(d.block(*text),id=ptr,parent=dict(page_id=parent))
            assert path.startswith("pages/")
            return dict(parent=dict(page_id=parent))
    api=Api()
    d.save(tmp_path/"pointer.json",dict(block=ptr,last=d.digest(text)))
    monkeypatch.setattr(d,"refresh",lambda *_:({}, {}, [], {}, {}))
    rev=["initial"]
    monkeypatch.setattr(d,"window",lambda *_: [])
    monkeypatch.setattr(d,"rank",lambda *_:[dict(uid="a",key=rev[0],topic=[],score=0,news=False)])
    monkeypatch.setattr(d,"layout",lambda *_:[d.block(d.rich(rev[0]))])
    monkeypatch.setattr(d,"propose",lambda *_:None)
    def publish():
        return d.run(api,tmp_path,dict(digest=parent,database=parent,migrated={}),None,None,date.today(),datetime.now())
    with pytest.raises(TimeoutError):
        publish()
    first=publish()["page"]
    assert publish()["already"] and len(pages)==1
    rev[0]="correction"
    second=publish()["page"]
    assert second!=first and publish()["already"] and len(pages)==2
    pages[second][1].append(d.block(d.rich("manual")))
    with pytest.raises(ValueError):
        publish()
    assert len(pages)==2


def test_secondary_dates_are_not_a_production_schedule():
    from src.intelligence_watch_insights import rank,unique
    def data(i,headline,preview):
        return [str(i)*32,"2026-02-03",None,78,json.dumps({"entities":["a"]}),"2026-02-03T00:00Z",headline,"x",None,preview]
    sample=[data(1,"出資","テスト工場に2億ドル投資、2026年2月発表"),
            data(2,"Capital investment","Firm approved $200 million for construction"),
            data(3,"投資","テスト工場に2億ドル投資、2027年3月に稼働予定")]
    result=rank(sample,date(2026,2,3),None,{}, {})
    assert all("2026年2月の予定" not in r["action"] for r in result)
    pick=unique(result)
    assert len(pick)==1 and len(pick[0]["other"])==2 and "2027年3月" in pick[0]["action"]
