"""Strict Intelligence output contract, independent of business-policy weights."""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.openai_json_client import OpenAIJsonError


class UnsupportedClaimsError(ValueError):
    def __init__(self, output: dict[str, Any], reasons: list[str]):
        super().__init__("integrity_rejected:" + "; ".join(reasons))
        self.output = output


class UnclassifiedArticlesError(ValueError):
    def __init__(self, output: dict[str, Any], missing: list[dict[str, Any]],
                 *, has_unsupported_claims: bool):
        super().__init__(f"unclassified_articles:count={len(missing)};missing="
                         + json.dumps(missing, ensure_ascii=False))
        self.output = output
        self.has_unsupported_claims = has_unsupported_claims


def retryable_noop_reason(operation: dict[str, Any]) -> str:
    """Integrity/technical rejection is not a successfully classified NOOP."""
    reason = str(operation.get("safety_reason") or "")
    if reason:
        return reason
    policy = str(operation.get("policy_reason") or "")
    return policy if policy.startswith("missing_rule_checks:") else ""


def _object(properties: dict[str, Any]) -> dict[str, Any]:
    return {"type": "object", "properties": properties,
            "required": list(properties), "additionalProperties": False}


def build_schema(ruleset: Any, *, countries: set[str], themes: set[str],
                 event_types: set[str], levels: set[str]) -> dict[str, Any]:
    # Use the same cached Notion snapshot and checklist helper as the prompt.
    from src.intelligence_policy import _checklist_rule_ids

    text = {"type": "string"}
    nonempty = {"type": "string", "pattern": r"\S"}
    refs = {"type": "array", "minItems": 1, "items": _object({
        "source": {"type": "string", "enum": ["nikkei", "general"]},
        "page_id": nonempty, "published_at": text,
    })}
    variants = []
    for action in ("create", "update"):
        check_ids = _checklist_rule_ids(ruleset, action) if ruleset is not None else []
        properties = {
            "action": {"type": "string", "enum": [action]},
            "matched_existing_key": {"type": ["string", "null"]},
            "insight_key": nonempty, "insight": nonempty, "company": text,
            "country": {"type": "array", "items": {"type": "string", "enum": sorted(countries)}},
            "theme": {"type": "array", "items": {"type": "string", "enum": sorted(themes)}},
            "event_type": {"type": "string", "enum": sorted(event_types)},
            "latest_event_type": {"type": "string", "enum": [
                "considering", "announced", "agreement", "approved", "execution_milestone",
                "commissioned", "capacity_change", "transaction", "delay", "cancellation", "policy_change"]},
            "latest_fact_level": {"type": "string", "enum": ["confirmed_fact", "reported"]},
            "event_date": {"type": ["string", "null"]},
            "importance": {"type": "string", "enum": sorted(levels)},
            "confidence": {"type": "string", "enum": sorted(levels)},
            "key_facts": nonempty, "what_changed": text,
            "business_implication": text, "watch_items": text,
            "article_refs": refs,
            "rule_checks": _object({key: {"type": "boolean"} for key in check_ids}),
            "rule_hits": {"type": "array", "items": nonempty}, "rule_reason": nonempty,
        }
        variants.append(_object(properties))
    variants.append(_object({"action": {"type": "string", "enum": ["noop"]},
                             "article_refs": refs, "rule_reason": nonempty}))
    return _object({"operations": {"type": "array", "minItems": 1,
                                   "items": {"anyOf": variants}}})


