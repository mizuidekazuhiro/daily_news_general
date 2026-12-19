"""Evidence-based geography and topic labels for saved articles."""

from __future__ import annotations

from dataclasses import dataclass
from html import unescape
import re
import unicodedata
from typing import Any


CLASSIFICATION_VERSION = 1
GEOGRAPHIES = {
    "India": r"インド(?!ネシア)|(?<!\w)India(?:n)?(?=\W|$)",
    "Indonesia": r"インドネシア|\bIndonesia\b",
    "Australia": r"オーストラリア|豪州|豪(?=ワイヤラ|政府)|\bAustralia\b|\bSydney\b",
    "United States": (
        r"米国|米(?=政府|政権|中間選挙|通商代表部|南部|国内|鉄鋼労組|テック株|USスチール)"
        r"|全米|トランプ(?:政権)?|(?<!\w)(?-i:U\.?S\.?)(?!\w)|\bUnited States\b"
        r"|\b(?:Texas|Louisiana|Appalachian|Pennsylvania|Indiana|Washington)\b"
    ),
    "Japan": (
        r"日本(?!製鉄|経済新聞|銀行)|東証プライム|日銀|日本鉄鋼連盟"
        r"|(?:群馬|千葉|広島|兵庫|福岡|神奈川|大阪|愛知|岡山|熊本)県|加古川|\bJapan\b"
    ),
    "China": r"中国|\bChin(?:a|ese)\b",
    "European Union": r"欧州連合|欧州委員会|欧州委|\bEU\b",
    "Europe": r"欧州(?!連合|委員会|委)|\bEurope(?:an)?\b",
    "Vietnam": r"ベトナム|\bVietnam\b",
    "Thailand": r"タイ(?![ァ-ヶー])|\bThai(?:land)?\b",
    "Singapore": r"シンガポール|\bSingapore\b",
    "Malaysia": r"マレーシア|\bMalaysia\b",
    "Philippines": r"フィリピン|\bPhilippines\b",
    "Taiwan": r"台湾|\bTaiwan\b",
    "South Korea": r"韓国|\b(?:South )?Korea(?:n)?\b|\bJeonnam-Gwangju\b",
    "Mexico": r"メキシコ|\bMexico\b",
    "Canada": r"カナダ|\bCanada\b",
    "Germany": r"ドイツ|\bGerman(?:y)?\b",
    "Italy": r"イタリア|\bItaly\b|\bLivorno\b",
    "Brazil": r"ブラジル|\bBrazil\b",
    "ASEAN": r"東南アジア|\bASEAN\b",
    "MENA": r"中東|\bMENA\b",
    "United Arab Emirates": r"アラブ首長国連邦|\bUAE\b",
}
TOPIC_PATTERNS = {
    "設備投資・増産": (
        r"新(?:工場|設備|製鉄所|研究施設|施設|ライン|生産拠点)|起工|工場.{0,6}(?:建設|増設|拡張|増築)"
        r"|(?:電炉|高炉|拠点).{0,12}(?:建設|新設|増設)|大型(?:電炉|投資)|設備投資|能力増強|増産"
        r"|\b(?:new|expands?|builds?|inaugurates?|construction of)\b.{0,35}\b(?:facility|plant|mill|capacity|service cent[er]+)\b"
        r"|\b(?:capacity expansion|expands? downstream capacity|new plant|new mill|investment deal|steel mill project)\b"
        r"|\binvests?\b.{0,30}\b(?:base|plant|mill|facility)\b"
    ),
    "M&A・提携": (
        r"買収|合併|合弁|株式取得|出資|資本提携|事業.{0,15}(?:売却|譲渡)|株式.{0,12}取得"
        r"|\b(?:acqui(?:re[sd]?|sition)|merger|joint venture|partnership|share swap|shareholder backlash|signs? (?:an? )?MoU)\b"
        r"|\bdeal to expand\b"
    ),
    "政策・通商": (
        r"関税|通商措置|保護貿易|貿易協議|貿易協定|貿易委員会|政策支援|補助金"
        r"|\b(?:tariffs?|trade (?:policy|agreement|talks)|CPTPP|FTA|anti-dumping|national standard)\b"
    ),
    "脱炭素": (
        r"脱炭素|低炭素|CO2削減|二酸化炭素.{0,10}(?:抑|削減)|環境負荷の(?:小さ|少な)"
        r"|GXスチール|\b(?:decarboni[sz]\w*|low.carbon|green steel|hydrogen.based ironmaking|carbon capture|mineral carbonation)\b"
    ),
    "需要・市況": (
        r"鋼材(?:販売)?価格|鋼材需給|輸送.{0,10}(?:増|減)|輸出.{0,12}(?:低水準|増|減)"
        r"|株価|株安|株式市場|ルピー|インドネシア市場"
        r"|\b(?:prices?|demand|imports?|exports?|output (?:rises|falls|drops)|buyers|spot market)\b"
    ),
    "業績・経営": (
        r"純利益|業績|決算|企業年金|経営破綻|解雇|高炉を閉鎖|労使協約|暫定合意"
        r"|\b(?:earnings|profit|operating income|layoffs?|labou?r agreement|business growth)\b"
    ),
}
TOPICS = tuple(TOPIC_PATTERNS)

