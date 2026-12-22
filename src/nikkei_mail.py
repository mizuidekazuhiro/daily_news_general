"""One self-contained checkpoint. Rebuild the same MIME parts on resume."""

import unicodedata
from datetime import date
from email.message import EmailMessage
from html import escape

from bs4 import BeautifulSoup

from src.nikkei_editor import CATEGORIES
from src.nikkei_ranking import check

MARKER = "<!--nikkei-v2-->"
CUT = "<!--article-index-->"
TAIL = "<!--end-index-->"
TEXT = "font-size:16px;line-height:1.78;margin:0 0 10px"
SMALL = "color:#555555;font-size:13px;line-height:1.7"
RULE = "border-top:1px solid #ddd"
SERIF = "Georgia,'Yu Mincho','Hiragino Mincho ProN',serif"
CELL = "vertical-align:top;padding:8px 3px;text-align:left;" + RULE
TABLE = '<table width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;table-layout:fixed;width:100%">'
STYLE = """<style>
a{color:inherit}td,th,p,h1,h2,h3,div{overflow-wrap:anywhere;word-break:break-word}body{margin:0}
@media(max-width:500px){.pad{padding:14px!important}h2{font-size:24px!important}.fig{font-size:13px!important}}
@media(prefers-color-scheme:dark){body,.page,.page *{background-color:#141414!important;color:#eee!important;border-color:#666!important}}
</style>"""


def clean(s):
    return unicodedata.normalize("NFKC", s).strip()


def link(url, label):
    return f'<a href="{escape(url, quote=True)}" style="color:#333;text-decoration:underline">{escape(label)}</a>'


def refs(a):
    return link(a["url"], "日経原文") + "　" + link(a["notion_url"], "Notion")


def section(n, name):
    return f'<h2 style="font:normal 26px/1.3 {SERIF};border-top:2px solid #111;padding-top:10px;margin:32px 0 16px">{n:02}　{name}</h2>'


def subject(top, day, ed):
    picks = []
    for a in top:
        s = a["detail"]["short"]
        if s and len(s) <= 20 and s not in picks and len("・".join(picks + [s])) <= 38:
            picks.append(s)
        if len(picks) == 3:
            break
    return f"日経新聞{ed}要約｜{day:%Y/%m/%d}" + (
        "｜" + "・".join(picks) if picks else ""
    )


def index(items):
    parts = [section(5, "All Articles")]
    for name in CATEGORIES:
        rows = [a for a in items if a["category"] == name]
        if not rows:
            continue
        parts.append(
            f'<h3 style="font-size:17px;margin:22px 0 8px">{name}　{len(rows)}</h3>'
        )
        parts.append(
            TABLE.replace("<table ", '<table role="presentation" class="idx" ', 1)
        )
        for a in sorted(rows, key=lambda a: a["rank"]):
            title = f'<a style="color:#111;text-decoration:none" href="{escape(a["url"])}">{escape(a["title"])}</a>'
            if a["decision"].startswith("TOP"):
                title = "<b>" + title + "</b>"
            parts.append(
                f'<tr><td style="padding:5px 0">{title}</td><td width="55" align="right" valign="top" style="padding:6px 0;font-size:12px"><a style="color:#555" href="{escape(a["notion_url"])}">Notion</a></td></tr>'
            )
        parts.append("</table>")
    return "".join(parts)


def missing_section(gaps):
    if not gaps:
        return ""
    out = [f'<h3 style="{RULE};font-size:17px">本文未取得・未評価</h3>']
    for gap in sorted(gaps, key=lambda g: not g["important"]):
        title = gap["title"]
        name = (
            link(gap["url"], title)
            if title and gap["url"]
            else escape(title or "見出し不明")
        )
        if gap["important"]:
            name = f"<b>要確認　{name}</b>"
        out.append(f'<p style="{SMALL}">{name}　{escape(gap["reason"])}</p>')
    return "".join(out)


