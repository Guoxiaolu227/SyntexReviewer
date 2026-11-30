from __future__ import annotations

import difflib
import re
from collections import Counter

CHECK_KEYS = {"propositions_facts", "argument_relations", "negation_qualification", "coreference", "grammar"}
NUMBER = re.compile(r"(?<!\w)[+-]?(?:\d+(?:[.,]\d+)*|\.\d+)(?:\s?(?:%|[x×]))?(?!\w)")
# Protected spans are compared in order as well as in multiplicity, never fuzzy matched.
PROTECTED = re.compile(
    r"\$[^$\n]+\$|\\\([^\n]*?\\\)|"
    r"!?\[[^\]\n]*\]\([^\n)]*\)|\[\^[^\]\n]+\]|"
    r"\[(?:\d+[\s,;–—-]*)+\]|"
    r"\([^()\n]*\b(?:19|20)\d{2}[a-z]?[^()\n]*\)|"
    r"<(?:sup|sub)>.*?</(?:sup|sub)>|<[^>\n]+>|`[^`\n]+`|"
    r"\*\*[^*\n]+\*\*|__[^_\n]+__|(?<!\*)\*[^*\n]+\*(?!\*)|(?<!\w)_[^_\n]+_(?!\w)|"
    r"https?://[^\s<>]+|\b[A-Za-z][\w]*(?:[_/-][\w]+)+\b|"
    r"\b[A-Z][A-Z\d-]{1,}\b")
SENSITIVE = re.compile(
    r"\b(?:not|no|never|neither|nor|without|only|all|every|each|any|some|most|few|"
    r"may|might|can|could|must|should|would|will|possibly|probably|approximately|"
    r"if|unless|although|though|whereas|while|because|therefore|however|before|after|"
    r"always|sometimes|typically|generally|at least|at most)\b", re.I)


def protected(text):
    return [m.group(0) for m in PROTECTED.finditer(text)]


def validate_split(payload):
    if not isinstance(payload, dict) or set(payload) != {"decision", "sentences", "logical_relations", "lexical_changes", "reason"}:
        raise ValueError("splitter_schema")
    if not isinstance(payload["decision"], str) or payload["decision"] not in {"KEEP", "SPLIT"} or not isinstance(payload["reason"], str):
        raise ValueError("splitter_schema")
    for field in ("sentences", "logical_relations", "lexical_changes"):
        if not isinstance(payload[field], list) or any(not isinstance(s, str) for s in payload[field]):
            raise ValueError("splitter_schema")
    if payload["decision"] == "KEEP" and payload["sentences"]:
        raise ValueError("keep_has_replacement")
    if payload["decision"] == "SPLIT" and not 2 <= len(payload["sentences"]) <= 3:
        raise ValueError("split_sentence_count")
    return payload


def validate_verification(payload):
    if not isinstance(payload, dict) or set(payload) != {"checks"} or not isinstance(payload["checks"], dict) or set(payload["checks"]) != CHECK_KEYS:
        raise ValueError("verifier_schema")
    for check in payload["checks"].values():
        if not isinstance(check, dict) or set(check) != {"status", "reason"}:
            raise ValueError("verifier_schema")
        if not isinstance(check["status"], str) or check["status"] not in {"PASS", "FAIL", "UNCERTAIN"} or not isinstance(check["reason"], str) or not check["reason"].strip():
            raise ValueError("verifier_schema")
    return payload


def automatic_checks(original, sentences, parser):
    errors, warnings = [], []
    proposed = " ".join(sentences)
    if any(not s.strip() or s != s.strip() or "\n" in s or "\r" in s for s in sentences):
        errors.append("empty_or_multiline_sentence")
    if any(not re.search(r"[.!?][\"'’”)]*$", s) for s in sentences):
        errors.append("missing_sentence_terminator")
    if protected(original) != protected(proposed):
        errors.append("protected_spans_changed_or_reordered")
    if Counter(NUMBER.findall(original)) != Counter(NUMBER.findall(proposed)):
        errors.append("numbers_changed")
    # Block injection / formatting is never a sentence split.
    if re.search(r"(?:^|\n)\s*(?:#{1,6}\s|```|~~~|>|\|)|\$\$|<table\b", proposed, re.I):
        errors.append("block_structure_added")
    if len(proposed) > max(100, len(original) * 1.65):
        errors.append("excessive_expansion")
    try:
        parsed = [parser(s) for s in sentences]
        if any(len(p) != 1 for p in parsed):
            errors.append("not_exactly_one_stanza_sentence_per_item")
        subordinators = {"though", "although", "because", "unless", "whereas", "while", "if", "when", "whenever", "since"}
        for document in parsed:
            for item in document:
                roots = {w["id"] for w in item["words"] if w["head"] == 0}
                if any(w["deprel"] == "mark" and w["head"] in roots and w["text"].lower() in subordinators
                       for w in item["words"]):
                    errors.append("standalone_subordinate_fragment")
        errors = sorted(set(errors))
    except Exception:
        errors.append("proposal_parse_failure")
    old_words = Counter(re.findall(r"[A-Za-z]+(?:['’-][A-Za-z]+)*", original.lower()))
    new_words = Counter(re.findall(r"[A-Za-z]+(?:['’-][A-Za-z]+)*", proposed.lower()))
    removed = list((old_words - new_words).elements())
    added = list((new_words - old_words).elements())
    if removed or added:
        warnings.append("lexical_changes_require_semantic_review")
    old_sensitive = Counter(m.group().lower() for m in SENSITIVE.finditer(original))
    new_sensitive = Counter(m.group().lower() for m in SENSITIVE.finditer(proposed))
    if old_sensitive != new_sensitive:
        warnings.append("logical_or_qualification_markers_changed")
    return {"passed": not errors, "errors": errors, "warnings": warnings,
            "removed_words": removed, "added_words": added,
            "sensitive_before": dict(old_sensitive), "sensitive_after": dict(new_sensitive),
            "diff": "".join(difflib.unified_diff([original + "\n"], [s + "\n" for s in sentences],
                                               fromfile="original", tofile="proposal")),
            "semantic_equivalence": "not_proven_by_automatic_checks"}
