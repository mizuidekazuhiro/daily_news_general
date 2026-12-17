import json
from datetime import date
from uuid import uuid4

import pytest
from src.intelligence_watch_bulletin import digest, render, sync, text

OK = dict(finished="2026-12-17T09:03:00+09:00", mode="READ_ONLY_LOCAL",
          errors=[], ok=True, cached=False, unprocessed=0, states={}, new_articles=1)


@pytest.mark.parametrize("change", [dict(ok=False),dict(cached=True),dict(unprocessed=1),
                                     dict(finished="2026-12-16T09:03:00+09:00")])
def test_refuse_stale(change):
    with pytest.raises(ValueError):
        render({**OK,**change},[],date(2026,12,17))


def test_scoped_sync(tmp_path):
    path = tmp_path/"revision.json"
    t = dict(block="b",page="p")
    block = dict(id="b",parent={"page_id":"p"},type="paragraph",paragraph={"rich_text":[text("old")]})
    path.write_text(json.dumps(dict(block="b", last=digest([text("old")]))))
    calls = []
    def update(body):
        calls.append(body)
        block["paragraph"]["rich_text"]=body
        raise TimeoutError()
    def send():
        return sync(path,t,[text("next")],lambda:block,update)
    assert send()
    assert not send()
    block["parent"]["page_id"]="different"
    with pytest.raises(ValueError):
        send()
    block["parent"]["page_id"]="p"
    block["paragraph"]["rich_text"]=[text("operator change")]
    with pytest.raises(RuntimeError):
        send()
    assert len(calls)==1


def test_notion_roundtrip():
    merged = text("one two")
    merged["annotations"].update(italic=False, color="default")
    assert digest([text("one "),text("two")]) == digest([merged])
    assert digest([text("one "),text("two",bold=True)]) != digest([merged])
    assert digest([text("one "),text("two",str(uuid4()))]) != digest([merged])


def test_windows_and_projects():
    r = dict(uid=str(uuid4()),doc=json.dumps(dict(published="2026-12-17",title="<b>EXAMPLE</b>")),
             result=json.dumps(dict(decision="signal",early=True)),task="check",
             project=str(uuid4()), state="続報候補",priority=0,digest="same")
    items = render(OK,[r,dict(r,uid=str(uuid4()))],date(2026,12,17))
    report = "".join(x["text"]["content"] for x in items)
    assert report.count("EXAMPLE")==1 and report.count("続報 1案件")==3
    assert "初期兆候" in report and "<b>" not in report

def test_follow_on_limits():
    from datetime import datetime, timezone
    import sqlite3
    from src.intelligence_budget import FOLLOW_ON, follow_on_guard
    now = datetime(2026,1,1,12,tzinfo=timezone.utc)
    t = now.timestamp()
    db = sqlite3.connect(":memory:")
    db.executescript("""
      CREATE TABLE trial(id,end);
      CREATE TABLE follow_on(id,start,end,ceiling);
      CREATE TABLE trial_results(digest);
      CREATE TABLE calls(category,liability,started);
    """)
    db.execute("INSERT INTO trial VALUES(1,?)",(t-100,))
    db.execute("INSERT INTO follow_on VALUES(1,?,?,?)",(t-20,t+20,500))
    with pytest.raises(RuntimeError):
        follow_on_guard(db,now,100)
    db.executemany("INSERT INTO trial_results VALUES(?)",[(i,) for i in range(20)])
    follow_on_guard(db,now,500)
    with pytest.raises(RuntimeError):
        follow_on_guard(db,now,501)
    with pytest.raises(RuntimeError):
        follow_on_guard(db,now.replace(hour=13),1)
    db.executemany("INSERT INTO calls VALUES(?,?,?)",[(FOLLOW_ON,1,t)]*10)
    with pytest.raises(RuntimeError):
        follow_on_guard(db,now,1)
    db.close()
