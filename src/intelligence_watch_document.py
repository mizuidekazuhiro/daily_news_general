"""Offline, untrusted documents. Units are evidence candidates, never assertions.

Do not join across pages or columns. Positions are 1-based; PDF coordinates
are points from top left. Keep heading ancestry separate from verbatim text.
"""
import io
import re
import unicodedata
from collections import Counter
from datetime import date, datetime

from src.intelligence_watch_bounds import RELATED, partition


def _clean(value):
    return " ".join(unicodedata.normalize("NFC", str(value or "")).split())


def _date(value):
    value = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", _clean(value), flags=re.I)
    m = re.search(r"\b(20\d\d|19\d\d)[./年-](\d\d?)[./月-](\d\d?)", value)
    if m:
        try:
            return date(*map(int, m.groups())).isoformat()
        except ValueError:
            return ""
    for fmt in ("%B %d, %Y", "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            pass
    return ""


def _html(data, doc):
    from bs4 import BeautifulSoup, Comment
    soup = BeautifulSoup(data, "html.parser")

    def meta(selector, attr="content"):
        tag = soup.select_one(selector)
        return _clean(tag and tag.get(attr))

    doc["published"] = _date(meta('meta[property="article:published_time"]') or
                             meta('meta[itemprop="datePublished"]') or
                             meta("article time[datetime]", "datetime"))
    doc["issuer"] = meta('meta[property="og:site_name"]')
    doc["title"] = meta('meta[property="og:title"]') or _clean(soup.title and soup.title.text)
    doc["pages"] = doc["processed"] = 1
    for tag in soup.select("script,style,template,nav,footer,aside,form,iframe,noscript,"
                           "[hidden],[aria-hidden=true],[role=navigation],[role=contentinfo]"):
        tag.decompose()
    container = soup.main or soup.body or soup
    articles = container.find_all("article")
    candidates = container.select('[itemprop="articleBody"], .post-content, .article-body, '
                                  '.entry-content, [class*="post-content"]')
    root = candidates[0] if len(candidates) == 1 else None
    if not root:
        # An <article> may be a card, even the first <article> on a news page.
        stories = [node for node in articles if node.find(["p","table","blockquote"])]
        if len(stories) > 1:
            doc["held"] += len(stories)
            doc["quality"] = "HEADLINE_ONLY"
            return
        root = stories[0] if stories else container
    for tag in root.find_all("article"):
        tag.decompose()
        doc["held"] += 1
    if (container.find(class_=re.compile(r"^(?:paywall|subscription-gate)$", re.I))
            or root.find(string=re.compile(r"subscribe to (?:continue|read|unlock)|"
                                           r"sign in to continue|会員限定記事|有料会員限定", re.I))):
        doc["quality"] = "PAYWALL"
        return
    ignore = re.compile(r"(?:^|[ _-])(?:related(?:[-_]?(?:news|posts|articles))?|recommendations?|"
                        r"sidebar|advert(?:isement)?|ads?|social|breadcrumb|footer|cookies?|"
                        r"navigation|newsletter|share[-_]?buttons)(?:$|[ _-])", re.I)
    for tag in root.find_all(True):
        if tag.attrs and ignore.search(" ".join(tag.get("class", []) + [tag.get("id", "")])):
            tag.decompose()
            doc["held"] += 1
    for br in root.find_all("br"):
        br.replace_with("\n")
    # Preserve free text interrupted by nested containers. Avoid duplicating the
    # same paragraph when a CMS uses both semantic and presentation wrappers.
    block = {"p","ul","ol","li","table","div","section","article","main","blockquote",
             "dl","pre","figure","h1","h2","h3","h4","h5","h6"}
    for node in [root, *root.find_all(["div","section"])]:
        paragraph = None
        for child in list(node.children):
            if child.name in block:
                paragraph = None
            elif not isinstance(child, Comment) and (child.name or child.strip()):
                if paragraph is None:
                    paragraph = soup.new_tag("p")
                    child.insert_before(paragraph)
                paragraph.append(child.extract())
    labels = []
    rows = []
    linked = set()
    skip = False
    tags = ["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "dt", "dd", "blockquote",
            "caption", "figcaption", "tr", "pre", "div", "section", "small"]
    for tag in root.find_all(tags):
        if tag.name != "tr" and tag.find_parent("tr"):
            continue
        if tag.name in {"section", "div", "blockquote", "li", "dd"} and tag.find(tags):
            continue
        if tag.name == "small" and tag.find_parent(["p", "li", "figcaption"]):
            continue
        value = _clean(tag.get_text(" ", strip=True))
        if not value:
            continue
        kind, attrs = "paragraph", {}
        if tag.name.startswith("h"):
            skip = bool(RELATED.fullmatch(value))
            if not skip:
                level = int(tag.name[1:])
                labels = [p for p in labels if p[0] < level] + [(level, value)]
                if not doc["title"]:
                    doc["title"] = value
                kind = "heading"
        if skip:
            doc["held"] += 1
            continue
        if tag.name == "tr":
            cells = [_clean(c.get_text(" ")) for c in tag.find_all(["th", "td"], recursive=False)]
            if not any(cells):
                continue
            value = " | ".join(cells)
            attrs["cells"] = cells
            kind = "row"
            table = tag.find_parent("table")
            if table and table.find("tr") is tag:
                doc["tables"] += 1
            if table and table.find("th"):
                attrs["headers"] = [_clean(c.get_text(" ")) for c in table.th.parent.find_all("th")]
        if tag.name in {"caption", "figcaption", "small"}:
            kind = tag.name
        if tag.a and len(_clean(tag.a.get_text(" "))) >= .75 * len(value):
            linked.add(len(rows))
        rows.append(dict(text=value, page=1, column=1, section=" / ".join(x[1] for x in labels),
                         kind=kind, **attrs))
    if not rows and not doc["held"]:
        if root.find("a"):
            doc["quality"] = "HEADLINE_ONLY"
            return
        rows = [dict(text=_clean(t), page=1, column=1, section="", kind="paragraph")
                for t in root.stripped_strings]
    held = partition("\n".join(row["text"] for row in rows), linked)
    for i, row in enumerate(rows):
        if i in held and not (held[i] in {"uncertain_tail", "headline_cluster"}
                              and i not in linked and row["kind"] in {"heading", "row", "figcaption", "small"}):
            doc["held"] += 1
        else:
            doc["units"].append(row)
    if doc["units"] and all(r["kind"] == "heading" for r in doc["units"]):
        doc["quality"] = "HEADLINE_ONLY"


def _lines(page):
    """Create runs from characters. Split horizontal gutters before finding paragraphs."""
    from pdfplumber.utils import collate_line
    for row in page.extract_text_lines():
        run = []
        for c in sorted(row["chars"], key=lambda v: v["x0"]):
            if run and c["x0"] - run[-1]["x1"] > max(13, c["size"] * 1.6):
                yield run, _clean(collate_line(run, tolerance=2))
                run = []
            run.append(c)
        if run:
            yield run, _clean(collate_line(run, tolerance=2))


def _page(page, number):
    units, grids = [], []
    # Use rulings only. A gap between two stories is not a table.
    for grid in page.find_tables():
        cells = [[_clean(c) for c in row] for row in grid.extract()]
        if len(cells) < 2 or max(map(len, cells)) < 2 or sum(bool(v) for r in cells for v in r) < 4:
            continue
        grids.append(grid.bbox)
        for i, row in enumerate(cells):
            if any(row):
                units.append(dict(text=" | ".join(row), cells=row, headers=cells[0],
                                  section="table "+str(len(grids)), page=number, column=0,
                                  row=i,cell_boxes=[list(cell) if cell else None for cell in grid.rows[i].cells],
                                  kind="row", bbox=list(grid.rows[i].bbox)))
    lines = []
    for chars, text in _lines(page):
        if not text:
            continue
        x, y = chars[0]["x0"], min(c["top"] for c in chars)
        end, base = chars[-1]["x1"], max(c["bottom"] for c in chars)
        if any(l <= x and end <= r and t <= (y+base)/2 <= b for l,t,r,b in grids):
            continue
        lines.append((x, y, end, base, text, chars[0]["fontname"]))
    starts = Counter(round(x/12)*12 for x, *_ in lines)
    anchors = []
    for x, count in starts.most_common():
        if count >= 2 and all(abs(x-other) > page.width*.12 for other in anchors):
            anchors.append(x)
    anchors.sort()
    headings, tails = {}, {}
    for x, y, end, base, text, font in lines:
        col = 1 + min(range(len(anchors)), key=lambda i: abs(anchors[i]-x)) if anchors else 1
        prev = tails.get(col)
        heading = len(text) < 130 and re.search("bold|black|heavy",font,re.I)
        kind = "heading" if heading else "paragraph"
        if heading:
            headings[col] = text
        if prev and prev["kind"] == kind == "paragraph":
            l, _, r, b = prev["bbox"]
            # Distinct page, column or vertical gap always starts new evidence.
            if abs(x-l)<12 and -1 <= y-b <= max(2,(base-y)*.48) and not re.match(r"^[●■•※]", text):
                prev["text"] += " "+text
                prev["bbox"][2:] = [max(r,end),base]
                continue
        tails[col] = dict(text=text, page=number, column=col, section=headings.get(col,""),
                          kind=kind, bbox=[x,y,end,base])
        units.append(tails[col])
    units.sort(key=lambda u:(u["column"], u["bbox"][1]))
    return units,len(grids)


def _pdf(data, doc):
    import pdfplumber
    from pdfminer.pdfdocument import PDFPasswordIncorrect
    try:
        pdf = pdfplumber.open(io.BytesIO(data))
    except PDFPasswordIncorrect:
        doc["quality"] = "RESTRICTED"
        return
    with pdf:
        if not pdf.doc.is_extractable:
            doc["quality"] = "RESTRICTED"
            return
        doc["title"] = _clean(pdf.metadata.get("Title"))
        doc["issuer_hint"] = _clean(pdf.metadata.get("Author"))
        doc["pages"] = len(pdf.pages)
        for n, page in enumerate(pdf.pages,1):
            try:
                rows, count = _page(page, n)
                clean = " ".join(v["text"] for v in rows)
                # A page number on an image scan does not make it machine readable.
                if (not clean or (page.images and len(clean)<100)
                        or re.search(r"\(cid:\d+\)|�",clean)):
                    doc["ocr"].append(n)
                doc["units"].extend(rows)
                doc["tables"] += count
                doc["processed"] += 1
            except Exception as error:
                doc["failed"].append(dict(page=n,reason=type(error).__name__))
            finally:
                page.close()
    front = [r["text"] for r in doc["units"] if r["page"] == 1]
    if not doc["title"] and front:
        doc["title"] = front[0]
    # PDF creation date is not a publication date. Only accept an explicit label.
    for i, line in enumerate(front):
        m = re.match(r"^(?:発表日|公表日|発行日|published|release date|date of issue)[:\s：]+(.+)", line, re.I)
        if m and _date(m[1]):
            doc["published"] = _date(m[1])
            break
        if i and re.fullmatch(r"(?:press|news) release|プレスリリース", front[i-1], re.I):
            if re.fullmatch(r"\d{1,2}(?:st|nd|rd|th)? [A-Za-z]+ \d{4}|\d{4}年\d{1,2}月\d{1,2}日", line):
                doc["published"] = _date(line)
                if doc["published"]:
                    break


def extract(data: bytes, media: str, url: str) -> dict:
    """Return serializable evidence. Caller owns HTTP provenance and versioning."""
    doc = dict(title="", issuer="", published="", pages=0, processed=0, tables=0,
               units=[], ocr=[], failed=[], held=0, quality="UNAVAILABLE")
    if not data:
        return doc
    try:
        if data.lstrip().startswith(b"%PDF-"):
            _pdf(data, doc)
        elif "pdf" in media.lower():
            doc["failed"].append(dict(page=0,reason="invalid_pdf_signature"))
        else:
            _html(data, doc)
    except ImportError:
        raise
    except Exception as error:
        doc["failed"].append(dict(page=0,reason=type(error).__name__))
    if doc["units"] and doc["quality"]=="UNAVAILABLE":
        doc["quality"] = ("PARTIAL_TEXT" if doc["ocr"] or doc["failed"] or doc["held"]
                          else "FULL_TEXT_UNVERIFIED")
    elif doc["failed"] and not doc["units"]:
        doc["quality"] = "FAILED"
    doc["period"] = sorted(set(re.findall(
        r"\b(?:Q[1-4]\s*)?FY\s*['’]?\d{2,4}(?:-\d\d)?\b|\d{4}年度(?:第[1-4]四半期)?",
        doc["title"]+" "+" ".join(v["text"] for v in doc["units"] if v["page"]==1),re.I)))
    return doc
