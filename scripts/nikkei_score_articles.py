import json
import hashlib
import math
import sys
import os
import re
from pathlib import Path
from statistics import mean
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
from src.nikkei_scoring_inputs import headline_for_article, article_type_exclusion
from src.classifiers.saved_article_classification import classify_article

load_dotenv()

INPUT_JSON = Path("logs/nikkei_articles_full.json")
INVENTORY_JSON = Path("logs/nikkei_issue_run_inventory.json")
OUTPUT_JSON = Path("logs/nikkei_articles_scored.json")
SUMMARY_JSON = Path("logs/nikkei_score_summary.json")
NOTION_VERSION = "2022-06-28"

NAV_BODY_KEYWORDS = ["速報", "アクセスランキング", "トピック一覧", "おくやみ", "プレスリリース", "メディア一覧", "ビューアーで読む", "朝刊・夕刊"]


def env_bool(name: str, default: str) -> bool:
    return os.getenv(name, default).strip().lower() == "true"


def notion_headers(token: str) -> dict[str, str]:
    if not token:
        raise RuntimeError("NOTION_TOKEN が未設定です")
    return {
        "Authorization": f"Bearer {token}",
        "Notion-Version": NOTION_VERSION,
        "Content-Type": "application/json",
    }


def parse_prop_text(prop: dict[str, Any]) -> str:
    ptype = prop.get("type")
    if ptype in {"title", "rich_text"}:
        return "".join(p.get("plain_text", "") for p in prop.get(ptype, []))
    if ptype == "select":
        return (prop.get("select") or {}).get("name", "")
    if ptype == "number":
        n = prop.get("number")
        return "" if n is None else str(n)
    if ptype == "checkbox":
        return "true" if prop.get("checkbox") else "false"
    return ""


def split_keywords(raw: str) -> list[str]:
    """Split comma/newline/pipe separated rules and standalone OR tokens only.

    The previous implementation split every substring "or" (case-insensitive),
    corrupting words such as "north" and "Hormuz" into one-letter keywords.
    """
    if not raw:
        return []
    text = str(raw).replace("\r\n", "\n")
    text = re.sub(r"(?<![A-Za-z0-9])OR(?![A-Za-z0-9])", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"[\n,、;|　]+", "\n", text)
    return [t.strip() for t in text.split("\n") if t.strip()]


def _contains_keyword(target: str, keyword: str) -> bool:
    """Match Japanese keywords by substring and ASCII keywords on token boundaries.

    Boundary matching prevents short rules such as "us" from matching "USEN".
    Phrases still match naturally, e.g. "data center" or "capacity expansion".
    """
    kw = str(keyword or "").strip().lower()
    if not kw:
        return False
    text = str(target or "").lower()
    if re.fullmatch(r"[ァ-ヿー]+", kw):
        # Avoid country-name substring collisions such as タイ in タイプ or インド in インドネシア.
        return re.search(r"(?<![ァ-ヿー])" + re.escape(kw) + r"(?![ァ-ヿー])", text) is not None
    if not re.fullmatch(r"[\x00-\x7f]+", kw):
        return kw in text

    left = r"(?<![a-z0-9])" if kw[0].isalnum() else ""
    right = r"(?![a-z0-9])" if kw[-1].isalnum() else ""
    return re.search(left + re.escape(kw) + right, text, flags=re.IGNORECASE) is not None


def should_exclude(source_title: str, page_title: str, body: str) -> tuple[bool, str]:
    # Signature retained for callers; body must not determine article genre.
    headline, _ = headline_for_article({"source_title": source_title, "page_title": page_title, "text": body})
    return article_type_exclusion(headline, source_title)


def is_navigation_like_body(text: str) -> bool:
    body = str(text or "").strip()
    if not body:
        return False
    hits = sum(body.count(k) for k in NAV_BODY_KEYWORDS)
    sentence_count = body.count("。")
    return hits >= 2 or (sentence_count <= 1 and len(body) > 150)


