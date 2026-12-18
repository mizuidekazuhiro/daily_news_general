import sys
from types import SimpleNamespace

import pytest

from src.intelligence_watch_document import extract


def html(body):
    return extract(('<meta charset="UTF-8">'+body).encode(), "text/html", "https://example.test/")


def test_cards_outside_post_and_related_tail():
    d = html("""<meta property="article:published_time" content="2025-03-18T10:11:12Z">
      <nav>Other business</nav><article><a>Wrong company</a></article>
      <section class="widget-news-post-content"><h2>Project</h2>
      <p>Maker supplies a mill.</p><div class="related-posts"><p>Wrong company.</p></div>
      <table><tr><th>year</th><th>orders</th></tr><tr><td>2026</td><td>150</td></tr></table>
      <figcaption>Note 1: new orders only.</figcaption>
      <h3>Related news</h3><p>Wrong company again.</p></section>""")
    assert d["published"] == "2025-03-18"
    assert d["tables"] == 1
    assert d["held"] and "Wrong" not in str(d["units"])
    row, = [u for u in d["units"] if "150" in u["text"]]
    assert row["headers"] == ["year", "orders"]
    assert row["section"] == "Project"
    assert any(x["kind"]=="figcaption" for x in d["units"])


def test_multi_article_list_is_not_evidence():
    d = html("<main><article><p>X place.</p></article><article><p>Y project.</p></article></main>")
    assert d["quality"] == "HEADLINE_ONLY"
    assert not d["units"]


def test_unicode_and_subheading():
    d = html("<article><h1>計画</h1><h2>年度別</h2><p>販売は月50万トンに増加した。</p></article>")
    assert d["units"][-1]["section"] == "計画 / 年度別"
    assert d["units"][-1]["text"].endswith("増加した。")


@pytest.mark.parametrize("body, quality", [(b"", "UNAVAILABLE"),(b"not PDF", "FAILED")])
def test_empty_and_wrong_media(body,quality):
    assert extract(body, "application/pdf", "")["quality"] == quality


def test_subscription_and_hidden_body():
    assert html('<article><p class="paywall">Subscribe</p></article>')["quality"] == "PAYWALL"
    assert "hidden data" not in str(html('<main><div hidden>hidden data</div><p>Published.</p></main>'))


def test_bad_page_keeps_later_data(monkeypatch):
    class Pdf:
        metadata = {"CreationDate": "D:20250101"}
        doc = SimpleNamespace(is_extractable=True)
        pages = [SimpleNamespace(close=lambda: None,images=[]) for _ in range(13)]

        def __enter__(self):
            return self

        def __exit__(self,*args):
            pass

    def page(p,n):
        if n==2:
            raise ValueError("untrusted message")
        if n==3:
            return [],0
        return [{"page":n,"text":"Item "+str(n)}],0

    monkeypatch.setitem(sys.modules,"pdfplumber",SimpleNamespace(open=lambda _:Pdf()))
    monkeypatch.setitem(sys.modules,"pdfminer.pdfdocument",SimpleNamespace(PDFPasswordIncorrect=PermissionError))
    monkeypatch.setattr("src.intelligence_watch_document._page", page)
    d = extract(b"%PDF-1.7", "application/pdf", "")
    assert d["processed"] == 12 and d["pages"] == 13
    assert d["failed"] == [{"page":2,"reason":"ValueError"}]
    assert d["published"] == "" and d["ocr"] == [3]
    assert d["units"][-1]["page"] == 13
    assert d["quality"] == "PARTIAL_TEXT"


def test_inline_content_survives_next_to_another_paragraph():
    d = html("<main>One <b>press</b> installed.<p>Old facts.</p>Two lines added.</main>")
    assert [u["text"] for u in d["units"]] == [
        "One press installed.", "Old facts.", "Two lines added."
    ]


def test_paywall_wording_and_card_lists():
    assert html("<p>Sign in to continue</p>")["quality"] == "PAYWALL"
    d = html("<article><div class='entry-content'><p>First.</p></div></article>"
             "<article><div class='entry-content'><p>Second.</p></div></article>")
    assert not d["units"]


def test_two_columns_keep_their_own_numbers(monkeypatch):
    from src.intelligence_watch_document import _page

    def lines(page):
        for y, data in [(20, ("Northern", "Southern")), (33, ("40 units", "16 units"))]:
            for x, label in zip((30, 340), data):
                yield [{"x0":x,"top":y,"x1":x+80,"bottom":y+10,"fontname":"Regular"}], label

    monkeypatch.setattr("src.intelligence_watch_document._lines", lines)
    units, _ = _page(SimpleNamespace(width=620,find_tables=lambda:[]),12)
    assert [(u["column"],u["text"]) for u in units] == [(1,"Northern 40 units"),(2,"Southern 16 units")]
    assert all(u["page"]==12 for u in units)
