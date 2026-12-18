from src.intelligence_watch_inquiry import matcher, norm, interpret
from src.intelligence_watch_insights import revisions


def test_two_preliminaries_keep_both_periods():
    s = ("preliminary January imports (0.55 million metric tons) compared with "
         "preliminary December imports (1.324 million metric tons)")
    assert revisions(s, 2025) == {
        "2025-01": ("preliminary", 550000), "2024-12": ("preliminary", 1324000)
    }
    assert revisions(s.replace("December imports", "December 2023 imports"), 2025)["2023-12"][1] == 1324000


def test_same_month_ambiguous_kept_in_review_and_malformed_not_swallowed():
    s = ("preliminary June not provided, preliminary March output (1.2 million metric tons) "
         "preliminary March output (1.3 million metric tons) "
         "final October data (1..2 million metric tons) "
         "final February data (0 million metric tons)")
    review = {}
    assert revisions(s, 2026, conflicts=review) == {"2026-02": ("final", 0)}
    assert review == {"2026-03": [("preliminary", 1200000), ("preliminary", 1300000)]}


def test_single_mention_and_reprints_are_not_competing_revisions():
    s = "preliminary January total (1 million metric tons)"
    assert revisions(s+"\n"+s, 2026) == {"2026-01": ("preliminary", 1000000)}
    assert not revisions(s.replace("preliminary", "final"), 2026)


def test_trade_name_and_generic_non_steel_negative():
    plan = interpret(["大型形鋼の輸入", "", "", "", ""], {})
    assert "sections" in plan["concepts"]
    find = matcher(next(terms for terms in plan["groups"] if "形鋼" in terms))
    assert find.search(norm("Heavy structural\nshapes"))
    assert not find.search(norm("Heavy machinery and structural plastics"))
