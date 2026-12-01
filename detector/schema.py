"""Shared D1/D2 output schema, parsing and evidence-quote audit."""
from __future__ import annotations

import json
import re

VALID_CATEGORIES = ("claim_evidence_gap", "logical_or_factual_contradiction", "methodology_flaw",
                    "experimental_design_or_evaluation", "novelty_or_related_work",
                    "reproducibility_or_missing_detail", "scope_or_limitation")
VALID_SEVERITIES = ("major", "moderate", "minor")
REQUIRED_WEAKNESS_FIELDS = ("weakness_id", "title", "category", "severity", "target_claim_or_component",
                            "issue", "evidence_quote", "evidence_section", "reasoning")

_FENCE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.S | re.I)


def _repair_split_top_level(text):
    """Deterministic repair for one recorded failure pattern: the model closes the top-level object early and then
    emits the remaining keys as a second object (or after a stray closing brace). Returns the merged dict or None.
    No content is invented or altered; overlapping keys or any other malformation is not repaired."""
    stripped = text.strip()
    try:
        first, end = json.JSONDecoder().raw_decode(stripped)
    except ValueError:
        return None
    rest = stripped[end:].lstrip()
    if not isinstance(first, dict) or not rest:
        return None
    candidate = "{" + rest[1:] if rest.startswith(",") else rest if rest.startswith("{") else None
    if candidate is None:
        return None
    try:
        second = json.loads(candidate)
    except ValueError:
        return None
    if not isinstance(second, dict) or not set(first).isdisjoint(second):
        return None
    return {**first, **second}


def parse_json_content(raw_content):
    """Return (payload, parse_mode). Strict JSON first; then two recorded, deterministic recoveries."""
    if raw_content is None or not str(raw_content).strip():
        return None, "parse_failed"
    try:
        return json.loads(raw_content), "strict_json"
    except (ValueError, TypeError):
        pass
    match = _FENCE.search(raw_content)
    if match:
        try:
            return json.loads(match.group(1)), "fenced_json_recovered"
        except (ValueError, TypeError):
            pass
    repaired = _repair_split_top_level(raw_content)
    if repaired is not None:
        return repaired, "repaired_split_top_level_json"
    return None, "parse_failed"


def validate_weaknesses_payload(payload):
    errors = []
    items = []
    if not isinstance(payload, dict):
        errors.append("top-level payload is not an object")
    elif not isinstance(payload.get("weaknesses"), list):
        errors.append("missing 'weaknesses' list")
    else:
        items = payload["weaknesses"]
    seen = set()
    categories, severities = {}, {}
    for index, item in enumerate(items):
        label = f"item[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{label}: not an object")
            continue
        for field in REQUIRED_WEAKNESS_FIELDS:
            value = item.get(field)
            if not isinstance(value, str) or not value.strip():
                errors.append(f"{label}: missing or empty '{field}'")
        if item.get("category") not in VALID_CATEGORIES:
            errors.append(f"{label}: invalid category {item.get('category')!r}")
        else:
            categories[item["category"]] = categories.get(item["category"], 0) + 1
        if item.get("severity") not in VALID_SEVERITIES:
            errors.append(f"{label}: invalid severity {item.get('severity')!r}")
        else:
            severities[item["severity"]] = severities.get(item["severity"], 0) + 1
        wid = item.get("weakness_id")
        if isinstance(wid, str):
            if wid in seen:
                errors.append(f"{label}: duplicate weakness_id {wid!r}")
            seen.add(wid)
    return {"schema_valid": not errors, "errors": errors, "weakness_count": len(items),
            "category_counts": categories, "severity_counts": severities}


def _collapse(text):
    return re.sub(r"\s+", " ", text).strip()


def audit_evidence_quotes(weaknesses, paper_text, id_field="weakness_id"):
    """Classify each quote: exact (verbatim substring), normalized (whitespace-only differences),
    case_insensitive_normalized (reported separately, never counted as exact) or not_found."""
    collapsed = _collapse(paper_text)
    collapsed_lower = collapsed.lower()
    items, counts = [], {"exact": 0, "normalized_only": 0, "case_insensitive_normalized_only": 0,
                         "not_found": 0, "missing_quote": 0}
    for weakness in weaknesses if isinstance(weaknesses, list) else []:
        quote = weakness.get("evidence_quote") if isinstance(weakness, dict) else None
        wid = weakness.get(id_field) if isinstance(weakness, dict) else None
        if not isinstance(quote, str) or not quote.strip():
            status = "missing_quote"
        elif quote in paper_text:
            status = "exact"
        elif _collapse(quote) in collapsed:
            status = "normalized_only"
        elif _collapse(quote).lower() in collapsed_lower:
            status = "case_insensitive_normalized_only"
        else:
            status = "not_found"
        counts[status] += 1
        items.append({"weakness_id": wid, "status": status})
    total = len(items)
    return {"items": items, "counts": counts, "total": total,
            "exact_rate": counts["exact"] / total if total else None,
            "normalized_or_exact_rate": (counts["exact"] + counts["normalized_only"]) / total if total else None}


# ---------------------------------------------------------------- D2 (structured detector) schemas
VALID_CLAIM_TYPES = ("main_contribution", "empirical_claim", "theoretical_claim", "methodological_claim",
                     "generalization_or_scope")
VALID_VERDICTS = ("keep", "revise", "reject")
STAGE1_CLAIM_FIELDS = ("claim_id", "claim_type", "claim_statement", "section", "evidence_quote",
                       "supporting_evidence_summary", "evidence_gaps_or_assumptions")
