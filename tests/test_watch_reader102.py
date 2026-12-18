from datetime import datetime, timedelta
from uuid import uuid4
import sqlite3,json
from contextlib import closing

import pytest
from src import intelligence_watch_digest as d
from src.intelligence_watch_brief import story,section
from src.intelligence_watch_reading import basic_review,DIGEST
from src.intelligence_watch_allowance import window


def test_review_all_current_and_revised():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
        CREATE TABLE archive(uid,doc,dirty);
        CREATE TABLE body_store(uid,edited,clean,hash,quality);
        CREATE TABLE reading(uid,hash,detail);
        CREATE TABLE selection(uid,info,revision);
        CREATE TABLE rq_hit(uid,topic);""")
        for uid,body in [('unselected','Xenon Corp. signed a contract worth 20 million won.'),('plain','Read me'),('empty','')]:
            db.execute("INSERT INTO archive VALUES(?,'{}',0)",(uid,))
            db.execute("INSERT INTO body_store VALUES(?,NULL,?,?,'FULL_TEXT_VERIFIED')",(uid,body,DIGEST(body)))
        assert basic_review(db,1)==dict(current=2,processed=2,empty=1,detailed=0)
        assert basic_review(db,2)["processed"]==0
        db.execute("UPDATE body_store SET clean='延期',hash=? WHERE uid='unselected'",(DIGEST('延期'),))
        assert basic_review(db,3)["processed"]==1
        assert db.execute("SELECT count(*) FROM body_review").fetchone()[0]==3
        result=json.loads(db.execute("SELECT result FROM body_review JOIN current_body_review USING(uid,signature) WHERE uid='unselected'").fetchone()[0])
        assert not result['formal'] and '延期' in result['mentions']['commercial']
        db.execute("UPDATE body_store SET clean='different' WHERE uid='unselected'")
        counts=basic_review(db,4)
        assert counts["current"]==1 and counts["hash_mismatch"]==1
        assert not db.execute("SELECT 1 FROM current_body_review WHERE uid='unselected'").fetchone()
        assert db.execute("SELECT count(*) FROM body_review").fetchone()[0]==3
        db.execute("UPDATE archive SET dirty=1")
        assert not basic_review(db,4)["current"]


def test_filing_is_not_cancellation():
    r=dict(title='New data center withdrawal',action='',event_lead='Investors submitted a preapplication in Eagle County then withdrew it from a Friday meeting.')
    assert '事前申請' in story(r)[1] and '中止は確認できていません' in story(r)[2]
    r['event_lead']='A possible withdrawal.'
    assert '事前申請' not in story(r)[1]


def test_daily_archive_lost_response_manual_guard_and_new_day(tmp_path,monkeypatch):
    parent,ptr=[str(uuid4()) for _ in range(2)]
    old=[d.rich("old")]
    tree={parent:[]}
    parents={}
    class Api:
        calls=0
        lost=True
        def children(self,pid):
            return tree[pid]
        def send(self,path,body=None,method=None):
            if path=="pages":
                uid=str(uuid4())
                pid=body['parent']['page_id']
                name=body['properties']['title']['title'][0]['text']['content']
                tree[pid].append(dict(type="child_page",id=uid,child_page=dict(title=name)))
                parents[uid]=pid
                tree[uid]=body.get("children",[])
                if self.lost:
                    self.lost=False
                    raise TimeoutError
                return dict(id=uid)
            if path=="blocks/"+ptr:
                if body:old[:]=body["paragraph"]["rich_text"]
                return dict(d.block(*old),id=ptr,parent=dict(page_id=parent))
            return dict(parent=dict(page_id=parents[path.split('/')[1]]))
    api=Api()
    d.save(tmp_path/"pointer.json",dict(block=ptr,last=d.digest(old)))
    monkeypatch.setattr(d,"refresh",lambda *_:({}, {}, [], {}, {}))
    monkeypatch.setattr(d,"window",lambda *_: [])
    monkeypatch.setattr(d,"propose",lambda *_:None)
    cfg=dict(digest=parent,database=parent,migrated={},report=parent,asof='09:17')
    def publish(i):
        now=datetime(2026,2,28,10)+timedelta(days=i)
        return d.run(api,tmp_path,cfg,None,None,now.date(),now)
    with pytest.raises(TimeoutError):publish(0)
    first=publish(0)
    assert publish(0)['already'] and publish(1)['page']!=first['page']
    assert len(tree[parent])==1 and len(tree[tree[parent][0]['id']])==2
    old[:]=[d.rich('user')]
    with pytest.raises(ValueError):publish(1)
    assert old==[d.rich('user')]


def test_backfill_cutoff_is_before_last_slot():
    trial={"start":"2026-12-17T18:15:28+09:00"}
    assert window(datetime.fromisoformat("2026-12-24T14:48:00+09:00"),trial)=="14:48"
    with pytest.raises(RuntimeError):window(datetime.fromisoformat("2026-12-24T18:42:00+09:00"),trial)


def test_front_preserves_vertical_navigation():
    keys=["database","companies","projects","report"]
    ids=[str(uuid4()) for _ in range(5)]
    now=datetime(2026,2,28,10)
    runs=d.front(dict(zip(keys,ids[1:])),now.date(),now,ids[0],[],{},[])
    tail=[r["text"] for r in runs[-5:]]
    assert [x["content"] for x in tail]==["\n\n詳細・週次・月次","\n調査の追加","\n企業","\n案件","\n稼働状態"]
    assert [x["link"]["url"] for x in tail]==list(map(d.url,ids))


def test_units_denial_and_investment_range():
    from src.intelligence_watch_reading import mentions,extract
    from src.intelligence_watch_brief import headline
    assert set(mentions("15 GWh",[])["quantified"])=={"15 GWh"}
    for text in ("A plant was not cancelled.","工場は中止せず稼働した。","案件は撤回しない。"):
        assert not any(x["stage"]=="CANCELLED" for x in extract(text))
    for text in ("Alpha to invest $3 million to $5 million in a new plant","Firm to invest $12 million, says report later retracted"):
        assert headline(dict(title=text))==text


def test_preview_navigation_is_not_deduplication():
    from src.intelligence_watch_brief import extra_section
    top=[dict(day="2026-01-01",owners=["a"])]
    entry=dict(day="2026-01-01",owners=["a","b"],title="利益が赤字に転落")
    assert "別案件" in extra_section(entry,top)
    assert extra_section(dict(entry,day="2026-01-02"),top)=="金融・企業財務"
    assert extra_section(dict(entry,owners=[],title="食品卸のコスト転嫁"),top)=="価格・需給"