def clean_text_for_scoring(text: str) -> str:
    body = str(text or "").replace("<br>", "\n")
    drop_exact = {
        "共有", "文字サイズ", "小", "中", "大", "自動翻訳",
        "英文（システムによる自動翻訳）を表示する", "日経の記事利用サービス",
        "保存", "印刷 翻訳", "検索する", "その他", "［有料会員限定］", "[有料会員限定]",
    }
    drop_patterns = [
        r"朝夕刊や電子版ではお伝えしきれない情報をお届けします。?.*",
        r"企業での記事共有や会議資料への転載・複製.*",
        r".*注文印刷.*", r".*詳しくはこちら.*", r"^\d+文字$",
        r".*javascript:void\(0\).*", r"^その他javascript:void\(0\).*$",
    ]
    kept = []
    for line in body.splitlines():
        line = line.strip()
        if not line or line in drop_exact:
            continue
        if any(re.search(pattern, line) for pattern in drop_patterns):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def extract_article_id(url: str) -> str:
    u = str(url or "")
    if not u:
        return ""
    parsed = urlparse(u)
    ng = parse_qs(parsed.query).get("ng", [""])[0]
    if ng:
        return ng
    m = re.search(r"/article/([A-Z0-9]+)(?:/|$)", parsed.path)
    return m.group(1) if m else ""


