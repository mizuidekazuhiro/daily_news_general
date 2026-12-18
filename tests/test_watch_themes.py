import json
from datetime import date
import pytest
from src.intelligence_watch_themes import collect,combine,INPUTS,due,following,keywords
from src.intelligence_watch_body import quality,DIGEST
from src.intelligence_watch_insights import fiscal,difference,revisions,rank
from src.intelligence_watch_inquiry import stages,interpret


def row(text,status=None):
    return {**dict.fromkeys(INPUTS,''),"調査したいこと":text,"状態":status}


def test_500_rows_property_id_and_loss():
    def fetch(path,body):
        n=int(body.get("start_cursor",0))
        return dict(has_more=n<400,next_cursor=str(n+100),
            results=[dict(id=str(i),parent=dict(data_source_id="s"),
                properties={"renamed":dict(type="title",id="title",title=[dict(plain_text=str(i))])})
                for i in range(n,n+100)])
    cfg=dict(source='s',columns={"title":"title"},migrated={"499":{}})
    assert len(collect(fetch,cfg))==500
    with pytest.raises(ValueError):
        collect(lambda *_:dict(results=[],has_more=False),cfg)
    rows={str(i):row("未登録産業"+str(i))for i in range(500)}
    assert len(combine({},rows,{}))==500


def test_canonical_pause_resume():
    old={"old":["旧テーマ","X/Y","進捗","中止","発注"]}
    mapping={"1":{"qid":"old","fields":old["old"]}}
    assert not combine(old,{"1":row("旧テーマ","Paused")},mapping)
    both=combine(old,{"1":row("旧テーマ"),"2":row("旧テーマ")},mapping)
    assert both=={**old,"2":["旧テーマ","","","",""]}
    assert combine(old,{"1":row("別の企業")},mapping)["old"][1]==""
    assert not combine({},{"3":row("未登録","提案")},{})
    day=date(2026,1,1)
    assert following({"頻度":"毎週"},day)==date(2026,1,8).isoformat()
    assert due({"次回予定":"2030-01-01"},day,True)


def test_unknown_topic():
    assert "養殖" in keywords("養殖の新規事業投資について調査したい")
    x=interpret(["微細藻類の養殖","","","",""],{})
    assert "微細藻類" in str(x["groups"]) and "養殖" in str(x["groups"])


def test_years_and_statistics():
    assert fiscal("FY29",4)==["2028-04-01","2029-03-31"]
    assert fiscal("Q3FY29",4)==["2028-10-01","2028-12-31"]
    assert fiscal("Q1 FY30",4)==["2029-04-01","2029-06-30"]
    assert fiscal("FY29",1)[0]=="2029-01-01"
    assert fiscal("FY29") is None
    a=revisions("preliminary September total (2.1 million metric tons)",2026)
    b=revisions("preliminary October data (1.9 million metric tons) final September data (2.2 million metric tons)",2026)
    record=dict(metric="imports",population="port",unit="t",period="2026-09",product="goods",basis="reported",period_type="month",verified=True)
    x=dict(record,edition=a["2026-09"][0],value=a["2026-09"][1],published="2026-10")
    y=dict(record,edition=b["2026-09"][0],value=b["2026-09"][1],published="2026-11")
    assert difference(x,y)==dict(kind="revision",change="100000")
    for key in ["product","unit","population","basis","metric","period_type"]:
        assert difference(x,{**y,key:"other"}) is None
    assert not difference(y,x) and not difference(x,dict(y,value=None))


def test_ceremony_and_termination():
    assert "着工" not in stages("起工式を実施")
    assert stages("investment postponed")==["延期"]
    assert stages("not cancelled")==["否定・条件要確認"]


def test_no_filler_and_newcomer_revision():
    uid="0"*32
    a=[uid,"2026-01-10",None,84,json.dumps({"headline":["deal"]}),"2026-01-10T07:45Z","商業施設買収","d","v"]
    def pick(rows,known):
        return rank(rows,date(2026,1,11),"2026-01-10",known,{})
    assert not pick([],{})
    x=pick([a],{})[0]
    assert x["news"] and x["discovery"]
    assert not pick([a],{uid:x["key"]})[0]["news"]
    a[-1]="v2"
    assert pick([a],{uid:x["key"]})[0]["label"]=="記事改訂候補"


def test_short_source_integrity():
    s="新工場が稼働した。初出荷は翌月を予定する。"
    meta={"BodyHash":DIGEST(s),"Text Length":len(s),"Full Text Status":"saved"}
    assert "FULL_TEXT_VERIFIED" in quality(s,meta)
    assert "FULL_TEXT_VERIFIED" not in quality(s[:-1],meta)
    assert "FULL_TEXT_VERIFIED" not in quality(s,meta,True)


def test_paired_units():
    from src.intelligence_watch_insights import paired
    assert paired("販売台数、前年の900台から1,250台へ増加","2026-11-01")["data"]==[["公表値",900,1250]]
    assert not paired("販売台数、前年の900台から1,250件へ増加","2026-11-01")
    assert not paired("販売台数、前年の900台から1,250台へ減少","2026-11-01")
