from contextlib import closing
import sqlite3
import pytest
from src import intelligence_watch_comparison as trial


def test_allowance_does_not_displace_prior_trials():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("create table calls(category,status,reserved,liability,usage,started)")
        rows=[("phase6-test","ok",40000000,37286250,"{}",0),
              ("previous","ok",1600000000,1553721000,"{}",0)]
        db.executemany("insert into calls values(?,?,?,?,?,?)", rows)
        trial.check_reservation(db,trial.OPEN,24000000)
        for when in [trial.OPEN-trial.timedelta(seconds=1),trial.END]:
            with pytest.raises(RuntimeError):
                trial.check_reservation(db,when,100)
        db.execute("insert into calls values('other','ok',2400000000,2400000000,'{}',0)")
        with pytest.raises(RuntimeError):
            trial.check_reservation(db,trial.OPEN,50000000)
        db.execute("insert into calls values(?, 'reserved',10,10,null,?)",
                   (trial.CATEGORY,trial.OPEN.timestamp()))
        with pytest.raises(RuntimeError):
            trial.check_reservation(db,trial.OPEN,1)
        db.execute("update calls set status='ok',usage='{}',reserved=150000000,liability=150000000 where category=?",(trial.CATEGORY,))
        db.execute("delete from calls where category='other'")
        with pytest.raises(RuntimeError):
            trial.check_reservation(db,trial.OPEN,1)


def test_local_only_by_default_and_earlier_requires_its_own_rights():
    item=dict(text="Announcement",source="sample",coverage="PARTIAL_TEXT",id="mock")
    p=dict(public=True,external=True,local=True,screened=True,no_personal=True,terms_checked=True,
           source="sample",approved_hash=trial.DIGEST(item["text"]),rights_url="https://example.org")
    trial.check(item,p)
    for k in ("public","external","local","screened","no_personal","terms_checked"):
        with pytest.raises(PermissionError):
            trial.check(item,dict(p,**{k:False}))
    for text in ("Changed","Private key","機密"):
        with pytest.raises(PermissionError):
            trial.check(dict(item,text=text), dict(p,approved_hash=trial.DIGEST(text)) if text!="Changed" else p)
    with pytest.raises(PermissionError):
        trial.compare(item,{p["approved_hash"]:p},earlier=dict(item,text="other"),execute=True)
    with pytest.raises(PermissionError):
        trial.compare(item,{p["approved_hash"]:p})


def test_literal_match_and_numeric_basis(monkeypatch):
    text="Preliminary April 1.2 million metric tons, final March 1.3 million metric tons."
    assert [(r["basis"],r["period"]) for r in trial.local(text)]==[("Preliminary","April"),("final","March")]
    item=dict(text=text,source="sample",coverage="PARTIAL_TEXT",id="mock")
    p=dict(public=True,external=True,local=True,screened=True,no_personal=True,terms_checked=True,
           source="sample",approved_hash=trial.DIGEST(text),rights_url="https://example.org")
    monkeypatch.setattr(trial,"OPEN",trial.datetime.now(trial.JST)-trial.timedelta(minutes=5))
    monkeypatch.setattr(trial,"END",trial.datetime.now(trial.JST)+trial.timedelta(minutes=5))
    monkeypatch.setenv("OPENAI_API_KEY","synthetic")
    for k in ("CI","GITHUB_ACTIONS"):
        monkeypatch.delenv(k,raising=False)
    def mock(*args,**kwargs):
        assert "private question" not in args[1]
        return dict(evidence=[dict(field="quantity",literal=v,quote=text,period="April",origin="current")
                              for v in ["1.2","8.9"]],**{k:"UNKNOWN" for k in trial.OTHER})
    monkeypatch.setattr(trial,"call",mock)
    r=trial.compare(item,{p["approved_hash"]:p},execute=True,question_version="private question")
    assert r["warnings"]==["unverified"] and not r["full"] and not r["official"]
    assert len(r['fields']['quantity'])==1 and r['fields']['plant']=="UNKNOWN"
    def uncertain_period(*args,**kwargs):
        data=mock(*args,**kwargs)
        data["evidence"]= [dict(data["evidence"][0],period="April 2040")]
        return data
    monkeypatch.setattr(trial,"call",uncertain_period)
    r=trial.compare(item,{p["approved_hash"]:p},execute=True,question_version="private question")
    assert r["warnings"]==["period"] and r["fields"]["quantity"][0]["period"]=="UNKNOWN"