def validate(html, items, gaps=()):
    check(items)
    soup = BeautifulSoup(html, "html.parser")
    if (
        soup.find(["script", "iframe", "form", "img"])
        or "\ufffd" in soup.get_text()
        or html.count("<table") != html.count("</table>")
    ):
        raise ValueError("invalid_html")
    links = {a[k] for a in items for k in ("url", "notion_url")}
    for a in items:
        links.update(b["url"] for b in a["past"])
    for gap in gaps:
        if gap["url"]:
            from src.nikkei_ranking import ident

            ident(gap["url"])
            links.add(gap["url"])
    if any(a.get("href") not in links for a in soup.select("a")):
        raise ValueError("unknown_link")
    rows = soup.select("table.idx tr")
    expected = {a["url"]: (a["title"], a["notion_url"]) for a in items}
    if len(rows) != len(expected):
        raise ValueError("index_coverage")
    for row in rows:
        source, notion = row.select("a")
        if expected.pop(source["href"], None) != (source.get_text(), notion["href"]):
            raise ValueError("index_mapping")


def render(items, top, other, day, edition, failed, editor):
    when = date.fromisoformat(day)
    ed = "朝刊" if edition == "morning" else "夕刊"
    weekday = [
        "MONDAY",
        "TUESDAY",
        "WEDNESDAY",
        "THURSDAY",
        "FRIDAY",
        "SATURDAY",
        "SUNDAY",
    ][when.weekday()]
    title = subject(top, when, ed)
    preview = next(
        (clean(a["detail"]["fact"]) for a in reversed(top) if a["detail"]["fact"]),
        f"{len(items)}記事を収録",
    )
    parts = [
        '<!doctype html><html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">',
        MARKER,
        "<title>" + escape(title) + "</title>",
        STYLE,
        """</head><body style="margin:0;background:#fff;color:#111111">
           <div style="display:none;max-height:0;overflow:hidden;mso-hide:all">"""
        + escape(preview)
        + "</div>",
        '<!--[if mso]><table align="center" width="768"><tr><td><![endif]-->',
        """<div class="page" style="max-width:768px;margin:auto;background:#fff;color:#111;font-family:'Yu Gothic',Meiryo,'Hiragino Kaku Gothic ProN',sans-serif;font-size:15px;line-height:1.78;overflow-wrap:anywhere">
           <div class="pad" style="padding:24px 30px">
           <div style="border-top:5px solid #111;border-bottom:1px solid #111;padding:12px 0">""",
        f'<div style="{SMALL};letter-spacing:1px">{when:%Y.%m.%d}　{weekday}</div>',
        f'<h1 style="margin:3px 0 5px;font:bold 30px/1.4 {SERIF}">日経新聞　{ed}</h1>',
        f'<div style="{SMALL};letter-spacing:1px">{len(items)} ARTICLES　|　{len(top)} KEY NEWS</div></div>',
    ]
    if failed:
        parts.append(
            f'<p style="{SMALL}">本文取得に失敗した{failed}件は保存記事数に含みません。</p>'
        )

    missing = sum(not a["body"] for a in items)
    if missing:
        parts.append(
            f'<p style="{SMALL}">本文未取得の{missing}件は索引に収録しています。</p>'
        )
    if editor.mode != "normal":
        notice = {
            "simple": (
                "簡易版　最終分析の検証を通過できなかったため、確認済みの事実のみ掲載します。"
                if editor.reason in ("analysis_unverified", "analysis_failure", "incomplete_analysis", "top_body_unavailable")
                else "簡易版　一次評価と事実要約のみ"
            ),
            "index": (
                "予算制限・AI分析なし"
                if editor.reason == "issue_budget"
                else "索引版　分析を完了できなかったため、取得済みの記事と原文リンクを掲載します。"
            ),
            "blocked": "検証用・配信停止",
        }[editor.mode]
        parts.append(f'<p style="{TEXT}">{notice}</p>')

    def paragraph(text):
        parts.append(f'<p style="{TEXT}">{escape(text)}</p>')

    def sources(rows):
        parts.append(f'<p style="{SMALL}">{"　".join(rows)}</p>')

    def related(a):
        return [refs(a)] + [link(b["url"], b["title"]) for b in a["group"]]

    by_id = {a["rank"]: a for a in items}

    def evidence(item):
        sources([link(by_id[i]["url"], by_id[i]["title"]) for i in item["ids"]])

    if editor.conclusions:
        parts.append(section(1, "Executive Summary"))
        for row in editor.conclusions:
            paragraph(row["text"])
    if top:
        parts.append(section(2, "Key News"))
        for a in top:
            d = a["detail"]
            parts.append(
                f'<h3 style="{RULE};padding-top:14px;font-size:20px;line-height:1.5;margin:20px 0 8px">{escape(a["title"])}</h3>'
            )
            if a["status"] == "UPDATE":
                parts.append(f'<div style="{SMALL}">続報</div>')
            if a.get("partial"):
                parts.append(f'<div style="{SMALL}">原文抜粋</div>')
            if a.get("delta") and a["delta"] not in d["fact"]:
                paragraph("前報からの変化　" + a["delta"])
            paragraph(d["fact"])
            if d.get("analysis"):
                parts.append(f'<div style="{SMALL};font-weight:bold">分析</div>')
                paragraph(d["analysis"])
            links = related(a)
            if a["past"] and a["status"] == "UPDATE":
                b = a["past"][0]
                links.append(
                    link(
                        b["url"],
                        "前報 "
                        + b["date"]
                        + (" 朝刊" if b["edition"] == "morning" else " 夕刊")
                        + ("（索引）" if a.get("prior_exposure") == "index" else ""),
                    )
                )
            sources(links)
    if editor.insights:
        parts.append(section(3, "Insights"))
        for row in editor.insights:
            paragraph(row["text"])
            evidence(row)
    if other:
        parts.append(section(4, "Discovery"))
        for a in other:
            parts.append(
                f'<h3 style="font-size:17px;line-height:1.6;margin:18px 0 6px">{escape(a["title"])}</h3>'
            )
            paragraph(a["selection"])
            sources(related(a))
    reminders = [
        a
        for a in items
        if a.get("safety") and a["status"] in ("DUPLICATE", "UNVERIFIED")
    ]
    if reminders:
        sources(
            ["安全上の再注意（既報）"] + [link(a["url"], a["title"]) for a in reminders]
        )
    parts.extend(
        [
            CUT,
            index(items),
            missing_section(editor.gaps),
            TAIL,
            "</div></div><!--[if mso]></td></tr></table><![endif]--></body></html>",
        ]
    )
    html = "".join(parts)
    validate(html, items, editor.gaps)
    return html


def plain(html):
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.find_all("a"):
        a.replace_with(a.get_text() + " " + a["href"])
    return "\n".join(soup.select_one(".page").stripped_strings)


def message(html, threshold):
    msg = EmailMessage()
    msg["Subject"] = BeautifulSoup(html, "html.parser").title.get_text()
    attached = len(html.encode()) > threshold
    if attached:
        before, rest = html.split(CUT)
        idx, after = rest.split(TAIL)
        body = (
            before
            + section(5, "All Articles")
            + "全記事の原文とNotionへのリンクは添付の索引をご覧ください。"
            + after
        )
        if len(body.encode()) > threshold:
            raise ValueError("main_report_oversize")
    else:
        body = html
    msg.set_content(plain(body))
    msg.add_alternative(body, subtype="html", cte="base64")
    if attached:
        attachment = (
            '<!doctype html><html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            + STYLE
            + '</head><body><div class="page" style="max-width:768px;margin:auto;font:15px/1.8 sans-serif">'
            + idx
            + "</div></body></html>"
        )
        msg.add_attachment(
            attachment.encode(),
            maintype="text",
            subtype="html",
            filename="nikkei-index.html",
        )
    return msg