COUNTRY_PATTERNS = {name: re.compile(pattern, re.I) for name, pattern in GEOGRAPHIES.items()}
TOPIC_MATCHERS = {name: re.compile(pattern, re.I) for name, pattern in TOPIC_PATTERNS.items()}
LOCATION_AFTER = re.compile(
    r"^(?:で|に(?:ある|新|工場|建設|進出)|への|行き|向け|の(?:工場|製鉄所|株式市場|市場|大手)?|"
    r"(?:からの(?:鉄鋼)?輸出|投資銀行|市場|株|ルピー|政府|政権|中間選挙|製鉄所|鉄鋼労組))|"
    r"^(?:[、,]|(?:['’]s)?\s+(?:steel|government|market|tariff|imports?|exports?))", re.I,
)
LOCATION_BEFORE = re.compile(r"(?:\b(?:in|at|near|from|to|based in)\s+|(?:所在地|地域)(?:は|が))$", re.I)
MULTILATERAL = re.compile(r"^米中[、,]|(?:CPTPP|multilateral).{0,24}(?:加盟|accession)", re.I)
UNAVAILABLE_BODY = re.compile(r"^(?:This website is using a security service|Copyright \(c\))", re.I)
COOKIE_NOTICE = re.compile(
    r"^We use cookies.*?(?:market insights, and blog stories\.|Manage cookies)\s*", re.I
)


@dataclass(frozen=True)
class ArticleClassification:
    geography: str | None
    topics: tuple[str, ...]
    review_fields: tuple[str, ...]
    has_body: bool

    def as_record(self) -> dict[str, Any]:
        return {
            "version": CLASSIFICATION_VERSION,
            "geography": self.geography,
            "topics": list(self.topics),
            "review_fields": list(self.review_fields),
            "has_body": self.has_body,
        }


def article_sentences(title: str, body: str) -> list[str]:
    """Return the headline and the first few article sentences."""
    def normalize(value: str) -> str:
        value = unicodedata.normalize("NFKC", unescape(value))
        value = re.sub(r"<br\s*/?>", "\n", value, flags=re.I)
        return re.sub(r"</?[^>\n]+>", "", value)

    headline = " ".join(normalize(title).split())[:350]
    lead = normalize(body[:4500]).replace("\r", "")
    if UNAVAILABLE_BODY.match(lead.lstrip()):
        return [headline]
    lead = COOKIE_NOTICE.sub("", lead.strip())
    lead = re.sub(r"【[^】\n]{1,50}=[^】\n]{1,35}】", "", lead)
    paragraphs = re.split(r"\n+|(?<=。)|(?<=[.!?])\s+(?=[A-Z])", lead)
    sentences = [headline]
    for paragraph in paragraphs:
        sentence = " ".join(paragraph.split()).strip()
        if not sentence or sentence in sentences:
            continue
        if sentence.startswith(("トピックをフォロー", "この記事は", "続きを読む", "関連記事")):
            continue
        sentences.append(sentence[:360])
        if len(sentences) >= 7:
            break
    return sentences


def classify_article(title: str, body: str = "") -> ArticleClassification:
    sentences = article_sentences(title, body)
    headline = sentences[0]
    geography_scores: dict[str, int] = {}
    for name, pattern in COUNTRY_PATTERNS.items():
        strengths = []
        for index, sentence in enumerate(sentences):
            for match in pattern.finditer(sentence):
                before = sentence[:match.start()]
                after = sentence[match.end():]
                location = LOCATION_BEFORE.search(before) or LOCATION_AFTER.match(after)
                if index == 0 and match.start() == 0:
                    location = True
                strengths.append((4 if index == 0 else 2) + (2 if location else 0))
        if strengths:
            geography_scores[name] = max(strengths)

    ranked = sorted(geography_scores, key=lambda name: -geography_scores[name])
    geography = None
    if ranked and not MULTILATERAL.search(headline):
        best = geography_scores[ranked[0]]
        second = geography_scores[ranked[1]] if len(ranked) > 1 else 0
        if best >= 4 and best > second:
            geography = ranked[0]

    title_topics = [topic for topic, pattern in TOPIC_MATCHERS.items() if pattern.search(headline)]
    lead_topics = [
        topic for topic, pattern in TOPIC_MATCHERS.items()
        if topic not in title_topics and any(pattern.search(sentence) for sentence in sentences[1:3])
    ]
    topics = title_topics[:2] if title_topics else lead_topics[:1]
    review = []
    if len(sentences) > 1:
        if geography is None or len(ranked) > 1:
            review.append("geography")
        if not title_topics or len(title_topics) > 1 or lead_topics:
            review.append("topics")

    return ArticleClassification(geography, tuple(topics), tuple(review), len(sentences) > 1)


NOTION_FIELDS = {"Article Geography": "select", "Topics": "multi_select", "Classification Version": "number"}


def classification_schema_ready(schema: dict[str, Any]) -> bool:
    return all((schema.get(name) or {}).get("type") == kind for name, kind in NOTION_FIELDS.items())


def classification_properties(
    classification: dict[str, Any],
    schema: dict[str, Any],
    existing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build an additive patch when the target schema and input are complete."""
    if classification.get("version") != CLASSIFICATION_VERSION or not classification_schema_ready(schema):
        return {}
    existing = existing or {}
    version = (existing.get("Classification Version") or {}).get("number")
    if version is not None and (version > CLASSIFICATION_VERSION or not classification["has_body"]):
        return {}
    geography = classification["geography"]
    desired = {
        "Article Geography": {"select": {"name": geography} if geography else None},
        "Topics": {"multi_select": [{"name": tag} for tag in classification["topics"]]},
        "Classification Version": {"number": CLASSIFICATION_VERSION},
    }
    previous_geography = (existing.get("Article Geography") or {}).get("select") or {}
    previous_topics = (existing.get("Topics") or {}).get("multi_select") or []
    if (
        version == CLASSIFICATION_VERSION
        and previous_geography.get("name") == geography
        and {item["name"] for item in previous_topics} == set(classification["topics"])
    ):
        return {}
    return desired
