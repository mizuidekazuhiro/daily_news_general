import pytest
from src.intelligence_watch_specifications import extract_specs


def unit(text, page=3, column=1, kind="paragraph"):
    return dict(text=text,page=page,column=column,kind=kind)


def run(*units, **kwargs):
    return extract_specs(units,company="Vendor A",site="North",other_sites=["South"],
                         competitors=["Vendor B"],products=["Industrial Press"],**kwargs)


def test_bullets_attach_only_to_heading_even_without_styling():
    rows = run(unit("2.4mtpaIndustrialPress in North"), unit("• Equipment ordered"),
               unit("• To be commisioned by Q4 FY34"),unit("• For testing by Q2 FY35"),
               unit("Hydro at South"),unit("• To be commissioned by FY44"),
               issuer="Vendor A")
    assert len(rows)==1
    r=rows[0]
    assert r["products"]==["Industrial Press"]
    assert r["capacity"]==["2.4mtpa"] and r["stage"]=="order"
    assert [s['target'] for s in r['schedule']]==['Q4 FY34','Q2 FY35']
    assert r["review"] and r["actor_basis"]=="issuer"


@pytest.mark.parametrize("page,col",[(4,1),(3,2)])
def test_columns_and_pages_never_join(page,col):
    r,=run(unit("Vendor A in North"), unit("• Equipment ordered",page,col))
    assert r["stage"]=="unknown" and not r["schedule"]


def test_different_operator_or_site():
    assert not run(unit("Vendor B North"),role="report")
    r,=run(unit("Vendor B North to 8 MTPA"),issuer="Vendor A")
    assert r["scope"]=="multiple" and not r["capacity"]
    r,=run(unit("Vendor A in North and South to 15 Mtpa"))
    assert r["scope"]=="multiple" and not r["capacity"]
    assert not run(unit("Vendor A in Northern Plain 3mtpa"))


def test_maker_and_report_are_evidence_only():
    r,=run(unit("Vendor A North has contracted RigGroup to supply one MTPA industrial press."),role="report")
    assert r["maker"]=="RigGroup" and r["capacity"]==["one MTPA"] and r["review"]
    _,r=run(unit("Vendor A North"),unit("North has a 225-t unit as part of the order."),
            role="maker",issuer="RigGroup")
    assert r["maker"]=="RigGroup" and r["witness"]==0 and r["dimensions"]==["225-t"]


@pytest.mark.parametrize("line,stage",[("Equipment ordering in progress","ordering"),
    ("Equipment not ordered","review"),("Equipment ordered, project cancelled","cancellation_review"),
    ("Civil work underway","civil"),("Equipment ordered but delayed","delay_review")])
def test_uncertain_or_later_change_is_not_a_completed_order(line,stage):
    r,=run(unit("Vendor A North"),unit("• "+line))
    assert r["stage"]==stage


def test_release_with_two_distinct_amounts():
    r,=run(unit("Vendor A in North plans to increase from 2.1"),
        unit("million tonnes per annum to 3.7 MTPA by mid 2032."))
    assert r["capacity"]==["2.1 million tonnes per annum","3.7 MTPA"]
    assert r["schedule"]==[{"unit":1,"target":"mid 2032"}]
    assert r["review"]


@pytest.mark.parametrize("statement, expected, label", [
    ("equipment ordering is in progress", "ordering", "発注手続中"),
    ("Ordering of the machinery is underway", "ordering", "発注手続中"),
    ("equipment orders will be placed next year", "plan", "発注予定"),
    ("the order is yet to be placed", "plan", "発注予定"),
    ("Orders to be placed by 2027", "plan", "発注予定"),
    ("Orders will soon be placed", "plan", "発注予定"),
    ("Orders are likely to be placed next year", "plan", "発注予定"),
    ("Orders are being placed", "ordering", "発注手続中"),
    ("Orders for electrical and mechanical equipment will be placed in June", "plan", "発注予定"),
    ("Equipment will be ordered next year", "plan", "発注予定"),
    ("orders have been placed", "order", "発注"),
    ("equipment ordering is not in progress", "review", "否定・条件要確認"),
    ("発注手続き中", "ordering", "発注手続中"),
])
def test_procurement_status_shared_by_passages_and_specs(statement, expected, label):
    from src.intelligence_watch_inquiry import stages
    text = "At North 1 MTPA industrial press project, " + statement + "."
    assert run(unit(text), issuer="Vendor A")[0]["stage"] == expected
    assert stages(text) == [label]


@pytest.mark.parametrize("line, matches", [
    ("Industrialpress in North", True),
    ("2.5mtpaIndustrial and hydraulic press at North", True),
    ("Industrial & hydraulic press", True),
    ("A nonindustrialpress at North", False),
    ("Industrial; hydraulic press", False),
    ("Industrial and hydraulic equipment. Another press", False),
    ("Industrial company at one site and hydraulic press elsewhere", False),
])
def test_bounded_product_phrase(line, matches):
    row, = run(unit(line+" at North"), issuer="Vendor A")
    assert bool(row["products"]) is matches


@pytest.mark.parametrize("text", [
    "Other 8mtpa facility North 1mtpa industrial press East 8mtpa plant",
    "North 1 MTPA industrial press West 2 MTPA production line",
    "北部 30万トン North industrial press 西部 80万トン",
])
def test_unlisted_sites_in_flattened_table_do_not_contribute_values(text):
    from src.intelligence_watch_insights import classify_evidence
    row, = run(unit(text), issuer="Vendor A")
    assert row["scope"]=="multiple" and not row["capacity"]
    plan=dict(groups=[["North"],["industrial press"]], purpose="設備投資")
    doc=dict(url="https://test.invalid/doc",weak=False,lines=[(1,text)])
    _,_,claims,ledger=classify_evidence(plan,[],[doc])
    assert not claims and ledger[0][1]=="B" and "帰属" in ledger[0][2]
