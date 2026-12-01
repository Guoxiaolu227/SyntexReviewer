"""Schema validators and evidence-support derivation rules for evaluation outputs."""
from __future__ import annotations

MATCH_LABELS = ("Equivalent", "Partial Overlap", "Different")
POSITIVE_MATCH_LABELS = ("Equivalent", "Partial Overlap")
MATCH_RANK = {"Different": 0, "Partial Overlap": 1, "Equivalent": 2}

VALIDITY_LABELS = ("Valid", "Partially Valid", "Invalid", "Uncertain")
EVIDENCE_CLAIM_SUPPORTS = ("supports", "insufficient", "contradicted_or_misquoted", "uncertain", "missing_evidence")
QUOTE_FAITHFULNESS = ("faithful", "inaccurate_or_ungrounded", "uncertain", "missing")
ALREADY_ADDRESSED = ("yes", "no", "uncertain")
DERIVED_EVIDENCE_SUPPORT = (
    "exact_quotation",
    "accurate_paraphrase",
    "insufficient",
    "uncertain",
    "missing_evidence",
)


def _nonempty_str(value):
    return isinstance(value, str) and bool(value.strip())


def validate_dedup_payload(payload, ordered_weakness_ids):
    """Validate within-run deduplication JSON, forbidding forward refs, duplicates-of-duplicates, or cycles."""
    errors = []
    expected = list(ordered_weakness_ids)
    pos = {wid: idx for idx, wid in enumerate(expected)}
    items = []
    if not isinstance(payload, dict):
        errors.append("top-level payload is not an object")
    elif not isinstance(payload.get("items"), list):
        errors.append("missing 'items' list")
    else:
        items = payload["items"]

    seen = {}
    dup_map = {}
    for index, item in enumerate(items):
        label = f"item[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{label}: not an object")
            continue
        wid = item.get("weakness_id")
        if not _nonempty_str(wid):
            errors.append(f"{label}: missing or empty 'weakness_id'")
            continue
        if wid not in pos:
            errors.append(f"{label}: unknown weakness_id {wid!r}")
            continue
        if wid in seen:
            errors.append(f"{label}: duplicate weakness_id {wid!r}")
            continue
        seen[wid] = item
        if not _nonempty_str(item.get("rationale")):
            errors.append(f"{label} ({wid}): missing or empty 'rationale'")
        dup_of = item.get("duplicate_of")
        if dup_of is not None and not _nonempty_str(dup_of):
            errors.append(f"{label} ({wid}): duplicate_of must be null or a non-empty string")
        dup_map[wid] = dup_of

    if isinstance(payload, dict) and isinstance(payload.get("items"), list):
        missing = [wid for wid in expected if wid not in seen]
        if missing:
            errors.append(f"missing items: {missing}")

    # Validate chronological canonical invariant: duplicate_of must refer to an earlier item with duplicate_of=None
    for wid, dup_of in dup_map.items():
        if dup_of is None or not _nonempty_str(dup_of):
            continue
        if dup_of == wid:
            errors.append(f"{wid}: cannot be duplicate_of itself")
        elif dup_of not in pos:
            errors.append(f"{wid}: duplicate_of unknown id {dup_of!r}")
        elif pos[dup_of] >= pos[wid]:
            errors.append(f"{wid}: duplicate_of {dup_of!r} must refer to an earlier item")
        elif dup_map.get(dup_of) is not None:
            errors.append(f"{wid}: chained duplicate_of {dup_of!r} (target is itself marked duplicate)")

    canonical_ids = [wid for wid in expected if wid in dup_map and dup_map[wid] is None]
    duplicate_count = sum(1 for wid in expected if wid in dup_map and dup_map[wid] is not None)
    return {
        "schema_valid": not errors,
        "errors": errors,
        "item_count": len(items),
        "canonical_count": len(canonical_ids),
        "duplicate_count": duplicate_count,
    }


