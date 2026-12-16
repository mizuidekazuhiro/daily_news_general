from direct_site_updates import extract_candidates_from_list_page, normalize_site_row


def test_empty_thumbnail_does_not_consume_headline():
    cfg = normalize_site_row({"SiteName": "archive", "Enabled": True,
                              "ListPageUrls": "https://example.org/news"})
    url = "/news-t20260911150723.html"
    html = f'<a href="{url}"><span></span></a>' + 2 * f'<h2><a href="{url}">工事完了</a></h2>'
    rows = extract_candidates_from_list_page(html, "https://example.org/news", cfg)
    assert [(row["title"], row["date_text"]) for row in rows] == [("工事完了", "2026-09-11")]
