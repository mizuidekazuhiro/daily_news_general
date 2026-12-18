import sqlite3
import pytest

from src.intelligence_watch_body import (DIGEST,children,document,initialize,index,
    search,quality,schedule,drain,enriched)
from src.intelligence_watch_reading import quantities,labels,extract,explain
from src.intelligence_watch_deep import analyze,chunks
from src.intelligence_watch_run import ReadOnly


def block(v,k="paragraph",child=False):
    return {"type":k,"id":"c","has_children":child,k:{"rich_text":[{"plain_text":v}]}}


def test_pages_and_table():
    table={"type":"table_row","table_row":{"cells":[[{"plain_text":"ライン"}],[{"plain_text":"450万トン"}]]}}
    results=iter([dict(results=[block("本文","heading_2"),block("旧工場",child=True)],has_more=True,next_cursor="a"),
                  dict(results=[table],has_more=False),
                  dict(results=[block("注1","quote"),block("要約","heading_2"),block("出典外")],has_more=False)])
    raw,partial=document(children(lambda *_:next(results),"a"),"nikkei")
    assert raw=="旧工場\nライン\t450万トン\n注1" and not partial
    assert list(extract(raw))[0]["values"][0]["value"]=="4500000"


def test_recursion_and_request_boundary():
    with pytest.raises(ValueError):
        children(lambda *_:dict(results=[block("a",child=True)],has_more=False),"b")
    for path,data in [("blocks/"+32*"a"+"/children",{}),("blocks/../children",None)]:
        with pytest.raises(ValueError):
            ReadOnly("")(path,data)


def test_durable_failure_and_recovery(tmp_path):
    import json
    p=tmp_path/"x"
    a=dict(id="1",source="general",edited="y",text="",title="投資")
    db=sqlite3.connect(p,isolation_level=None)
    initialize(db)
    db.execute("create table archive(uid,doc,received,plain,dirty)")
    db.execute("insert into archive values(?,?,0,'',0)",("1",json.dumps(a)))
    schedule(db,a,1)
    def fail(*_):
        raise TimeoutError
    assert drain(db,fail,2)["pending"]==1
    assert enriched(db,a)==a
    db.close()
    db=sqlite3.connect(p,isolation_level=None)
    db.execute("update body_queue set due=0")
    assert drain(db,lambda *_:dict(results=[block("甲"*3000+"試験工場 abc鋼材")],has_more=False),1)["pending"]==0
    assert "試験" in enriched(db,a)["text"] and not enriched(db,dict(a,edited="z"))["text"]
    for k in ("試験工場","試験","ＡＢＣ"):
        assert search(db,k)==["1"]
    index(db,"1","変更")
    assert search(db,"試験工場")==[]
    db.close()


@pytest.mark.parametrize("s,expected",[
 ("Rain ending early. Low 31F\nJavascript is required for you to be able to read premium content.","PAYWALL"),
 ("会員の方はログイン","BOILERPLATE"),("","EMPTY"),("工場を建設…","PARTIAL_TEXT"),
 ("アクセス。","FULL_TEXT_UNVERIFIED"),("Data Source Statement: legal","BOILERPLATE")])
def test_quality(s,expected):
    assert quality(s,{"BodyHash":DIGEST(s)})[0]==expected


@pytest.mark.parametrize("s,n",[
 ("450万トン",4500000),("950万トン",9500000),("1.5 Mtpa",1500000),("4 ktpa",4000),
 ("1 kt",1000),("1 TPA",1),("1 Mt",1000000),("1 crore",10000000),("3 lakh",300000),
 ("1 million metric tons",1000000),("1 billion tons",1000000000),("100 short tons",90.718474),
 ("5億円",500000000),("54百万円",54000000),("5.25%",5.25),("4億7500万ドル",475000000),
 ("1億2,000万円",120000000)])
def test_units(s,n):
    assert float(next(quantities(s))["value"])==n


@pytest.mark.parametrize("s,stage",[("延期","DELAYED"),("撤回","CANCELLED"),("scaled back","REDUCED"),
 ("着工した","CONSTRUCTION_STARTED"),("発注した","ORDERED"),("商業稼働を開始","OPERATION_STARTED"),
 ("投資決定","CONFIRMED"),("試運転を開始","COMMISSIONED")])
def test_events(s,stage):
    assert next(extract("工場"+s))["stage"]==stage


def test_related_links_are_not_business_facts():
    s = "\n".join(["We strive to let you one step ahead","reported by writer",
                   "A mill has commissioned a coating line.","Export volumes rose.",
                   *["Other actor plans new project"]*5,"Address, 82445 R.O.C."])
    assert quality(s,{})[1]=="A mill has commissioned a coating line.\nExport volumes rose."
    assert "Other actor" not in quality(s.replace("Address,","Location," ).replace("R.O.C.",""),{})[1]


def test_boundaries_and_old_articles():
    assert "電炉" not in labels("leaf and hair")
    a=dict(coverage="FULL_TEXT_VERIFIED",text="電炉 100 kt",published="2025")
    p={"a":dict(facts=a["text"],updated="2026")}
    r=dict(links=["a"],decision="analyze",early=False)
    assert not explain(a,r,p,None)["compared"]
    assert explain(a,r,p,dict(a,id="old"))["stage"]=="UNCHANGED"


def test_paid_guard_and_partials():
    s="a."*4000
    spans=list(chunks(s))
    assert set(range(len(s)))==set(i for left,right,_ in spans for i in range(left,right))
    p=dict(public=True,local=True,external=True,screened=True,approved_hash=DIGEST(s),source="test")
    a=dict(text=s,source="test",coverage="FULL_TEXT_VERIFIED")
    with pytest.raises(PermissionError):
        analyze(a,dict(p,external=False))
    bad="cookie: forbidden"
    with pytest.raises(PermissionError):
        analyze(dict(a,text=bad),dict(p,approved_hash=DIGEST(bad)))
    results=iter([dict(facts=[],hypotheses=[])])
    out=analyze(a,p,model=lambda prompt:next(results))
    assert out["covered"]<len(s) and not out["full"] and out["warnings"]
