import json
import smtplib
from email import message_from_string
from email.policy import default

import pytest

from src.nikkei_analysis import figures, supported
from src.nikkei_briefing import compose
from src.nikkei_editor import Editor, config
from src.nikkei_history import library, notion_request
from src.nikkei_local_business import Business
from src.nikkei_local_state import DeliveryUnknown, IssueStore
from src.nikkei_mail import message, validate
from src.nikkei_ranking import History, check, ident, rank


def row(
    i=1,
    title="製鉄所の電炉新設を発表",
    body="大手製鉄会社が発表した計画では来年度に設備を更新する。",
):
    return {
        "title": title,
        "body": body,
        "page_id": f"{i:032x}",
        "notion_url": f"https://www.notion.so/{i:032x}",
        "url": f"https://www.nikkei.com/article/ABC{i:08d}/",
        "date": "2026-11-20",
        "edition": "evening",
    }


def test_global_event_and_investment_cluster():
    rows = [
        row(1, "設備ストックの現状"),
        row(2, "機械受注の見通し"),
        row(3, "災害の被害拡大"),
    ]
    rows[2]["evaluation"] = {
        "category": 9,
        "stage": "速報",
        "points": [25, 15, 0, 10, 7, 4],
    }
    top, _other = rank(rows, History([]), "evening")
    assert rows[2] in top
    assert all(a["score"] is None for a in rows[:2])
    assert all(r["category"] == "経済・金融・市況" for r in rows[:2])


def test_duplicate_and_real_update():
    old = dict(row(), edition="morning")
    repeat = dict(row(), url=row()["url"] + "?ref=x")
    rank([repeat], History([old]), "evening")
    assert repeat["status"] == "DUPLICATE" and repeat["decision"] == "索引"
    new = dict(row(), body=old["body"] + "投資額を400億円に変更し正式決定した。")
    rank([new], History([old]), "evening")
    assert new["status"] == "UPDATE"
    assert ident(new["url"]) == ident(repeat["url"])
    rank([new], History([dict(old, date="2026-11-21")]), "evening")
    assert new["status"] == "NEW"


def test_bad_number_unit_or_markup():
    assert not supported("110億円で取得", "10億円で取得")
    assert not supported("5%増", "5億円の増加")
    assert not supported("**説明**", "説明")
    assert not figures(
        [{"name": "価格", "value": "4円", "compare": "", "note": "実績"}], "4ドル"
    )
    assert not supported("ABC商事が発表", "DEF商事が発表")


def test_link_integrity_and_long_index(tmp_path):
    items = [row(i + 1, f"経済動向 第{i}回", body="") for i in range(180)]
    editor = Editor(tmp_path, config(), offline=True)
    html, _, m = compose(items, [], editor)
    assert m["indexed"] == 180 and m["body_failed"] == 180
    msg = message(html, 12000)
    assert "添付" in msg.get_body(("html",)).get_content()
    attachment = next(msg.iter_attachments()).get_payload(decode=True).decode()
    assert all(a["url"] in attachment and a["notion_url"] in attachment for a in items)
    with pytest.raises(ValueError):
        validate(html.replace(items[0]["notion_url"], items[1]["notion_url"]), items)
    for change in [
        {"url": "https://www.nikkei.com.fake/article/ABC123456"},
        {"notion_url": ""},
        {"page_id": "a" * 32},
    ]:
        with pytest.raises(ValueError):
            check([dict(row(), **change)])


def test_notion_timeout_and_missing(monkeypatch):
    import requests

    monkeypatch.setenv("NOTION_TOKEN", "fixture")
    monkeypatch.setenv("NOTION_ARTICLE_DB_ID", "fixture")
    monkeypatch.setattr("src.nikkei_history.time.sleep", lambda _: None)

    def timeout(*args, **kw):
        raise requests.Timeout()

    monkeypatch.setattr(requests, "request", timeout)
    with pytest.raises(RuntimeError, match="unavailable"):
        notion_request("fake")
    monkeypatch.setattr(
        "src.nikkei_history.notion_request",
        lambda *args: {"results": [], "has_more": False},
    )
    with pytest.raises(ValueError, match="missing"):
        library("2026-11-20", "evening", 7, [row()])