def validate_recovery_payload(payload, expected_ref_ids, valid_model_ids):
    """Validate Recovery matching payload against expected reference IDs and model candidate IDs."""
    errors = []
    expected = list(expected_ref_ids)
    expected_set = set(expected)
    valid_model_set = set(valid_model_ids)
    records = []
    if not isinstance(payload, dict):
        errors.append("top-level payload is not an object")
    elif not isinstance(payload.get("reference_matches"), list):
        errors.append("missing 'reference_matches' list")
    else:
        records = payload["reference_matches"]

    seen_refs = set()
    best_counts = {label: 0 for label in MATCH_LABELS}
    for index, rec in enumerate(records):
        label = f"ref_match[{index}]"
        if not isinstance(rec, dict):
            errors.append(f"{label}: not an object")
            continue
        rid = rec.get("ref_weakness_id")
        if not _nonempty_str(rid):
            errors.append(f"{label}: missing or empty 'ref_weakness_id'")
            continue
        if rid not in expected_set:
            errors.append(f"{label}: unknown ref_weakness_id {rid!r}")
            continue
        if rid in seen_refs:
            errors.append(f"{label}: duplicate ref_weakness_id {rid!r}")
            continue
        seen_refs.add(rid)

        best_label = rec.get("best_match_label")
        if best_label not in MATCH_LABELS:
            errors.append(f"{label} ({rid}): invalid best_match_label {best_label!r}")
        else:
            best_counts[best_label] += 1

        if not _nonempty_str(rec.get("summary_rationale")):
            errors.append(f"{label} ({rid}): missing or empty 'summary_rationale'")

        matches = rec.get("matches")
        if not isinstance(matches, list):
            errors.append(f"{label} ({rid}): 'matches' must be a list")
            continue

        seen_model_ids = set()
        strongest_rank = 0
        for m_idx, match in enumerate(matches):
            m_label = f"{label} ({rid}).matches[{m_idx}]"
            if not isinstance(match, dict):
                errors.append(f"{m_label}: not an object")
                continue
            mid = match.get("model_weakness_id")
            if not _nonempty_str(mid) or mid not in valid_model_set:
                errors.append(f"{m_label}: invalid model_weakness_id {mid!r}")
            elif mid in seen_model_ids:
                errors.append(f"{m_label}: duplicate model_weakness_id {mid!r}")
            else:
                seen_model_ids.add(mid)
            lbl = match.get("label")
            if lbl not in POSITIVE_MATCH_LABELS:
                errors.append(f"{m_label}: invalid match label {lbl!r}")
            else:
                strongest_rank = max(strongest_rank, MATCH_RANK[lbl])
            if not _nonempty_str(match.get("rationale")):
                errors.append(f"{m_label}: missing or empty 'rationale'")

        if best_label in MATCH_LABELS:
            expected_rank = MATCH_RANK[best_label]
            if strongest_rank != expected_rank:
                errors.append(
                    f"{label} ({rid}): best_match_label {best_label!r} inconsistent with matches strongest rank {strongest_rank}"
                )
            if best_label == "Different" and matches:
                errors.append(f"{label} ({rid}): best_match_label='Different' requires empty matches list")

    if isinstance(payload, dict) and isinstance(payload.get("reference_matches"), list):
        missing = [rid for rid in expected if rid not in seen_refs]
        if missing:
            errors.append(f"missing ref_weakness_ids: {missing}")

    return {"schema_valid": not errors, "errors": errors, "ref_count": len(seen_refs), "best_label_counts": best_counts}


