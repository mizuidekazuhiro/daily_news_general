import json
import sqlite3

import pytest

from src.intelligence_watch_body import (
    document, initialize, quality, refresh_boundaries, search, store,
)
from src.intelligence_watch_bounds import partition


@pytest.mark.parametrize("n",[1,2,3,4,6,9,15])
@pytest.mark.parametrize("footer",["","\n© 2031 Other Media","\nContact us: https://example.org"])
def test_unlabelled_cards(n,footer):
    prose = "The operator started the new mill.\nThe investment was $400 million."
    text = prose+"".join(f"\nUnrelated company {i} places a new order" for i in range(n))+footer
    kind,clean = quality(text,{})
    assert "Unrelated" not in clean and prose in clean
    assert kind!="FULL_TEXT_VERIFIED"


@pytest.mark.parametrize("label",["関連記事","Related articles","Tin liên quan","相关新闻","You may also like"])
def test_explicit_label(label):
    text = f"New equipment was ordered.\n{label}\nOther factory opens.\nAnother supplier invests"
    assert quality(text,{})[1]=="New equipment was ordered."


def test_body_resumes_and_tables_survive():
    text = ("新工場を建設する。\nあわせて読みたい\n別の企業が物流施設を建設\n"
            "設備\t能力\n粗鋼\t450万トン\n圧延\t200万トン\n※1　既設能力は別掲\n"
            "発注先はＡ社。契約額は50億円。\n稼働予定：2029年\n"
            "・工場 A の設備を更新\n・工場 B の設備を増設\n・工場 C の設備を停止")
    clean = quality(text,{})[1]
    assert clean.splitlines()==text.splitlines()[:1]+text.splitlines()[3:]


def test_fragment_links_and_raw():
    def p(*parts):
        return dict(type="paragraph",paragraph=dict(rich_text=[
            dict(plain_text=t,href="https://invalid.test" if link else None) for t,link in parts]))
    links = []
    rows = [p(("The supplier ",False),("A",True),(" will install a new furnace.",False)),
            p(("B opened another plant.",True)),p(("Annual output is estimated at 600 kt.",False))]
    raw, partial = document(rows,"general",links)
    assert not partial and "B opened" in raw and links==[1]
    clean = quality(raw,{},held=partition(raw,links))[1]
    assert "B opened" not in clean and "supplier A" in clean and "600 kt" in clean


def test_body_missing_with_only_headlines_and_footer():
    raw=("Independent reporting for industry.\n10:30 written by Author\n"
         "AB announces a new plant\nSupplier Corp. Holdings starts a new venture\n"
         "Association: Production increases sharply in the region\nContact us")
    assert quality(raw,{})==("BOILERPLATE","")


def test_financial_and_capacity_schedule():
    text="The project was approved.\nLine A 430 ktpa\nLine B 100 ktpa\n投資額 50億円\n稼働予定：2028年"
    assert quality(text,{})[1]==text


def test_learns_across_distinct_headlines_without_deleting_repeated_facts():
    db=sqlite3.connect(":memory:")
    initialize(db)
    db.execute("CREATE TABLE archive(uid TEXT,doc TEXT,plain TEXT,dirty INTEGER)")
    for n in range(4):
        a=dict(id=str(n),title=str(n),edited="x")
        db.execute("INSERT INTO archive VALUES(?,?,'',0)",(str(n),json.dumps(a)))
        raw="Unrelated promotion text\nThe facility has a capacity of 900 kt.\nProduction has started."
        store(db,a,raw,dict(host="other" if n==0 else "example"))
    assert refresh_boundaries(db)==2
    assert search(db,"promotion")==["0"]
    assert len(search(db,"900 kt"))==4
    assert refresh_boundaries(db)==0
    assert db.execute("SELECT count(*) FROM body_store WHERE raw LIKE '%promotion%'").fetchone()[0]==4
