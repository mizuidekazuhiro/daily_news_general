"""Cross-company fixtures, intentionally distinct from the production queries."""
from datetime import datetime,timedelta
import pytest
from test_watch_platform import db,add,scan,now,JST
from src.intelligence_watch_research import definitions,update
from src.intelligence_watch_inquiry import interpret,compile_query,stages,matcher,locate,norm
from src.intelligence_watch_allowance import capture,available,window,summary,SLOTS
from src.intelligence_watch_platform import prepare
from src.intelligence_watch_body import store


def page(lines,offset=0):
    return dict(has_more=False,results=[dict(id=str(n),type="bulleted_list_item",
        bulleted_list_item=dict(rich_text=[dict(plain_text=t)])) for n,t in enumerate(lines,offset)])


def test_questions():
    q=["新規調査","停止｜Off","", "何を｜A+B/C"]+["問"+str(j) for j in range(110)]
    def read(path,_):
        return dict(page(q[:50]),has_more=True,next_cursor="more") if "?" not in path else page(q[50:],50)
    assert len(definitions(read,"x")[0])==112
    plan=interpret(["XYZのDelta及びAlphaにおける形鋼ミルの設備発注先を調査","","","",""],{})
    assert "Delta" in plan["sites"]
    tests=compile_query(plan)
    def find(lines):
        return locate(list(map(norm,lines)),tests,matcher([]),matcher([]))
    assert find(["XYZ","Delta","Structural","Mill"])["weak"]
    assert not find(["YZX Delta Structural Mill"])
    assert not find(["XYZ Beta Structural Mill"])
    assert find(["XYZ Alpha universal mill"])["weak"]
    assert find(["XYZ Delta Ｈ‑Ｂｅａｍｓ"])["weak"] is False


@pytest.mark.parametrize("line,expected",[
    ("注文する予定","発注予定"),("注文手続き中","発注手続中"),("発注済み","発注"),
    ("has received an order","受注"),("発注を延期した","延期"),("発注をキャンセルした","中止・撤回"),
    ("既存設備を更新する","更新"),("追加設備を導入する","増設"),
    ("Orders for the project have been placed","発注"),("Orders have not been placed","否定・条件要確認"),
    ("civil work underway","土木工事"),("steel mill ordered 1 MTPA","発注")])
def test_verbs(line,expected):
    assert stages(line)==[expected]


def test_amendment_and_replay(db):
    a=add(db,day="2019-01-01")
    lines=["問い｜Delta+設備"]
    def run(n,line):
        store(db,a,line,a,False)
        db.execute("UPDATE archive SET dirty=0")
        stats=scan(db)
        update(db,lambda *_:page(lines),dict(research="t"),now+timedelta(hours=n),stats)
        return stats['platform']
    assert "1件" in run(0,"Delta\n設備を発注済み 1 MTPA")["brief"]
    assert "改訂候補 1" in run(1,"Delta\n設備を発注済み 2 MTPA")["brief"]
    assert run(2,"Delta\n設備を発注済み 2 MTPA")["scanned"]==0
    lines[0]="停止｜"+lines[0]
    assert run(3,"Delta\n設備を発注済み 2 MTPA")["topics"]==0
    assert not db.execute("SELECT * FROM rq_hit").fetchall()
    assert db.execute("SELECT count(*) FROM rq_history").fetchone()[0]==3


def test_caps_and_recovery(db):
    t=datetime.now(JST)
    trial={"start":t.replace(hour=0,minute=0).isoformat(),"missing":500}
    assert window(t.replace(hour=14,minute=48),trial)=="14:48"
    with pytest.raises(RuntimeError):
        window(t+timedelta(days=7),trial)
    for n in range(5):
        add(db,str(n))
    prepare(db,t)
    def crash(*args):
        raise KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        capture(db,crash,t,2,"09:00")
    assert available(db,t,"09:00")==95
    assert capture(db,lambda *_:page([]),t,5,"09:00")["fetched"]==4
    assert available(db,t,"09:00")==91
    for i in range(451):
        db.execute("INSERT INTO allowance(day,uid,slot) VALUES(?,?,?)",(t.date().isoformat(),"t"+str(i),SLOTS[min(3,(i+29)//120)]))
    assert all(available(db,t,k)==0 for k in SLOTS)
    assert available(db,t+timedelta(days=1),"09:00")==96
    assert summary(db,t,trial)['days'][0]['quality']['interrupted']==1


def test_published_link_roundtrip():
    from src.intelligence_watch_bulletin import publication_url
    link="https://example.org/a+b?q=x+y%2Bz#s+v"
    assert publication_url(link)=="https://example.org/a+b?q=x%20y%2Bz#s+v"
    assert publication_url(publication_url(link))==publication_url(link)
    assert publication_url("https://example.org/x+y")=="https://example.org/x+y"


def test_body_correction_while_already_queued(db):
    article=add(db)
    store(db,article,"first report",article)
    db.execute("INSERT OR IGNORE INTO selection_queue VALUES('a',123,'new')")
    first=tuple(db.execute("SELECT * FROM selection_queue WHERE uid='a'").fetchone())
    stamp=db.execute("SELECT fetched FROM body_store WHERE uid='a'").fetchone()[0]
    store(db,article,"corrected report",article,replay=True)
    assert [tuple(x) for x in db.execute("SELECT * FROM selection_queue WHERE uid='a'")]==[first]
    assert tuple(db.execute("SELECT fetched,raw FROM body_store WHERE uid='a'").fetchone())==(stamp,"corrected report")
    db.execute("DELETE FROM selection_queue WHERE uid='a'")
    store(db,article,"a later correction",article,replay=True)
    assert db.execute("SELECT reason FROM selection_queue WHERE uid='a'").fetchone()[0]=="text"


def test_duplicate_reference_keeps_late_question_numbers():
    from src.intelligence_watch_bulletin import question_links
    refs=question_links({"links":[(i,"d"*32) for i in range(1,15)]})
    assert len(refs)==1
    assert "11,12,13,14" in refs[0]["text"]["content"]
