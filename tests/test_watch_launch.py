from datetime import date, timedelta
from src.intelligence_watch_brief import change_kind,indicators,picks,periods
from src.intelligence_watch_ops import gaps
from src.intelligence_watch_specifications import extract_specs

def test_migration_and_repost_not_progress():
    day=date(2031,1,1)
    claim=dict(metric="稼働率",numbers=["40%"],events=[],contrary=False,
               quote="速報を訂正",sources=[dict(published="2030-12-31")])
    data=dict(claims={"1":claim},signal="s",review={})
    prior=dict(token="t",signal="r",claims=[])
    assert change_kind(prior,data,"t",day)[0]=="変化なし"
    prior.update(indicators=indicators(data))
    assert change_kind(prior,data,"t",day)[0]=="根拠追加"
    claim["numbers"]=["20%"]
    assert change_kind(prior,data,"t",day)[0]=="訂正候補"
    assert change_kind(prior,data,"t",day+timedelta(days=3))[0]=="過去事実の新規確認"
    assert change_kind(prior,data,"u",day)[0]=="再確認"

def test_empty_and_calendar():
    assert picks([])==([],[])
    assert periods([],date(2030,2,1))==[]
    for pause in (3,7):
        first=date(2030,1,29)
        day=first+timedelta(days=pause+1)
        assert len(gaps(first,day,{}))==pause
        assert not gaps(first,first,{})

def test_table_no_cross_column_or_missing_box():
    units=[dict(text="Capacity | 5 MTPA | 1 MTPA",page=7,row=1,kind="row",
                cells=["Capacity","5 MTPA","1 MTPA"],headers=["site","Rio","Nara"],
                cell_boxes=[[0,0,3,4],[3,0,6,4],[6,0,9,4]])]
    def run():
        return [r for r in extract_specs(units,company="Aster",site="Nara",other_sites=["Rio"],issuer="Aster")
                if r["scope"]=="table_review"]
    assert run()[0]["capacity"]==["1 MTPA"]
    units[0]["cell_boxes"][2]=None
    assert not run()


def test_goal_does_not_become_operating_capacity():
    from src.intelligence_watch_insights import rank
    from src.intelligence_watch_brief import reason,headline
    day=date(2030,5,3)
    record=("a"*32,str(day),"g",93,"{}",str(day),"新工場の生産能力を年間30万トンに増強した。",
            "a","b","設備増強を計画。来年の立ち上げを目指す。")
    row=rank([record],day,None,{}, {})[0]
    assert "要照合" in headline(row) and "保留" in reason(row)
    assert picks([row])[0]
    assert not picks([dict(row,news=False)])[0]

def test_reversals_not_buried():
    row=dict(uid="x",group="z",key="1",news=True,label="当日公表",score=1,owners=[],
             topic=[],project=False,deal=False,discovery=False,risk=False,weights={},title="新規設備を延期")
    assert picks([row])[0]==[row]
    assert not picks([dict(row,label="過去資料")])[0]

def test_original_link_survives_regrouping():
    from src.intelligence_watch_digest import attach_originals
    class API:
        def send(self,path):
            return {"id":path.split("/")[1],"properties":{"URL":{"url":"https://example.org/news/item"}}}
    row=dict(uid="a"*32,group="g",key="1",news=True,label="当日公表",score=1,owners=[],
             topic=[],project=False,deal=False,discovery=False,risk=False,weights={},title="新規設備を延期")
    attach_originals(API(),[row])
    assert picks([row])[0][0]["original"]=="https://example.org/news/item"

def test_supplement_uses_other_subjects_without_erasing_sources():
    first=dict(uid="a",group="a",key="1",news=True,label="当日公表",score=95,owners=["issuer"],
               topic=[],project=True,deal=True,discovery=False,risk=False,weights={},title="新工場の投資計画を延期")
    other=dict(first,uid="b",group="b",title="Investment postponed")
    top,extra=picks([first,other])
    assert not extra and len(top)==1 and top[0]["related"]==["b"]
    assert "related" not in first
    assert not picks([dict(first,title="新商品開発賞の受賞")])[0]

def test_operating_risks_rescue_and_stop():
    import sqlite3
    import json
    from src.intelligence_watch_platform import retain_operating_risks
    with sqlite3.connect(":memory:") as db:
        db.executescript("""
          CREATE TABLE selection(uid,info,revision,selected,directive,updated);
          CREATE TABLE archive(uid,doc,dirty);
          CREATE TABLE selection_queue(uid);
          CREATE TABLE selection_log(uid,revision,stamp,selected,reason,score);
          INSERT INTO selection_queue VALUES(4);""")
        for i in range(6):
            x=dict(terms=["plant","risk"] if i!=5 else ["risk"],
                   reason="STOP" if i==1 else "WEAK",score=7,paths=[])
            db.execute("INSERT INTO selection VALUES(?,?,1,?,NULL,0)",(i,json.dumps(x),int(i==2)))
            db.execute("INSERT INTO archive VALUES(?,?,?)",(i,'{}',int(i==3)))
        assert retain_operating_risks(db)==[0]
        assert retain_operating_risks(db)==[]
        assert db.execute("SELECT uid FROM selection WHERE directive='review'").fetchall()==[(0,)]
        assert db.execute("SELECT count(*) FROM selection_log").fetchone()[0]==1
