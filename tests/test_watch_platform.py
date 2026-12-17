from datetime import datetime, timedelta
from contextlib import closing
import json
import pytest
from test_watch_selection import build,news,DAY
from src.intelligence_queue import Inbox
from src.intelligence_watch_local import connect,upsert,JST
from src.intelligence_watch_selection import install,refresh_selection
from src.intelligence_watch_body import initialize,store
from src.intelligence_watch_cases import assess
from src.intelligence_watch_reading import annotate
from src.intelligence_watch_platform import install as platform,prepare,batch,status,backfill
from src.intelligence_watch_bulletin import render
from src.intelligence_watch_research import update,conclusion
from src.intelligence_watch_store import transaction


now=datetime.fromisoformat(DAY).replace(tzinfo=JST)


@pytest.fixture
def db(tmp_path):
    with closing(Inbox(tmp_path/"watch.db")) as q:
        db=connect(q)
        initialize(db)
        install(db)
        platform(db)
        yield db


def add(db,uid="a",title="Steel mill expansion",day=DAY):
    a=dict(news(title),id=uid,source="general",published=day,edited=day)
    upsert(db,a,0)
    return a


def scan(db):
    s=refresh_selection(db,build().base,DAY)
    stats=dict(platform=status(db,DAY),queue=0,selection=s)
    assess(db,stats,now,[])
    annotate(db,{}, {},True)
    return stats


def test_missing_legacy_through_reading(db):
    a=add(db)
    scan(db)
    assert not db.execute("SELECT 1 FROM candidates").fetchone()
    prepare(db,now)
    assert len(batch(db,now,2)[0])==1
    store(db,a,"Plant expansion 2 MTPA",a,False)
    db.execute("update archive set dirty=0")
    scan(db)
    assert db.execute("select json_extract(detail,'$.level') from reading").fetchone()[0]==2


def test_lanes_recovery(db):
    with transaction(db):
        for i in range(200):
            add(db,str(i))
        add(db,"past",day="2000-01-01")
    scan(db)
    db.execute("update body_queue set priority=3 where uid='past'")
    db.execute("update selection set urgent=0,info='{}' where uid='past'")
    rows,_=batch(db,now,12)
    assert any(r[0]=='past' for r in rows)
    def fail(*_):
        raise RuntimeError
    result=backfill(db,fail,now)
    assert result['failed']==2 and result['pending']==201
    assert len(batch(db,datetime.now(JST)+timedelta(days=1),250)[0])==201
    with pytest.raises(RuntimeError):
        with transaction(db):
            db.execute("UPDATE archive SET dirty=1")
            raise RuntimeError
    assert not db.execute("select sum(dirty) from archive").fetchone()[0]


def test_current_vs_historical(db):
    add(db,day="2000-01-01")
    stats=dict(mode="READ_ONLY_LOCAL",ok=True,errors=[],cached=False,finished=now.isoformat(),
               selection=dict(pending=1,samples=0),body=dict(fetched=0,pending=1,failed=0,searched=0),
               queue=1,unprocessed=1,platform=status(db,DAY))
    assert any("暫定" in r['text']['content'] for r in render(stats,[],now.date()))
    add(db,"today")
    with pytest.raises(ValueError):
        render(dict(stats,platform=status(db,DAY)),[],now.date())
    # An undated historical import must not block an otherwise fresh report.
    db.execute("UPDATE archive SET doc=json_set(doc,'$.published',''),received='2001-01-01'")
    assert status(db,DAY)['current']==0
    db.execute("UPDATE archive SET received=? WHERE uid='today'",(DAY,))
    assert status(db,DAY)['current']==1
    from src.intelligence_watch_platform import remaining
    db.execute("INSERT INTO platform_batch VALUES(?,?,?,?,?)",(now.timestamp(),'today','A',0,'read'))
    assert remaining(db,now,1)==0
    assert remaining(db,now+timedelta(days=1),1)==1


def test_questions_correction_and_negative_signal(db):
    a=add(db)
    def read(*_):
        return dict(results=[dict(type="bulleted_list_item",id="x",bulleted_list_item=dict(
            rich_text=[dict(plain_text="問い｜mill｜ordered｜delayed/cancelled")]))],has_more=False)
    def apply(a,line,day):
        store(db,a,line,a,False)
        db.execute("update archive set dirty=0")
        stats=scan(db)
        update(db,read,{"research":"x"},now+timedelta(days=day),stats)
        return conclusion(json.loads(db.execute("select result from inquiry order by recorded desc").fetchone()[0]))
    assert apply(a,"Steel mill ordered 1 MTPA",0)=="支持候補のみ"
    assert apply(add(db,"b"),"Steel mill delayed 2 MTPA",1)=="両方向の材料"
    assert apply(a,"Steel mill cancelled 3 MTPA",2)=="反対候補のみ"
    assert apply(a,"Steel mill cancelled 3 MTPA",3)=="反対候補のみ"
    assert db.execute("select count(*) from observation").fetchone()[0]==3
    assert db.execute("select count(*) from current_observation").fetchone()[0]==2
    assert not db.execute("pragma foreign_key_check").fetchall()


def test_incomplete_body_rescues_lead_not_preview_evidence(db):
    from src.intelligence_watch_platform import retain
    a=dict(add(db,title="Report"),text="New beam mill investment 120 MTPA",coverage="preview")
    upsert(db,a,0)
    store(db,a,"",a,False)
    db.execute("update archive set dirty=0")
    scan(db)
    retain(db,build().base,DAY)
    info=json.loads(db.execute("select result from platform_intake").fetchone()[0])
    assert "PREVIEW" in info["paths"] and not info["events"]

