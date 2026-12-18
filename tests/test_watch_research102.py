"""Retrieval cues are not confirmation. Use synthetic, in-memory articles."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from src.intelligence_watch_inquiry import scan, followups, interpret, lead_word, lead_rules, norm
from src.intelligence_watch_insights import classify_evidence


@pytest.fixture
def records():
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.executescript("""
        CREATE TABLE archive(uid PRIMARY KEY,doc,dirty);
        CREATE TABLE selection(uid PRIMARY KEY,revision,day,info);
        CREATE TABLE selection_queue(uid PRIMARY KEY);
        CREATE TABLE body_store(uid PRIMARY KEY,clean,edited);
        CREATE TABLE body_queue(uid PRIMARY KEY,attempts);
        """)
        yield db


def add(db, uid, title, reason="", attempts=0):
    db.execute("INSERT INTO archive VALUES(?,?,0)", (uid,json.dumps(dict(title=title,edited="v1"))))
    db.execute("INSERT INTO body_queue VALUES(?,?)", (uid,attempts))
    db.execute("INSERT INTO selection VALUES(?,'1','2023-02-03',?)",(uid,json.dumps(dict(reason=reason))))


def test_retrieve_then_recheck_and_pause(records):
    db=records
    questions={"one":["食品の価格転嫁","食品+成約価格","","","実売価格"]}
    add(db, "first", "食品、来月に値上げを予定")
    add(db, "stop", "食品の販売価格改定", reason="STOP")
    add(db, "max", "食品の販売価格改定", attempts=3)
    add(db, "other", "輸送費を値上げ")
    def tick(q, day):
        now=datetime(2024,3,4,tzinfo=timezone.utc)+timedelta(days=day)
        plans,hits,_,_=scan(db,q,now,{})
        followups(db,plans,hits,now)
        return hits
    h=tick(questions,0)["one"]["first"]
    assert h["weak"] and h["method"]=="lead" and not h["evidence"]
    assert db.execute("SELECT uid,matched FROM rq_followup").fetchall()==[("first","値上げ")]
    tick(questions,1)
    assert db.execute("SELECT COUNT(*) FROM rq_followup").fetchone()[0]==1
    db.execute("DELETE FROM body_queue WHERE uid='first'")
    db.execute("UPDATE selection SET revision='2' WHERE uid='first'")
    s="食品の成約価格は前年比3%増加"
    db.execute("INSERT INTO body_store VALUES('first',?,'v1')",(s,))
    updated=tick(questions,2)["one"]["first"]
    assert not updated["weak"] and updated["method"]=="line"
    assert db.execute("SELECT COUNT(*) FROM rq_followup").fetchone()[0]==0
    _,_,claims,_=classify_evidence(interpret(questions["one"],{}),
        [dict(updated,uid="first",lines=[(1,s)])],[])
    assert len(claims)==1
    tick({},3)
    assert not db.execute("SELECT uid FROM rq_hit").fetchall()
    assert db.execute("SELECT COUNT(*) FROM rq_history WHERE uid='first'").fetchone()[0]==3


def test_partnership_is_only_an_issuer_lead(records):
    master={"entity":{"a":dict(Name="Pine Lab",Country="Utopia",Status="Active")}}
    plans={"q":["蓄電池の協業先","Utopia+蓄電池","","",""]}
    add(records,"issuer","Pine Lab sets up a JV")
    add(records,"not_issuer","Alpine Lab sets up a JV")
    now=datetime(2024,3,1,tzinfo=timezone.utc)
    p,h,_,_=scan(records,plans,now,master)
    assert set(h["q"])=={"issuer"}
    assert h["q"]["issuer"]["weak"]
    assert h["q"]["issuer"]["lead"].startswith("企業別資料")
    master["entity"]["a"]["Status"]="Paused"
    _,h,_,_=scan(records,plans,now+timedelta(minutes=1),master)
    assert not h["q"]


def test_missing_signal_never_crosses_a_country_scope():
    plan=interpret(["セメントの価格転嫁","Orchid+セメント+価格改定","","",""],{})
    rule=lead_rules({"q":plan},None)["q"]
    assert lead_word(rule,norm("Orchid cement price increase"),"")
    assert not lead_word(rule,norm("Peach cement price increase"),"")
    assert not lead_word(rule,norm("Orchid cement"+" x"*180+" price increase"),"")
