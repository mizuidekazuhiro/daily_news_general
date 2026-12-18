import sqlite3
from datetime import date
import pytest
from src.intelligence_watch_brief import picks,headline,change_kind,indicators
from src.intelligence_watch_bounds import partition,preview_text


def news(i,t,**fields):
    return dict(uid=str(i),key=str(i),title=t,news=True,label="当日公表",topic=[],project=True,
                owners=["owner"],score=90-i,action="",weights={},day="2031-05-01",
                deal=True,risk=False,discovery=False,**fields)


def test_one_owner_many_events():
    rows=[news(i,t) for i,t in enumerate(["工場Aが建設延期","工場Bで製造を停止","設備C発注","別会社を買収","価格改定"])]
    top,more=picks(rows)
    assert len(top)==3 and len(more)==2
    assert {r["uid"] for r in top+more}==set("01234")
    assert len(picks([rows[0],dict(rows[0],uid="7")])[0])==1


@pytest.mark.parametrize("a,b",[
    ("Alpha buys gas turbine at Plant Z","Alpha buys steam turbine at Plant Z"),
    ("製品の販売を中止","製品の販売中止を回避"),
    ("工場を停止","工場で操業再開"),("米国で投資計画","米国で投資計画を否定"),
    ("海外企業、米国で電炉新設に100億円追加投資","海外企業、台湾で炉改修に100億円追加投資"),
    ("製鉄所の形鋼圧延を発注","製鉄所の連鋳設備を発注"),
    ("需要予測の速報","需要予測の確報")])
def test_different(a,b):
    assert len(picks([news(0,a,amount=100),news(1,b,amount=100)])[0])==2


def test_matching_coverage():
    left=news(0,"New customer to invest $150 million in solar assets")
    top,_=picks([left,news(1,left["title"])])
    assert len(top)==1 and top[0]["other"]==["1"]
    assert not left.get("other")


def test_guard_translation():
    for t in ["Company denies plans to invest $450 million","Z wins share of EU import quota at 1..2 million tonnes"]:
        assert t in headline(dict(title=t))


def test_teasers_and_specifications():
    wall="【特集】誰が？ 【広告】どこで？ 【講演】何を？ 見逃し配信 Copyright © Company"
    assert not preview_text(wall)
    for s in ["【Ａ製造】前年比+20% 【Ｂ開発】前年比+30% 【Ｃ物流】前年比−10% …すべての社で黒字転換？来期も続く？",
              "Select market data provided by A. Copyright 2024. Domestic exports grew 15% to 30 mt.",
              "本文です。\n表1　拠点 | 能力\n甲 | 1 MTPA\n※仕様は契約時のものです。"]:
        assert preview_text(s)==s
    assert partition("Invest in 900 stocks & ETFs. Start from just $1.\nSales fell 15% year over year.")=={0:"promotion"}


def test_fact_context():
    c=dict(metric="設備",events=[],numbers=["40%"],maker="A",quote="設備",sources=[],contrary=False)
    a=dict(claims={"a":c},signal="v",review={})
    old=dict(token="t",claims=["a"],signal="v",indicators=indicators(a))
    c["maker"]="B"
    assert change_kind(old,a,"t",date.today())[0]=="再確認"


def test_metadata_refresh_does_not_destroy_body_index():
    from src.intelligence_watch_local import upsert
    from src.intelligence_watch_body import initialize,store
    db=sqlite3.connect(":memory:")
    db.execute("CREATE TABLE archive(uid TEXT PRIMARY KEY,origin,received,doc,plain,digest,dirty,result)")
    initialize(db)
    a=dict(id="uid",source="general",title="設備",text="抜粋",published="2031-05-01",edited="now",coverage="preview")
    upsert(db,a)
    store(db,a,"本文後半には海底ケーブルがある。",{})
    upsert(db,dict(a,processed=True))
    assert db.execute("select count(*) from watch_search where watch_search match '海底ケーブル'").fetchone()[0]==1


def test_adjacent_service_menus_do_not_hide_real_event_or_statistical_table():
    from src.intelligence_watch_bounds import partition
    intro="Events\nOur conferences offer networking opportunities to all exhibitors.\nVideos\nOur briefings and webinars can be watched here."
    text="Production in April reached 800 tonnes.\n02 May | Price | 45\nNote: preliminary."
    assert partition(intro+"\n"+text+"\n02 May | General News")==dict.fromkeys(range(4),"service_card")|{7:"dated_link"}
    assert not partition("Events\nThe two events generated networking opportunities in May.\n"+text)
    assert not partition(intro.replace("conferences","2 conferences")+"\n"+text)


def test_author_bio_with_and_without_line_break():
    from src.intelligence_watch_body import quality
    lead="Equipment installed in Q3 reduces emissions by 20,000 tonnes per year."
    bio="I graduated from the University of Example in 2022. I now write about industrial machinery and market news."
    for gap in ("\n",""," "):
        raw=lead+gap+bio
        assert preview_text(raw)==lead
        assert quality(raw,{})[1]==lead
    for raw in (lead, "I graduated from a local college and joined the supplier in 2017.",
                'The reporter said, "'+bio+'"', bio+" Sales rose 30%."):
        assert preview_text(raw)==raw


def test_interview_with_question_headings_is_not_a_card_wall():
    text="Industry outlook improved. The company announced a new target.\nWhat changed?\nCapex rose to $900 million.\nWhen?\nNext year.\nWhy?\nOrders grew sharply.\nSubscribe to our newsletter\nCopyright © Example. All rights reserved"
    assert "Capex rose" in preview_text(text)