def test_v2_stage_and_smtp_boundary(tmp_path, monkeypatch):
    from scripts import run_nikkei_final_report
    from src import nikkei_briefing as v2
    from src import nikkei_editor

    monkeypatch.chdir(tmp_path)
    logs = tmp_path / "logs"
    state = tmp_path / "state"
    logs.mkdir()
    (tmp_path / ".migration-private").touch()
    cfg = dict(config(), enabled=True)
    monkeypatch.setattr(nikkei_editor, "config", lambda: cfg)
    monkeypatch.setattr(v2, "config", lambda: cfg)
    for k, v in {
        "NIKKEI_EDITION": "evening",
        "NIKKEI_TARGET_DATE": "20261120",
        "NIKKEI_LOCAL_STATE": str(state),
        "NIKKEI_SEND_FINAL_REPORT_MAIL": "false",
        "NIKKEI_BRIEFING_STAGE": "v2",
        "MAIL_TO": "b@example.invalid",
        "MAIL_FROM": "a@example.invalid",
        "MAIL_PASSWORD": "test-password",
    }.items():
        monkeypatch.setenv(k, v)
    a = row()
    for name, val in {
        "articles_scored": [dict(a, issue_date="20261120")],
        "fetch_summary": {"fetch_failed_count": 1},
        "issue_run_inventory": [dict(a, status="fetched_new")],
    }.items():
        (logs / f"nikkei_{name}.json").write_text(json.dumps(val))
    monkeypatch.setattr(v2, "library", lambda *args: ([a], []))

    def no_budget(self, items):
        self.mode, self.reason = "index", "issue_budget"

    monkeypatch.setattr(Editor, "screen", no_budget)
    assert run_nikkei_final_report.main() == 0
    html = (logs / "nikkei_final_report.html").read_text(encoding="utf8")
    assert "本文取得に失敗した1件" in html
    store = IssueStore(state)
    store.claim("evening", "20261120", "job")
    store.checkpoint("evening", "20261120", "job", html, {"fallback_used": True})
    saved, _ = store.load_checkpoint("evening", "20261120")
    monkeypatch.setenv("NIKKEI_SEND_FINAL_REPORT_MAIL", "true")
    seen = []

    class SMTP:
        def __init__(self, *args, **kw):
            pass

        def starttls(self, **kw):
            pass

        def login(self, *args):
            pass

        def sendmail(self, sender, to, msg):
            seen.append(message_from_string(msg, policy=default))
            raise TimeoutError()

        def quit(self):
            pass

    monkeypatch.setattr(smtplib, "SMTP", SMTP)
    with pytest.raises(DeliveryUnknown):
        Business(tmp_path).deliver(
            saved,
            lambda: store.update("evening", "20261120", "job", delivery="sending"),
            lambda: pytest.fail("unknown"),
        )
    store.release("evening", "20261120", "job")
    assert store.claim("evening", "20261120", "second")["status"] == "held"
    assert store.claim("morning", "20261120", "other")["status"] == "acquired"
    assert (
        len(seen) == 1 and seen[0].get_body(("plain",)) and seen[0].get_body(("html",))
    )
    assert str(seen[0]["Subject"]).startswith("日経新聞夕刊要約｜")


def test_forecast_note_does_not_override_reported_change():
    source = "前年同月比3.7%上昇で市場予想通り"
    figure = {
        "name": "物価指数",
        "value": "3.7%上昇",
        "compare": "市場予想通り",
        "note": "前年比・横ばい",
    }
    assert figures([figure], source)[0]["note"] == "予想と一致"


@pytest.mark.parametrize("status", ["rejected_navigation_text", "failed", "unknown"])
def test_notion_rejected_body_is_never_resurrected(monkeypatch, status):
    from src import nikkei_history

    a = dict(row(), text="navigation", importance_score=-2)
    props = {
        "Title": {"title": [{"plain_text": a["title"]}]},
        "Source": {"select": {"name": "Nikkei"}},
        "Edition": {"select": {"name": a["edition"]}},
        "Issue Date": {"date": {"start": a["date"]}},
        "URL": {"url": a["url"]},
        "Full Text Status": {"select": {"name": status}},
        "Importance Score": {"number": -2},
    }
    page = {"id": a["page_id"], "url": a["notion_url"], "properties": props}
    monkeypatch.setenv("NIKKEI_ARTICLES_DB_ID", "fixture")
    monkeypatch.setattr(
        nikkei_history,
        "notion_request",
        lambda *args: {"results": [page], "has_more": False},
    )
    monkeypatch.setattr(
        nikkei_history, "get_body", lambda *_: pytest.fail("unsafe body")
    )
    if status == "rejected_navigation_text":
        current, _ = library(a["date"], a["edition"], 9, [a])
        assert len(current) == 1 and current[0]["body"] == ""
        assert current[0]["legacy"] == -2
    else:
        with pytest.raises(ValueError, match="notion_body_status"):
            library(a["date"], a["edition"], 9, [a])