def validate_cwc_payload(payload, expected_source_ids, valid_target_ids):
    """Validate blinded one-directional CWC matching payload."""
    errors = []
    expected = list(expected_source_ids)
    expected_set = set(expected)
    target_set = set(valid_target_ids)
    records = []
    if not isinstance(payload, dict):
        errors.append("top-level payload is not an object")
    elif not isinstance(payload.get("source_matches"), list):
        errors.append("missing 'source_matches' list")
    else:
        records = payload["source_matches"]

    seen_sources = set()
    edge_counts = {label: 0 for label in POSITIVE_MATCH_LABELS}
    for index, rec in enumerate(records):
        label = f"source_match[{index}]"
        if not isinstance(rec, dict):
            errors.append(f"{label}: not an object")
            continue
        sid = rec.get("source_id")
        if not _nonempty_str(sid):
            errors.append(f"{label}: missing or empty 'source_id'")
            continue
        if sid not in expected_set:
            errors.append(f"{label}: unknown source_id {sid!r}")
            continue
        if sid in seen_sources:
            errors.append(f"{label}: duplicate source_id {sid!r}")
            continue
        seen_sources.add(sid)

        matches = rec.get("matches")
        if not isinstance(matches, list):
            errors.append(f"{label} ({sid}): 'matches' must be a list")
            continue

        seen_targets = set()
        for m_idx, match in enumerate(matches):
            m_label = f"{label} ({sid}).matches[{m_idx}]"
            if not isinstance(match, dict):
                errors.append(f"{m_label}: not an object")
                continue
            tid = match.get("target_id")
            if not _nonempty_str(tid) or tid not in target_set:
                errors.append(f"{m_label}: invalid target_id {tid!r}")
            elif tid in seen_targets:
                errors.append(f"{m_label}: duplicate target_id {tid!r}")
            else:
                seen_targets.add(tid)
            lbl = match.get("label")
            if lbl not in POSITIVE_MATCH_LABELS:
                errors.append(f"{m_label}: invalid match label {lbl!r}")
            else:
                edge_counts[lbl] += 1
            if not _nonempty_str(match.get("rationale")):
                errors.append(f"{m_label}: missing or empty 'rationale'")

        unmatched_reason = rec.get("unmatched_reason")
        if not matches and not _nonempty_str(unmatched_reason):
            errors.append(f"{label} ({sid}): non-empty 'unmatched_reason' required when matches is empty")
        if unmatched_reason is not None and not isinstance(unmatched_reason, str):
            errors.append(f"{label} ({sid}): 'unmatched_reason' must be string or null")

    if isinstance(payload, dict) and isinstance(payload.get("source_matches"), list):
        missing = [sid for sid in expected if sid not in seen_sources]
        if missing:
            errors.append(f"missing source_ids: {missing}")

    return {"schema_valid": not errors, "errors": errors, "source_count": len(seen_sources), "edge_counts": edge_counts}


def validate_validity_payload(payload, expected_weakness_ids):
    """Validate chunked Validity, Evidence Support, Quote Faithfulness, and Already Addressed output."""
    errors = []
    expected = list(expected_weakness_ids)
    expected_set = set(expected)
    items = []
    if not isinstance(payload, dict):
        errors.append("top-level payload is not an object")
    elif not isinstance(payload.get("evaluations"), list):
        errors.append("missing 'evaluations' list")
    else:
        items = payload["evaluations"]

    seen = set()
    validity_counts = {label: 0 for label in VALIDITY_LABELS}
    for index, item in enumerate(items):
        label = f"eval[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{label}: not an object")
            continue
        wid = item.get("weakness_id")
        if not _nonempty_str(wid):
            errors.append(f"{label}: missing or empty 'weakness_id'")
            continue
        if wid not in expected_set:
            errors.append(f"{label}: unknown weakness_id {wid!r}")
            continue
        if wid in seen:
            errors.append(f"{label}: duplicate weakness_id {wid!r}")
            continue
        seen.add(wid)

        val = item.get("validity")
        if val not in VALIDITY_LABELS:
            errors.append(f"{label} ({wid}): invalid validity {val!r}")
        else:
            validity_counts[val] += 1

        ecs = item.get("evidence_claim_support")
        if ecs not in EVIDENCE_CLAIM_SUPPORTS:
            errors.append(f"{label} ({wid}): invalid evidence_claim_support {ecs!r}")

        qf = item.get("quote_faithfulness")
        if qf not in QUOTE_FAITHFULNESS:
            errors.append(f"{label} ({wid}): invalid quote_faithfulness {qf!r}")

        aa = item.get("already_addressed")
        if aa not in ALREADY_ADDRESSED:
            errors.append(f"{label} ({wid}): invalid already_addressed {aa!r}")

        aa_ev = item.get("already_addressed_evidence")
        if aa == "yes" and not _nonempty_str(aa_ev):
            errors.append(f"{label} ({wid}): already_addressed='yes' requires non-empty already_addressed_evidence")
        elif aa_ev is not None and not isinstance(aa_ev, str):
            errors.append(f"{label} ({wid}): already_addressed_evidence must be string or null")

        if not _nonempty_str(item.get("verified_paper_location")):
            errors.append(f"{label} ({wid}): missing or empty 'verified_paper_location'")
        if not _nonempty_str(item.get("rationale")):
            errors.append(f"{label} ({wid}): missing or empty 'rationale'")

    if isinstance(payload, dict) and isinstance(payload.get("evaluations"), list):
        missing = [wid for wid in expected if wid not in seen]
        if missing:
            errors.append(f"missing evaluations: {missing}")

    return {"schema_valid": not errors, "errors": errors, "eval_count": len(seen), "validity_counts": validity_counts}


