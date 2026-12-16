from src.classifiers.saved_article_classification import (
    NOTION_FIELDS,
    classification_properties,
    classify_article,
)


def test_indonesia_and_an_indian_comparison_do_not_share_a_country():
    result = classify_article(
        "インドネシアで新工場",
        "インドネシアで工場を建設する。比較対象としてインドにも言及した。",
    )
    assert result.geography == "Indonesia"
    assert result.topics == ("設備投資・増産",)


def test_steel_investment_has_two_retrievable_topics():
    result = classify_article("インドで電炉を建設 低炭素投資")
    assert result.geography == "India"
    assert set(result.topics) == {"設備投資・増産", "脱炭素"}


def test_multilateral_article_can_deliberately_leave_geography_blank():
    result = classify_article("米中、貿易委員会でオンライン初会合", "中国と米国が関税を議論した。")
    assert result.geography is None
    assert result.topics == ("政策・通商",)


def test_notion_patch_requires_all_fields_and_protects_a_body_classification():
    schema = {name: {"type": kind} for name, kind in NOTION_FIELDS.items()}
    result = classify_article("インドに新工場", "インドで新工場の建設が始まる。").as_record()
    patch = classification_properties(result, schema)
    assert patch["Article Geography"] == {"select": {"name": "India"}}
    assert patch["Classification Version"] == {"number": 1}
    assert classification_properties(result, schema, patch) == {}
    assert classification_properties({**result, "version": 0}, schema) == {}
    assert classification_properties(result, {**schema, "Topics": {"type": "select"}}) == {}
    title_only = classify_article("工場に関する発表").as_record()
    assert classification_properties(title_only, schema, patch) == {}


def test_title_only_when_scraper_returned_a_security_interstitial():
    result = classify_article(
        "China's Hot-Rolled Coil Export Price Falls",
        "This website is using a security service to protect itself from online attacks.",
    )
    assert result.geography == "China"
    assert result.topics == ("需要・市況",)
    assert not result.has_body


def test_us_pronoun_does_not_supply_a_country():
    result = classify_article("Come see us at the new plant", "The updated facility is open.")
    assert result.geography is None


def test_american_domestic_production_does_not_supply_japan():
    result = classify_article("鋼材 米国内で原料を調達", "米国内の製鉄所で生産した。")
    assert result.geography == "United States"
