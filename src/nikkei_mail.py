"""One self-contained checkpoint. Rebuild the same MIME parts on resume."""

import re
import unicodedata
from collections import defaultdict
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
        s = clean(a["detail"]["short"])
        # Generic short forms can hide the object or confuse the stage of a deal.
        if re.search("輸出", a["title"]) and "停止" in s and "輸出" not in s:
            s = s.replace("停止", ("対中" if "対中" in a["title"] else "") + "輸出停止")
        if (
            "検討" in s
            and not any(x in s for x in ("、", "・"))
            and "社長" in a["title"]
        ):
            actor = a["title"].split("・")[0]
            if 2 <= len(actor) <= 6 and actor not in s and actor in a["detail"]["fact"]:
                s = actor + "、" + s
        if "契約" in s and "統合" in a["title"] and "統合" not in s:
            s = s.replace("契約", "統合契約")
        if re.search("取得$", s) and "取得すると発表" in a["detail"]["fact"]:
            s += "へ"
        if (
            not s
            or len(s) > 21
            or re.search(r"伯墨|加伯|加墨|墨伯|輸中|^[、。]|[、にをのとがは]$", s)
        ):
            continue
        if len(picks) >= 2 and len("・".join(picks + [s])) > 38:
            break
        picks.append(s)
        if len(picks) == 3:
            break
    return (
        "日経"
        + ed
        + "｜"
        + ("・".join(picks) + "｜" if picks else "")
        + day.strftime("%m/%d")
    )


def index(items):
    parts = [section(6, "ARTICLE INDEX")]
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


def validate(html, items):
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


def render(items, top, other, day, edition, failed=0):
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
        (clean(a["detail"]["brief"]) for a in reversed(top) if a["detail"]["brief"]),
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
        f'<div style="{SMALL};letter-spacing:1px">{len(items)} ARTICLES　|　{len(top)} TOP STORIES</div></div>',
    ]
    if failed:
        parts.append(
            f'<p style="{SMALL}">本文取得に失敗した{failed}件は保存記事数に含みません。</p>'
        )
    if any(not a.get("evaluation") for a in items):
        parts.append(
            f'<p style="{SMALL}">AI一次評価に欠落があります。該当分は暫定評価です。</p>'
        )
    if top:
        parts.append(section(1, "TODAY'S BRIEF"))
        for a in top:
            text = a["detail"]["brief"] or a["title"]
            if re.search(r"ショートトン", text) and re.search(r"\dトン", text):
                text = a["title"]
            if len(text) > 52 and "。" in text and len(text.split("。")[0]) >= 24:
                text = text.split("。")[0] + "。"
            parts.append(
                f'<p style="{TEXT};{RULE};padding-top:8px"><b>【{escape(a["label"])}】</b>{escape(clean(text))}</p>'
            )
        parts.append(section(2, "TOP STORIES"))
    for i, a in enumerate(top, 1):
        d = a["detail"]
        label = "　".join([f"{i:02}", a["label"], a["stage"], a["status"]])
        parts.append(
            f'<div style="{SMALL};{RULE};padding-top:16px;letter-spacing:.6px">{escape(label)}</div>'
        )
        parts.append(
            f'<h3 style="font-size:21px;line-height:1.55;margin:4px 0 12px">{escape(clean(d["headline"] or a["title"]))}</h3>'
        )
        if a.get("fallback") or a.get("partial"):
            parts.append(
                f'<p style="{SMALL}">'
                + (
                    "分析未完了。原文抜粋"
                    if a.get("fallback")
                    else "分析の一部を検証できず省略"
                )
                + "</p>"
            )
        for field, name in [
            ("fact", ""),
            ("context", "背景"),
            ("change", "変化"),
            ("impact", "事業への影響・AI分析"),
            ("watch", "判断のポイント"),
        ]:
            if d[field]:
                lead = f'<b style="font-size:14px">{name}　</b>' if name else ""
                parts.append(f'<p style="{TEXT}">{lead}{escape(clean(d[field]))}</p>')
        parts.append(f'<p style="{SMALL};margin:12px 0 26px">' + refs(a))
        for b in a["group"]:
            parts.append("<br>関連記事　" + refs(b))
        for b in a["past"][:1]:
            parts.append("<br>既報　" + link(b["url"], b["date"] + "　" + b["title"]))
        parts.append("</p>")
    figures = []
    for a in top + other:
        if a.get("fallback"):
            continue
        for f in a["detail"]["figures"]:
            if not any(
                g["name"] == f["name"] or g["value"] == f["value"] for g, _ in figures
            ):
                figures.append((f, a))
    if figures:
        parts.extend(
            [
                section(3, "KEY FIGURES"),
                TABLE.replace("<table ", '<table class="fig" '),
                "<tr>",
            ]
        )
        for h in ("指標", "今回", "比較", "読み方"):
            parts.append(f'<th scope="col" style="{CELL}">{h}</th>')
        parts.append("</tr>")
        for f, a in figures:
            parts.append("<tr>")
            for k in ("name", "value", "compare", "note"):
                cell = link(a["url"], f[k]) if k == "name" else escape(f[k] or "—")
                if k == "name" and a["label"] not in f[k] and len(a["label"]) <= 8:
                    cell = escape(a["label"]) + "　" + cell
                if k == "value":
                    cell = "<b>" + cell + "</b>"
                parts.append(
                    f'<td style="{CELL};font-variant-numeric:tabular-nums">{cell}</td>'
                )
            parts.append("</tr>")
        parts.append("</table>")
    if other:
        parts.append(section(4, "OTHER NEWS"))
        by_category = defaultdict(list)
        for a in other:
            by_category[a["category"]].append(a)
        for category, rows in by_category.items():
            parts.append(
                f'<h3 style="{RULE};font-size:17px;padding-top:10px;margin:18px 0 6px">{category}</h3>'
            )
            for a in rows:
                detail = ("原文抜粋　" if a.get("fallback") else "") + clean(
                    a["detail"]["fact"]
                )
                parts.append(
                    f'<p style="{TEXT}">{escape(detail)}　<span style="{SMALL}">'
                    + link(a["url"], "原文")
                )
                for b in a["group"]:
                    parts.append("　" + link(b["url"], "関連"))
                parts.append("</span></p>")
    watch = [a for a in top + other if a.get("watch")]
    if watch:
        parts.append(section(5, "WATCHLIST"))
        for a in watch:
            b = a["watch"]["prior"]
            parts.append(
                f'<p style="{TEXT}">{escape(a["watch"]["delta"])}<br><span style="{SMALL}">'
                + link(b["url"], b["date"] + "　" + b["title"])
                + "　"
                + link(a["url"], "今回")
                + "</span></p>"
            )
    parts.extend(
        [
            CUT,
            index(items),
            TAIL,
            "</div></div><!--[if mso]></td></tr></table><![endif]--></body></html>",
        ]
    )
    html = "".join(parts)
    validate(html, items)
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
            + section(6, "ARTICLE INDEX")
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
