"""Presentation groups must not consume evidence or erase a new milestone."""
import pytest
from src.intelligence_watch_brief import picks
from src.intelligence_watch_events import group_reports


def row(i, title, **kw):
    data = dict(uid=str(i), title=title, key=str(i), day="2032-04-03", news=True,
                owners=["tenant"], label="当日公表", risk=False, project=True,
                topic=[], deal=True, discovery=False, action="",
                score=110-i, projects=["plant"], site="Port", equipment=["turbine"])
    data.update(kw)
    return data


def test_equivalent_units_and_nested_sources():
    a = row(0, "Port plant breaks ground on $125 million turbine", other=["b"])
    b = row(1, "タービンの建設が着工、1億2500万ドル", other=["c"], related=["d"])
    c = row(2, "Khởi công dự án tua-bin $125M")
    top, extra = picks([a, b, c])
    assert not extra and len(top) == 1
    assert top[0]["other"] == ["b", "1", "c", "2"]
    assert top[0]["related"] == ["d"]
    assert a["other"] == ["b"] and "related" not in a


@pytest.mark.parametrize("field", ["country", "site", "counterparty", "supplier", "facility_id",
                                   "capacity", "share", "phase", "period", "product", "subsidiary"])
def test_same_headline_but_changed_field(field):
    rows = [row(i, "Eagle commissions new wind turbines in portfolio", **{field: str(i)}) for i in range(2)]
    assert len(picks(rows)[0]) == 2


def test_contract_provenance_across_days():
    info = dict(contract_id="47", counterparty="North-South")
    a = row(1, "設備を発注", **info)
    b = row(2, "South wins order", owners=["supplier"], day="2032-04-05", **info)
    top, _ = picks([a, b])
    assert len(top) == 2 and top[1]["related"] == ["1"]


def test_do_not_merge_changes_or_different_places():
    lead = "a long common introduction for any similar article on the same corporate site on this day"
    rows = [row(i, f"Plant starts $100M turbine works {s}", event_lead=lead)
            for i, s in enumerate(("in Cairo", "in Lima", "delayed", "revised", "postponed until 2033"))]
    assert group_reports(rows) == rows


def test_different_project_and_missing_data():
    a = row(0, "Factory breaks ground on $200 million turbine")
    b = row(1, "工場着工に2億ドル", projects=["second"])
    c = row(2, "同日着工、2億ドル", site=None)
    assert len(picks([a, b, c])[0]) == 3


def test_price_revision_and_equipment_investment():
    a = row(0, "新工場に10億円投資")
    b = row(1, "価格改定で10億円増収")
    assert len(picks([a, b])[0]) == 2


def test_first_output_without_amount_or_project():
    a = row(0, "Orion produces first blocks at site", score=70, project=False, projects=[])
    b = row(1, "Orion社が材料の初回生産を発表", score=66, project=False, projects=[])
    assert len(picks([a, b])[0]) == 2


def test_shared_solicitation_is_not_a_secondary_signal():
    lead = "Visit our marketplace and view all the upcoming events for industrial sites and press releases."
    a = row(0, "Orion plans $120M wind project at coast", event_lead=lead)
    b = row(1, "Orion plans $120M wind project inland", event_lead=lead)
    assert group_reports([a, b]) == [a, b]