def dedupe_articles(articles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ranked: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for a in articles:
        aid = extract_article_id(a.get("url", "")) or a.get("url", "")
        cand = dict(a)
        cand["article_id"] = extract_article_id(cand.get("url", ""))
        has_body = bool(str(cand.get("text") or "").strip())
        cand_rank = 2 if has_body and cand.get("source") != "notion_existing" else 1 if has_body else 0
        if aid not in ranked:
            ranked[aid] = {"rank": cand_rank, "item": cand}
            order.append(aid)
            continue
        if cand_rank > ranked[aid]["rank"]:
            ranked[aid] = {"rank": cand_rank, "item": cand}
    return [ranked[k]["item"] for k in order]


def load_rules(token: str, rules_db_id: str, rule_types: set[str]) -> list[dict[str, Any]]:
    rules: list[dict[str, Any]] = []
    cursor = None
    while True:
        payload: dict[str, Any] = {"page_size": 100}
        if cursor:
            payload["start_cursor"] = cursor
        resp = requests.post(
            f"https://api.notion.com/v1/databases/{rules_db_id}/query",
            headers=notion_headers(token), json=payload, timeout=60,
        )
        resp.raise_for_status()
        data = resp.json()
        for item in data.get("results", []):
            p = item.get("properties", {})
            enabled = p.get("Enabled", {}).get("checkbox") is True or parse_prop_text(p.get("Enabled", {})).lower() == "true"
            rule_type = parse_prop_text(p.get("RuleType", {})).strip().lower()
            if not enabled:
                continue
            if rule_types and rule_type and rule_type not in rule_types:
                continue
            weight_text = parse_prop_text(p.get("Weight", {})).strip()
            priority_text = parse_prop_text(p.get("Priority", {})).strip()
            rules.append({
                "tag_name": parse_prop_text(p.get("TagName", {})).strip(),
                "rule_type": rule_type,
                "match_field": parse_prop_text(p.get("MatchField", {})).strip().lower() or "both",
                "weight": float(weight_text) if weight_text else 0.0,
                "priority": int(float(priority_text)) if priority_text else 0,
                "keywords": split_keywords(parse_prop_text(p.get("Keywords", {}))),
                "negative_keywords": split_keywords(parse_prop_text(p.get("NegativeKeywords", {}))),
            })
        if not data.get("has_more"):
            break
        cursor = data.get("next_cursor")
    return rules


def derive_tags_from_rules(tags_by_type: dict[str, list[str]]) -> dict[str, list[str]]:
    return {
        "country_tags": tags_by_type.get("country", []),
        "sector_tags": tags_by_type.get("sector", []),
        "importance_tags": tags_by_type.get("importance", []),
        "business_impact_areas": tags_by_type.get("business_impact", []),
        "watch_themes": tags_by_type.get("watch_theme", []),
    }


def relevant_rule(tag, title, body):
    from src.nikkei_ranking import STEEL, DEAL, TRADE
    lead = title + " " + body[:180]
    if tag in {"Steel Plant Investment", "製鉄所の設備投資"}:
        return bool(re.search(STEEL, lead, re.I) and
                    re.search(r"製鉄所|製鋼所|高炉|電炉|鉄鋼メーカー|製鉄|製鋼|JFE", lead, re.I) and
                    re.search(r"設備投資|能力増強|新設|増設|改修|更新|建設|投資額", lead))
    if tag == "データセンター由来の鋼材需要":
        return bool(re.search("データセンター", lead) and re.search("鋼材|形鋼|鉄骨", lead))
    if tag == "JV・買収・提携":
        return bool(re.search(DEAL, lead, re.I))
    if tag == "Policy/Tariff":
        return bool(re.search(TRADE + "|政策金利|産業政策|輸入制限|政府補助|制裁", lead, re.I))
    if tag == "政策支援・補助金":
        return bool(re.search("政府|経産省|産業|製造|工場|エネルギー|投資", lead))
    if tag in {"決算だけで投資文脈なし", "一般市況だけ", "イベント・受賞・展示会"}:
        return not re.search(TRADE + "|" + DEAL + "|延期|停止|提訴|政策|売却|撤退|恩赦", title, re.I)
    return True


def score_article(article: dict[str, Any], rules: list[dict[str, Any]], min_report_score: float) -> dict[str, Any]:
    from src.nikkei_editor import config
    guard = config()["enabled"]
    canonical_title, title_source = headline_for_article(article)
    source_title = page_title = canonical_title
    raw_body = str(article.get("text") or "")
    body = clean_text_for_scoring(raw_body)
    body_used_for_scoring = bool(body) and not is_navigation_like_body(body)
    body_for_score = body if body_used_for_scoring else ""
    title_text = canonical_title.lower()
    body_text = body_for_score.lower()
    both_text = f"{title_text}\n{body_text}"

    score = 0.0
    priority = 0
    tags: list[str] = []
    matched_rules: list[str] = []
    tags_by_type: dict[str, list[str]] = {}
    negative_matches: list[str] = []
    score_breakdown: list[dict[str, Any]] = []

    for rule in rules:
        field = rule.get("match_field", "both")
        target = title_text if field == "title" else body_text if field == "body" else both_text
        positive_hits = [kw for kw in rule.get("keywords", []) if _contains_keyword(target, kw)]
        negative_hits = [kw for kw in rule.get("negative_keywords", []) if _contains_keyword(target, kw)]
        tag = rule.get("tag_name", "")

        # NegativeKeywords are exception/suppression conditions for the rule.
        # They do not create a second penalty on their own.
        if positive_hits and negative_hits:
            for hit in negative_hits:
                negative_matches.append(f"{tag}:{hit}")
            score_breakdown.append({
                "tag": tag, "type": "suppressed_by_negative",
                "hits": positive_hits, "negative_hits": negative_hits, "weight": 0.0,
            })
            continue

        if positive_hits and guard and not relevant_rule(tag, canonical_title, body_for_score):
            score_breakdown.append({"tag": tag, "type": "insufficient_context", "weight": 0.0})
            continue
        if positive_hits:
            score += float(rule.get("weight", 0.0))
            priority = max(priority, int(rule.get("priority", 0)))
            if tag and tag not in tags:
                tags.append(tag)
            if tag and tag not in matched_rules:
                matched_rules.append(tag)
            rtype = str(rule.get("rule_type") or "")
            if tag and rtype:
                tags_by_type.setdefault(rtype, [])
                if tag not in tags_by_type[rtype]:
                    tags_by_type[rtype].append(tag)
            score_breakdown.append({
                "tag": tag, "type": "positive", "hits": positive_hits,
                "weight": rule.get("weight", 0.0),
            })

    exclude_candidate, exclude_reason = should_exclude(str(article.get("source_title") or ""), page_title, body)
    if exclude_candidate:
        reason_to_read = f"除外候補: {exclude_reason}"
    elif score >= min_report_score and tags:
        reason_to_read = f"{'、'.join(tags)}のルールに一致。商社業務への影響確認対象。"
    else:
        reason_to_read = ""

    out = dict(article)
    out.update({
        "raw_source_title": article.get("source_title", ""),
        "raw_page_title": article.get("page_title", ""),
        "source_title": canonical_title,
        "page_title": canonical_title,
        "scoring_title_source": title_source,
        "importance_score": score,
        "priority": priority,
        "tags": tags,
        "matched_rules": matched_rules,
        "negative_matches": negative_matches,
        "reason_to_read": reason_to_read,
        "exclude_candidate": exclude_candidate,
        "exclude_reason": exclude_reason,
        "score_breakdown": score_breakdown,
        "body_used_for_scoring": body_used_for_scoring,
        **derive_tags_from_rules(tags_by_type),
    })
    return out


def select_report_articles(
    articles: list[dict[str, Any]], selection_mode: str, min_report_score: float,
    top_rank: int, include_ties: bool,
) -> tuple[list[dict[str, Any]], float | None, str]:
    mode = (selection_mode or "top_importance_rank").strip().lower()
    candidates = [
        a for a in articles
        if a.get("importance_score") is not None and not bool(a.get("exclude_candidate"))
    ]
    eligible = [a for a in candidates if float(a.get("importance_score", 0)) >= min_report_score]

    if mode == "threshold":
        ordered = sorted(
            eligible,
            key=lambda a: (
                float(a.get("importance_score", 0)), int(a.get("priority", 0)),
                str(a.get("issue_date") or ""), str(a.get("source_title") or a.get("page_title") or ""),
            ), reverse=True,
        )
        return ordered, min_report_score, "threshold"

    ordered = sorted(
        eligible,
        key=lambda a: (
            float(a.get("importance_score", 0)), int(a.get("priority", 0)),
            str(a.get("issue_date") or ""), str(a.get("source_title") or a.get("page_title") or ""),
        ), reverse=True,
    )
    if top_rank <= 0 or len(ordered) <= top_rank:
        return ordered, None, "top_importance_rank_with_ties" if include_ties else "top_importance_rank"

    cutoff_score = float(ordered[top_rank - 1].get("importance_score", 0))
    if include_ties:
        return [a for a in ordered if float(a.get("importance_score", 0)) >= cutoff_score], cutoff_score, "top_importance_rank_with_ties"
    return ordered[:top_rank], cutoff_score, "top_importance_rank"


def validate_and_snapshot_rules(rules: list[dict[str, Any]]) -> str:
    """An empty/broken rule set is a failure, not an ordinary no-news day."""
    if not rules or not any(rule.get("keywords") for rule in rules):
        raise RuntimeError("nikkei_scoring_rules_invalid:no_enabled_keywords")
    for index, rule in enumerate(rules):
        if not math.isfinite(float(rule.get("weight", 0))) or not math.isfinite(float(rule.get("priority", 0))):
            raise RuntimeError(f"nikkei_scoring_rules_invalid:nonfinite_weight_or_priority:{index}")
    payload = json.dumps(rules, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    fingerprint = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    path = SUMMARY_JSON.with_name("nikkei_rules_snapshot.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"rules_fingerprint": fingerprint, "rules": rules},
                               ensure_ascii=False, indent=2), encoding="utf-8")
    return fingerprint


def write_step_summary(summary: dict[str, Any]) -> None:
    path = os.getenv("GITHUB_STEP_SUMMARY", "")
    if not path:
        return
    body = (
        "## Nikkei scoring\n"
        f"- Result: `{summary['report_state']}`\n"
        f"- Scored: {summary['scored_article_count']}; eligible: {summary['report_candidate_count']}; selected: {summary['report_selected_count']}\n"
        f"- Minimum score: {summary['report_min_importance_score']}; top rank: {summary['report_top_rank']}; ties: {summary['report_include_ties']}\n"
        f"- Body unavailable or rejected: {summary['scoring_body_unused_count']}\n"
        f"- Rules fingerprint: `{summary['rules_fingerprint']}`\n"
        "No qualifying articles is a normal outcome, not a reason to lower the threshold.\n"
    )
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(body)
    except OSError as exc:
        print(f"WARNING: step_summary_unavailable:{type(exc).__name__}")


def main() -> int:
    if not env_bool("NIKKEI_ENABLE_SCORING", "true"):
        print("skip scoring: NIKKEI_ENABLE_SCORING=false")
        return 0

    token = os.getenv("NOTION_TOKEN", "").strip()
    rules_db_id = os.getenv("NOTION_RULES_DB_ID", "").strip()
    if not rules_db_id:
        raise RuntimeError("NOTION_RULES_DB_ID is required when NIKKEI_ENABLE_SCORING=true")

    rule_types = {x.strip().lower() for x in os.getenv("NIKKEI_RULES_FILTER_RULE_TYPES", "country,sector,importance").split(",") if x.strip()}
    min_report_score = float(os.getenv("NIKKEI_MIN_IMPORTANCE_SCORE_FOR_REPORT", "5"))
    report_selection_mode = os.getenv("NIKKEI_REPORT_SELECTION_MODE", "top_importance_rank")
    report_top_rank = int(os.getenv("NIKKEI_REPORT_TOP_IMPORTANCE_RANK", "5"))
    report_include_ties = env_bool("NIKKEI_REPORT_INCLUDE_TIES", "true")

    rules = load_rules(token, rules_db_id, rule_types)
    fingerprint = validate_and_snapshot_rules(rules)
    fetched_articles = json.loads(INPUT_JSON.read_text(encoding="utf-8")) if INPUT_JSON.exists() else []
    inventory = json.loads(INVENTORY_JSON.read_text(encoding="utf-8")) if INVENTORY_JSON.exists() else []
    existing_articles = []
    backfilled_articles = []
    for item in inventory:
        if item.get("status") == "existing_in_notion":
            src = item.get("notion_existing", {})
            existing_articles.append({
                "source_title": src.get("title") or item.get("title", ""),
                "page_title": src.get("title") or item.get("title", ""),
                "url": src.get("url") or item.get("url", ""),
                "issue_date": src.get("issue_date", ""),
                "edition": src.get("edition", ""),
                "text": src.get("text", ""),
                "text_length": len(src.get("text", "")),
                "page_id": src.get("page_id", ""),
                "source": "notion_existing",
            })
        elif item.get("status") == "backfilled_existing":
            match = next((x for x in fetched_articles if x.get("url") == item.get("url")), None)
            if match:
                backfilled_articles.append(match)

    articles = dedupe_articles(fetched_articles + existing_articles)
    scored = [score_article(a, rules, min_report_score) for a in articles]
    if env_bool("ARTICLE_CLASSIFICATION_ENABLED", "false"):
        for article in scored:
            body = clean_text_for_scoring(str(article.get("text") or "")) if article["body_used_for_scoring"] else ""
            article["saved_article_classification"] = classify_article(article["source_title"], body).as_record()
    scored.sort(key=lambda x: (x.get("exclude_candidate", False), -float(x.get("importance_score", 0)), -int(x.get("priority", 0)), -int(x.get("text_length", 0))))

    selected, cutoff_score, selection_mode_used = select_report_articles(
        scored, report_selection_mode, min_report_score, report_top_rank, report_include_ties,
    )
    selected_urls = {str(a.get("url") or "") for a in selected}
    for a in scored:
        included = str(a.get("url") or "") in selected_urls
        a["included_in_report"] = included
        if included:
            a["report_selection_reason"] = "top_importance_rank_or_tie" if selection_mode_used != "threshold" else "above_threshold"
            a["report_excluded_reason"] = ""
        else:
            a["report_selection_reason"] = ""
            if a.get("exclude_candidate"):
                a["report_excluded_reason"] = "exclude_candidate"
            elif float(a.get("importance_score", 0)) < min_report_score:
                a["report_excluded_reason"] = "below_min_importance_score"
            else:
                a["report_excluded_reason"] = "below_top_rank_cutoff" if selection_mode_used != "threshold" else "below_threshold"

    OUTPUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_JSON.write_text(json.dumps(scored, ensure_ascii=False, indent=2), encoding="utf-8")

    by_type: dict[str, int] = {}
    for r in rules:
        key = r.get("rule_type", "") or "(empty)"
        by_type[key] = by_type.get(key, 0) + 1
    scores = [float(x.get("importance_score", 0.0)) for x in scored]
    eligible_count = sum(1 for a in scored if not a.get("exclude_candidate") and float(a.get("importance_score", 0)) >= min_report_score)
    summary = {
        "rules_db_id": rules_db_id,
        "rules_fingerprint": fingerprint,
        "report_state": "eligible_articles" if selected else "no_eligible_articles" if articles else "no_articles",
        "scoring_body_unused_count": sum(1 for a in scored if not a.get("body_used_for_scoring")),
        "scoring_title_normalized_count": sum(1 for a in scored if a.get("raw_source_title") != a.get("source_title") or a.get("raw_page_title") != a.get("page_title")),
        "loaded_rules_count": len(rules),
        "loaded_rules_count_by_type": by_type,
        "enabled_rules_count": len(rules),
        "total_keyword_count": sum(len(r.get("keywords", [])) for r in rules),
        "sample_rule_names": [r.get("tag_name", "") for r in rules[:10]],
        "articles_with_any_match": sum(1 for x in scored if x.get("matched_rules")),
        "max_importance_score": max(scores) if scores else 0.0,
        "min_importance_score": min(scores) if scores else 0.0,
        "avg_importance_score": mean(scores) if scores else 0.0,
        "scored_article_count": len(scored),
        "scoring_input_new_count": len(fetched_articles),
        "scoring_input_existing_count": len(existing_articles),
        "scoring_input_backfilled_body_count": len(backfilled_articles),
        "scoring_input_saved_body_count": sum(1 for a in existing_articles if str(a.get("text") or "").strip()),
        "scoring_input_title_only_count": sum(1 for a in articles if not str(a.get("text") or "").strip() and str(a.get("source_title") or a.get("page_title") or "").strip()),
        "scoring_input_total_count": len(articles),
        "report_selection_mode": selection_mode_used,
        "report_min_importance_score": min_report_score,
        "report_top_rank": report_top_rank,
        "report_include_ties": report_include_ties,
        "report_candidate_count": eligible_count,
        "report_selected_count": len(selected),
        "report_cutoff_importance_score": cutoff_score,
        "selected_article_titles": [str(a.get("source_title") or a.get("page_title") or "") for a in selected],
        "selected_article_scores": [float(a.get("importance_score", 0)) for a in selected],
        "excluded_article_count": max(0, len(scored) - len(selected)),
    }
    SUMMARY_JSON.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    write_step_summary(summary)
    for k, v in summary.items():
        print(f"{k}: {json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v}")
    if scored and summary["max_importance_score"] < min_report_score:
        print(f"INFO: no articles meet report threshold={min_report_score}; maximum={summary['max_importance_score']}. Threshold unchanged; no report will be sent.")
    if summary["report_candidate_count"] < report_top_rank:
        print(f"INFO: eligible report candidates are fewer than top rank. candidate_count={summary['report_candidate_count']} top_rank={report_top_rank}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