def validate_operations(raw: dict[str, Any], candidates: list[Any], existing: list[Any],
                        ruleset: Any, normalize: Callable[..., list[dict[str, Any]]]) -> None:
    """Validate every proposed operation and identify coverage gaps separately."""
    def ref_key(ref: dict[str, Any]) -> tuple[str, str]:
        return ref["source"], ref["page_id"].replace("-", "").strip()

    expected = {ref_key(article.ref()): article for article in candidates}
    existing_keys = {item.insight_key for item in existing}
    known_rules = set(ruleset.by_id) if ruleset is not None else set()
    seen: set[tuple[str, str]] = set()
    insight_keys: set[str] = set()
    for index, operation in enumerate(raw["operations"]):
        for ref in operation["article_refs"]:
            key = ref_key(ref)
            if key not in expected:
                raise ValueError(f"unknown_article_ref:operation={index}")
            if key in seen:
                raise ValueError(f"duplicate_article_ref:operation={index}")
            if ref["published_at"] != expected[key].published_at:
                raise ValueError(f"published_at_mismatch:operation={index}")
            seen.add(key)
        if not operation["rule_reason"].strip():
            raise ValueError(f"empty_rule_reason:operation={index}")
        if operation["action"] == "noop":
            continue
        if operation.get("event_date") is not None:
            from datetime import date
            when = date.fromisoformat(operation["event_date"])
            if when.isoformat() > max(ref["published_at"][:10] for ref in operation["article_refs"]):
                raise ValueError("future_event_date")
        key = operation["insight_key"].strip()
        if not key or key in insight_keys:
            raise ValueError(f"empty_or_duplicate_insight_key:operation={index}")
        insight_keys.add(key)
        matched = operation["matched_existing_key"]
        if operation["action"] == "update":
            if matched not in existing_keys or key != matched:
                raise ValueError(f"update_identity_mismatch:operation={index}")
        elif matched is not None or key in existing_keys:
            raise ValueError(f"create_conflicts_with_existing:operation={index}")
        if any(rule not in known_rules for rule in operation["rule_hits"]):
            raise ValueError(f"unknown_rule_id:operation={index}")
        hits = set(operation["rule_hits"])
        if any((rule in hits) != value for rule, value in operation["rule_checks"].items()):
            raise ValueError(f"rule_checks_hits_mismatch:operation={index}")
    normalized = normalize(raw, candidates, existing)
    if len(normalized) != len(raw["operations"]):
        raise ValueError("operations_dropped_by_normalizer")
    normalized_refs = [ref_key(ref) for op in normalized for ref in op.get("article_refs", [])]
    if len(normalized_refs) != len(seen) or set(normalized_refs) != seen:
        raise ValueError("references_dropped_by_normalizer")
    reasons = [reason for operation in normalized if (reason := retryable_noop_reason(operation))]
    if any(not reason.startswith("unsupported_numeric_or_duration_claim:") for reason in reasons):
        raise ValueError("integrity_rejected:" + "; ".join(reasons))
    missing = [expected[key].ref() for key in sorted(set(expected) - seen)]
    if missing:
        raise UnclassifiedArticlesError(raw, missing, has_unsupported_claims=bool(reasons))
    if reasons:
        raise UnsupportedClaimsError(raw, reasons)


def generate_operations_json(*, client: Any, candidates: list[Any], existing: list[Any],
                             normalize: Callable[..., list[dict[str, Any]]],
                             diagnostics_path: Path, defer_unsupported_claims: bool = False,
                             defer_unclassified_articles: bool = False,
                             **generation: Any) -> dict[str, Any]:
    from src import intelligence_pipeline as pipeline
    from src.intelligence_rules import get_active_rules

    # system_prompt has already loaded the policy snapshot before this call.
    ruleset = get_active_rules()
    schema = build_schema(ruleset, countries=pipeline.ALLOWED_COUNTRIES,
                          themes=pipeline.ALLOWED_THEMES, event_types=pipeline.ALLOWED_EVENT_TYPES,
                          levels=pipeline.ALLOWED_LEVELS)
    diagnostics_path.parent.mkdir(parents=True, exist_ok=True)
    diagnostics_path.with_name("intelligence_contract.json").write_text(
        json.dumps({"schema": schema,
                    "rules_fingerprint": ruleset.fingerprint if ruleset is not None else None,
                    "candidate_refs": [article.ref() for article in candidates]},
                   ensure_ascii=False, indent=2), encoding="utf-8",
    )
    generation["system_prompt"] += (
        "\nOUTPUT CONTRACT: Follow the supplied JSON Schema. Classify EVERY new article exactly once, "
        "including a NOOP with article_refs and a nonempty rule_reason when appropriate. "
        "Fields belong directly to each operation, never inside record. "
        "Do not claim that a record has been saved. Copy source IDs and published_at exactly. "
        "For CREATE matched_existing_key is null; UPDATE preserves the exact existing key."
    )
    generation["user_prompt"] += (
        f"\n\nREQUIRED ARTICLE REFERENCES ({len(candidates)}):\n"
        + json.dumps([article.ref() for article in candidates], ensure_ascii=False)
        + "\nBefore returning, match this entire list exactly once to operation article_refs. "
        "Use an evidence-based NOOP when appropriate; never omit an article."
    )
    try:
        return client.generate_structured_json(
            **generation, schema=schema, diagnostics_path=diagnostics_path,
            validate=lambda raw: validate_operations(raw, candidates, existing, ruleset, normalize),
        )
    except OpenAIJsonError as exc:
        rejected = exc.__cause__
        if isinstance(rejected, UnsupportedClaimsError) and defer_unsupported_claims:
            return rejected.output
        if (isinstance(rejected, UnclassifiedArticlesError) and defer_unclassified_articles
                and (defer_unsupported_claims or not rejected.has_unsupported_claims)):
            return rejected.output
        raise
