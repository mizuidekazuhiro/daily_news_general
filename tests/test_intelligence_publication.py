import json
from datetime import date
from types import SimpleNamespace
import pytest
from scripts.period_report import build
from src import intelligence_pipeline as p
from test_intelligence_contract import article, create


@pytest.mark.parametrize("missing", ["Insight Key","General Sources","Nikkei Sources","Source Count",
    "Latest Event Type","Latest Fact Level","Key Facts","What Changed","Business Implication",
    "Watch Items","Last Updated","Last Processed"])
def test_partial_mutation_cannot_be_acknowledged(missing):
    op=create(article())
    props=p._properties_for_operation(op,"mock")
    def remote(exclude):
        actual={}
        for name, prop in props.items():
            if name==exclude:
                continue
            kind,value=next(iter(prop.items()))
            if kind in ("rich_text","title"):
                value=[{"plain_text":x["text"]["content"]} for x in value]
            actual[name]={"type":kind,kind:value}
        return SimpleNamespace(query_database=lambda *a,**kw:[{"properties":actual}],
            source_ids=lambda r,k:[v["id"] for v in r["properties"][k]["relation"]])
    assert p.confirmed(remote(None),"db",op["insight_key"],props)
    assert not p.confirmed(remote(missing),"db",op["insight_key"],props)


def test_period_requires_healthy_delivery_and_valid_net(tmp_path):
    f=tmp_path/"approved.json"
    today=date(2026,12,3)
    doc=dict(as_of_jst=str(today),from_jst="2026-11-01",complete=False,version="test",events=[])
    f.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        build(tmp_path,"daily",today)
    doc["complete"]=True
    f.write_text(json.dumps(doc))
    assert "確定変化はありません" in build(tmp_path,"daily",today).read_text("utf8")
    cap=dict(verified=True,stage="計画",before=2000,after=3000,net=3000,product="flat",furnace="EAF",startup="unknown")
    evt=dict(project="p",status="Committed",changed="2026-11-09",fact_key="f",company="c",
             country="A",name="p",stage="plan",delta="d",hypothesis="h",capacity=cap,next="n")
    doc["events"]=[dict(evt,sources=["a"]),dict(evt,sources=["b"])]
    f.write_text(json.dumps(doc))
    with pytest.raises(ValueError):
        build(tmp_path,"monthly",today)
    cap["net"]=1000
    f.write_text(json.dumps(doc))
    report=build(tmp_path,"monthly",today).read_text("utf8")
    assert report.count("+1,000")==1 and "出典 2件" in report
