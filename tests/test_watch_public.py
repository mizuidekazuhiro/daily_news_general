import json
import sqlite3
import time
from datetime import date
import pytest
from src import intelligence_watch_public as research
from src.intelligence_watch_discovery import Fetcher, clean, listing, permitted
from src.intelligence_watch_bulletin import public_summary
from src.intelligence_watch_inquiry import compile_query

host="publisher.example.org"
url="https://"+host+"/news/"
policy=dict(id="issuer",entry=[url],hours=24,document="/news/doc",allow={host:["/news/.*"]})


def test_public_standby_counts_against_task_budget(monkeypatch):
    monkeypatch.setattr(time,"time",lambda:2000.)
    monkeypatch.setattr(time,"monotonic",lambda:100.)
    assert research.deadlines(2000)==(750.,1000.)
    assert research.deadlines(2000-632)==(173.,368.)
    assert research.deadlines(2000-900)[0]<100


def test_public_local_exhaustion_preserves_queue(monkeypatch):
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    research.install(db)
    uid=research.enqueue(db,policy,url+"doc","section",time.time())
    row=db.execute("SELECT * FROM source WHERE id=?",(uid,)).fetchone()
    monkeypatch.setattr(Fetcher,"get",lambda *x:pytest.fail("unexpected network"))
    for f in [research.TimedFetcher(0,time.monotonic()+60),research.TimedFetcher(2,0)]:
        assert research.receive(db,f,row,policy)=="DEFERRED"
        assert dict(row)==dict(db.execute("SELECT * FROM source WHERE id=?",(uid,)).fetchone())
    assert db.execute("SELECT count(*) FROM visit WHERE status='DEFERRED' AND attempt=0").fetchone()[0]==2


def test_public_unpublished_cycle_must_not_suppress_recovery(tmp_path):
    research.checkpoint(tmp_path,1,"collecting")
    assert json.loads((tmp_path/"progress.json").read_text())["phase"]=="collecting"
    (tmp_path/"status.json").write_text('{"result":{"start":1}}')
    assert not research.published(tmp_path,1)
    (tmp_path/"research.html").write_text("ready")
    assert research.published(tmp_path,1)
    assert not research.published(tmp_path,2)


def test_public_analysis_checkpoint_resumes():
    db=sqlite3.connect(":memory:")
    research.install(db)
    uid=research.enqueue(db,policy,url+"doc","section",time.time())
    research.preserve(db,uid,1,"foo",dict(units=[dict(text="a",page=1)]))
    cfg=[{},{}]
    with pytest.raises(research.Deferred,match="analysis_pending"):
        research.evaluate(db,cfg,0)
    assert db.execute("select count(*) from answer").fetchone()[0]==0
    research.evaluate(db,cfg)
    research.evaluate(db,cfg)
    assert db.execute("select count(*) from answer").fetchone()[0]==1


@pytest.mark.parametrize("bad",["http://other.org","https://name@publisher.example.org/news/",
    url+"%2e%2e/secret",url+"?api_key=SECRET",url+"%5ctest","https://example.com:3000/"])
def test_origin(bad):
    with pytest.raises(ValueError):
        clean(bad)


def test_link_inventory():
    html='<a href="/news/doc#1">News</a><a href="/news/doc#2">updated</a><a href="?page=2">next</a><a href="https://elsewhere.example.org">IR</a>'
    rows=listing(html.encode(),url)
    assert len(rows)==3 and rows[url+"?page=2"]=="index"
    assert not permitted(policy,"https://elsewhere.example.org/")
    assert list(listing(b"<rss><channel><item><link>/news/item</link></item></channel></rss>",url))==[url+"item"]
    assert list(listing(b"<urlset><url><loc>/news/d.pdf</loc></url></urlset>",url))==[url+"d.pdf"]
    with pytest.raises(ValueError):
        listing(b"<!DOCTYPE rss><rss/>",url)


def test_redirects_and_robots(monkeypatch):
    fake=Fetcher(5)
    def get(x,*_):
        if x.endswith("robots.txt"):
            return 200,{},b"User-agent: *\nDisallow: /news/private"
        assert x==url
        return 302,{"Location":"https://elsewhere.example.org/news/"},b""
    monkeypatch.setattr(fake,"get",get)
    with pytest.raises(PermissionError,match="robots"):
        fake.fetch(policy,url+"private",{})
    with pytest.raises(PermissionError,match="redirect"):
        fake.fetch(policy,url,{})


def test_revision():
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    research.install(db)
    uid=research.enqueue(db,policy,url+"doc","section",time.time())
    class Fake:
        calls=0
        body="plant order placed"
        status=200
        def fetch(self,p,u,h):
            self.calls+=1
            if self.calls>1:
                assert h["If-None-Match"]=="abc"
            return self.status,{"ETag":"abc"},("<article><p>"+self.body+"</p></article>").encode(),u
    f=Fake()
    def run():
        return research.receive(db,f,db.execute("select * from source where id=?",(uid,)).fetchone(),policy)
    assert run()=="NEW"
    assert run()=="SAME_BYTES"
    f.status=304
    assert run()=="NOT_MODIFIED"
    f.status=200
    f.body="plant order cancelled"
    assert run()=="CHANGED"
    f.status=429
    assert run()=="http_429"
    assert db.execute("select count(*) from version").fetchone()[0]==2
    assert db.execute("select count(*) from fulltext where fulltext match 'cancelled'").fetchone()[0]==1
    assert db.execute("select count(*) from visit").fetchone()[0]==5
    assert db.execute("select state from source").fetchone()[0]=="TEMPORARILY_UNAVAILABLE"


def test_no_cross_column_or_page():
    q=compile_query(dict(groups=[["foundry"],["east"]],weak=[[],[]]))
    parts=[dict(text="Foundry",page=1,column=1),dict(text="East contracted",page=1,column=2),
           dict(text="East",page=2,column=1)]
    assert not research.classify(parts,{"a":q})
    parts[1]["column"]=1
    assert research.classify(parts,{"a":q})[0]["method"]=="adjacent"


def test_typed_summary(tmp_path):
    assert public_summary(tmp_path,date.today())==""
    folder=tmp_path/"public"
    folder.mkdir()
    (folder/"status.json").write_text(json.dumps(dict(summary=dict(start=time.time(),documents="untrusted"))))
    assert "untrusted" not in public_summary(tmp_path,date.today())
    assert "確認" in public_summary(tmp_path,date.today())