STAGE1_SUMMARY_LISTS = ("core_method_components", "benchmarks_and_baselines", "stated_limitations")


def _nonempty_str(value):
    return isinstance(value, str) and bool(value.strip())


def validate_stage1_payload(payload):
    errors, warnings, claims, type_counts = [], [], [], {}
    if not isinstance(payload, dict):
        errors.append("top-level payload is not an object")
    else:
        if not isinstance(payload.get("claims"), list):
            errors.append("missing 'claims' list")
        else:
            claims = payload["claims"]
        summary = payload.get("methodology_and_evaluation_summary")
        if summary is None:
            # Recorded, non-fatal: `claims` is the Stage 2 input; the summary is auxiliary and unused downstream.
            warnings.append("missing 'methodology_and_evaluation_summary' object (non-fatal; claims valid)")
        elif not isinstance(summary, dict):
            errors.append("'methodology_and_evaluation_summary' is not an object")
        else:
            for key in STAGE1_SUMMARY_LISTS:
                value = summary.get(key)
                if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                    errors.append(f"summary.{key} must be a list of strings")
    if isinstance(payload, dict) and isinstance(payload.get("claims"), list) and not claims:
        errors.append("empty 'claims' list")
    seen = set()
    for index, claim in enumerate(claims):
        label = f"claim[{index}]"
        if not isinstance(claim, dict):
            errors.append(f"{label}: not an object")
            continue
        for field in STAGE1_CLAIM_FIELDS:
            if not _nonempty_str(claim.get(field)):
                errors.append(f"{label}: missing or empty '{field}'")
        if claim.get("claim_type") in VALID_CLAIM_TYPES:
            type_counts[claim["claim_type"]] = type_counts.get(claim["claim_type"], 0) + 1
        else:
            errors.append(f"{label}: invalid claim_type {claim.get('claim_type')!r}")
        cid = claim.get("claim_id")
        if isinstance(cid, str):
            if cid in seen:
                errors.append(f"{label}: duplicate claim_id {cid!r}")
            seen.add(cid)
    return {"schema_valid": not errors, "strict_schema_valid": not errors and not warnings, "errors": errors,
            "warnings": warnings, "claim_count": len(claims), "claim_type_counts": type_counts}


def validate_stage2_payload(payload):
    audit = validate_weaknesses_payload(payload)
    items = payload.get("weaknesses") if isinstance(payload, dict) and isinstance(payload.get("weaknesses"), list) else []
    for index, item in enumerate(items):
        if isinstance(item, dict) and "linked_claim_ids" in item:
            links = item["linked_claim_ids"]
            if not isinstance(links, list) or not all(_nonempty_str(v) for v in links):
                audit["errors"].append(f"item[{index}]: linked_claim_ids must be a list of non-empty strings")
    audit["schema_valid"] = not audit["errors"]
    return audit


def validate_stage3_payload(payload, expected_candidate_ids=None):
    errors, verifications, verdict_counts = [], [], {}
    if not isinstance(payload, dict):
        errors.append("top-level payload is not an object")
    elif not isinstance(payload.get("verifications"), list):
        errors.append("missing 'verifications' list")
    else:
        verifications = payload["verifications"]
    seen = set()
    for index, item in enumerate(verifications):
        label = f"verification[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{label}: not an object")
            continue
        if not _nonempty_str(item.get("candidate_id")):
            errors.append(f"{label}: missing candidate_id")
        elif item["candidate_id"] in seen:
            errors.append(f"{label}: duplicate candidate_id {item['candidate_id']!r}")
        else:
            seen.add(item["candidate_id"])
        if item.get("verdict") in VALID_VERDICTS:
            verdict_counts[item["verdict"]] = verdict_counts.get(item["verdict"], 0) + 1
        else:
            errors.append(f"{label}: invalid verdict {item.get('verdict')!r}")
        for flag in ("already_addressed_in_paper", "premise_supported", "substantive_not_style"):
            if not isinstance(item.get(flag), bool):
                errors.append(f"{label}: '{flag}' must be a boolean")
        dup = item.get("duplicate_of")
        if dup is not None and not _nonempty_str(dup):
            errors.append(f"{label}: duplicate_of must be null or a non-empty string")
        if not _nonempty_str(item.get("verification_rationale")):
            errors.append(f"{label}: missing verification_rationale")
    if expected_candidate_ids is not None:
        missing = [c for c in expected_candidate_ids if c not in seen]
        extra = [c for c in seen if c not in set(expected_candidate_ids)]
        if missing:
            errors.append(f"candidates not adjudicated: {missing}")
        if extra:
            errors.append(f"verifications for unknown candidates: {sorted(extra)}")
    weak = validate_weaknesses_payload(payload if isinstance(payload, dict) else {})
    errors.extend(weak["errors"])
    items = payload.get("weaknesses") if isinstance(payload, dict) and isinstance(payload.get("weaknesses"), list) else []
    for index, item in enumerate(items):
        if isinstance(item, dict) and "source_candidate_id" in item and not _nonempty_str(item["source_candidate_id"]):
            errors.append(f"item[{index}]: source_candidate_id must be a non-empty string")
    kept = verdict_counts.get("keep", 0) + verdict_counts.get("revise", 0)
    if verifications and len(items) != kept:
        errors.append(f"weakness count {len(items)} != keep+revise verdicts {kept}")
    return {"schema_valid": not errors, "errors": errors, "verdict_counts": verdict_counts,
            "weakness_count": len(items), "category_counts": weak["category_counts"],
            "severity_counts": weak["severity_counts"]}