def normalize_validity_payload(payload):
    """Deterministically normalize recorded minor validity schema deviations without altering meaning.

    Preserves raw values and records explicit audit notes; partial/omitted `already_addressed` values map
    to `'uncertain'` so they are automatically routed for blinded adjudication.
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("evaluations"), list):
        return payload, []

    all_notes = []
    norm_evals = []
    for index, raw_ev in enumerate(payload["evaluations"]):
        if not isinstance(raw_ev, dict):
            norm_evals.append(raw_ev)
            continue
        ev = dict(raw_ev)
        wid = ev.get("weakness_id") or f"idx_{index}"
        item_notes = []

        if not _nonempty_str(ev.get("rationale")):
            for alias in ("rationel", "rationalae", "reasoning"):
                val = ev.get(alias)
                if _nonempty_str(val):
                    ev["rationale"] = val.strip()
                    note = f"{wid}: rationale recovered from alias '{alias}'"
                    item_notes.append(note)
                    all_notes.append(note)
                    break

        aa = ev.get("already_addressed")
        if aa is None or (isinstance(aa, str) and aa.strip().lower().startswith("partial")):
            ev["raw_already_addressed"] = aa
            ev["already_addressed"] = "uncertain"
            if isinstance(aa, str) and len(aa.strip()) > 25 and not _nonempty_str(ev.get("already_addressed_evidence")):
                ev["already_addressed_evidence"] = aa.strip()
            note = f"{wid}: normalized already_addressed={aa!r} -> 'uncertain'"
            item_notes.append(note)
            all_notes.append(note)

        if not _nonempty_str(ev.get("verified_paper_location")) and _nonempty_str(ev.get("rationale")):
            ev["verified_paper_location"] = "unlocated_in_raw_json"
            note = f"{wid}: missing verified_paper_location -> 'unlocated_in_raw_json'"
            item_notes.append(note)
            all_notes.append(note)

        if item_notes:
            existing = list(ev.get("repair_notes") or [])
            ev["repair_notes"] = existing + item_notes
        norm_evals.append(ev)

    if not all_notes:
        return payload, []
    out = dict(payload)
    out["evaluations"] = norm_evals
    return out, all_notes


def derive_evidence_support(quote_audit_status, evidence_claim_support, quote_faithfulness):
    """Derive protocol-compliant 5-way evidence_support status from verbatim quote check + Judge ratings."""
    if quote_audit_status == "missing_quote" or evidence_claim_support == "missing_evidence" or quote_faithfulness == "missing":
        return "missing_evidence"
    if evidence_claim_support == "uncertain" or quote_faithfulness == "uncertain":
        return "uncertain"
    if evidence_claim_support in {"insufficient", "contradicted_or_misquoted"} or quote_faithfulness == "inaccurate_or_ungrounded":
        return "insufficient"
    if evidence_claim_support == "supports" and quote_faithfulness == "faithful":
        if quote_audit_status == "exact":
            return "exact_quotation"
        return "accurate_paraphrase"
    return "uncertain"
