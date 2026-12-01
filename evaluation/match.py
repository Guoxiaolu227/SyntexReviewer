"""Resumable LLM semantic-matching runners: within-run dedup, Recovery, and blinded bidirectional CWC."""
from __future__ import annotations

import json
import random
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from detector.common import load_json, load_jsonl, load_prompt_template, render_user_prompt, utc_now, write_json

from .schema import (
    MATCH_RANK,
    POSITIVE_MATCH_LABELS,
    validate_cwc_payload,
    validate_dedup_payload,
    validate_recovery_payload,
)


def _archive_failed_file(path: Path):
    """Archive an existing failed JSON before --retry-failed overwrites it (P1 #8)."""
    if not path.exists():
        return None
    archive_dir = path.parent / "failed_attempts"
    archive_dir.mkdir(parents=True, exist_ok=True)
    idx = 1
    while True:
        dest = archive_dir / f"{path.stem}_attempt_{idx}{path.suffix}"
        if not dest.exists():
            shutil.copy2(path, dest)
            return str(dest)
        idx += 1


def _is_valid_result(path: Path):
    if not path.exists():
        return False
    try:
        data = load_json(path)
    except Exception:
        return False
    return (
        isinstance(data, dict)
        and data.get("error") is None
        and bool((data.get("schema_audit") or {}).get("schema_valid"))
    )


def _trim_weakness_for_matching(w, id_override=None):
    return {
        "weakness_id": id_override if id_override is not None else w["weakness_id"],
        "title": w.get("title") or "",
        "category": w.get("category") or "",
        "severity": w.get("severity") or "",
        "target_claim_or_component": w.get("target_claim_or_component") or "",
        "issue": w.get("issue") or "",
        "evidence_quote": w.get("evidence_quote") or "",
        "evidence_section": w.get("evidence_section") or "",
        "reasoning": w.get("reasoning") or "",
    }


def _dedup_one_run(run, system_prompt, user_template, prompt_sha256, out_path: Path, api, retry_failed=False):
    if _is_valid_result(out_path):
        return {"status": "skipped_existing", "run_id": run["run_id"], "path": str(out_path)}
    if out_path.exists() and not retry_failed:
        return {"status": "skipped_failed_present", "run_id": run["run_id"], "path": str(out_path)}
    archived = _archive_failed_file(out_path) if (out_path.exists() and retry_failed) else None

    ws = run["weaknesses"]
    if len(ws) <= 1:
        items = [
            {"weakness_id": w["weakness_id"], "duplicate_of": None, "rationale": "Single weakness in run; no duplicates possible."}
            for w in ws
        ]
        result = {
            "task": "dedup",
            "created_at": utc_now(),
            "run_id": run["run_id"],
            "provider": run["provider"],
            "paper_id": run["paper_id"],
            "condition": run["condition"],
            "prompt_sha256": prompt_sha256,
            "error": None,
            "schema_audit": validate_dedup_payload({"items": items}, [w["weakness_id"] for w in ws]),
            "payload": {"items": items},
            "attempts_used": 0,
            "usage": None,
            "estimated_cost_cny": 0.0,
            "archived_previous": archived,
        }
        write_json(out_path, result)
        return {"status": "ok", "run_id": run["run_id"], "path": str(out_path)}

    trimmed = [_trim_weakness_for_matching(w) for w in ws]
    ordered_ids = [w["weakness_id"] for w in ws]
    user_msg = render_user_prompt(
        user_template,
        run["paper_id"],
        run["title"],
        "",
        extra={"weaknesses_json": json.dumps(trimmed, ensure_ascii=False, indent=2)},
    )
    messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_msg}]
    rec = api.call(messages, meta={"task": "dedup", "run_id": run["run_id"]})
    payload = rec["payload"]
    schema_audit = validate_dedup_payload(payload, ordered_ids)
    err = rec["error"]
    if err is None and not schema_audit["schema_valid"]:
        err = "schema_invalid"

    result = {
        "task": "dedup",
        "created_at": utc_now(),
        "run_id": run["run_id"],
        "provider": run["provider"],
        "paper_id": run["paper_id"],
        "condition": run["condition"],
        "prompt_sha256": prompt_sha256,
        "requested_model": rec["requested_model"],
        "response_model": rec["response_model"],
        "request_id": rec["request_id"],
        "attempts_used": rec["attempt"],
        "finish_reason": rec["finish_reason"],
        "error": err,
        "error_detail": rec["error_detail"],
        "http_status": rec["http_status"],
        "parse_mode": rec["parse_mode"],
        "temperature": rec["temperature"],
        "reasoning_effort": rec["reasoning_effort"],
        "usage": rec["usage"],
        "reasoning_tokens": rec["reasoning_tokens"],
        "estimated_cost_cny": rec["estimated_cost_cny"],
        "seconds": rec["seconds"],
        "schema_audit": schema_audit,
        "payload": payload,
        "raw_content": rec["raw_content"],
        "archived_previous": archived,
    }
    write_json(out_path, result)
    return {"status": "ok" if err is None else "failed", "run_id": run["run_id"], "error": err, "path": str(out_path)}


def run_dedup(cfg, index, output_root, api, root=None, paper_ids=None, retry_failed=False, workers=3):
    root = Path(root) if root is not None else Path.cwd()
    output_root = Path(output_root)
    sys_p, user_t, p_sha = load_prompt_template(root / cfg["prompts"]["dedup"])
    target_papers = set(paper_ids) if paper_ids else None
    tasks = [
        r for r in index["runs"]
        if r["ok"] and (target_papers is None or r["paper_id"] in target_papers)
    ]
    summary = {"task": "dedup", "total": len(tasks), "ok": 0, "skipped_existing": 0, "failed": 0, "results": []}
    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
        futs = [
            pool.submit(
                _dedup_one_run,
                run,
                sys_p,
                user_t,
                p_sha,
                output_root / "dedup" / run["provider"] / run["paper_id"] / f"{run['condition']}.json",
                api,
                retry_failed,
            )
            for run in tasks
        ]
        for fut in as_completed(futs):
            res = fut.result()
            summary["results"].append(res)
            if res["status"] == "ok":
                summary["ok"] += 1
            elif res["status"] == "skipped_existing":
                summary["skipped_existing"] += 1
            else:
                summary["failed"] += 1
    return summary


def _recovery_one_run(run, paper_rec, dedup_path: Path, system_prompt, user_template, prompt_sha256, out_path: Path, api, retry_failed=False):
    if _is_valid_result(out_path):
        return {"status": "skipped_existing", "run_id": run["run_id"], "path": str(out_path)}
    if out_path.exists() and not retry_failed:
        return {"status": "skipped_failed_present", "run_id": run["run_id"], "path": str(out_path)}
    archived = _archive_failed_file(out_path) if (out_path.exists() and retry_failed) else None

    dup_lookup = {}
    if dedup_path.exists():
        dd = load_json(dedup_path)
        if _is_valid_result(dedup_path):
            for it in (dd.get("payload") or {}).get("items") or []:
                dup_lookup[it["weakness_id"]] = it.get("duplicate_of")

    ref_ws = [
        {
            "ref_weakness_id": rw["ref_weakness_id"],
            "span": rw["span"],
            "target_claims": rw.get("target_claims") or [],
            "types": rw.get("types") or {},
        }
        for rw in paper_rec["ref_weaknesses"]
    ]
    model_ws = [_trim_weakness_for_matching(w) for w in run["weaknesses"]]
    expected_ref_ids = [rw["ref_weakness_id"] for rw in ref_ws]
    valid_model_ids = [w["weakness_id"] for w in model_ws]

    user_msg = render_user_prompt(
        user_template,
        run["paper_id"],
        run["title"],
        "",
        extra={
            "reference_weaknesses_json": json.dumps(ref_ws, ensure_ascii=False, indent=2),
            "model_weaknesses_json": json.dumps(model_ws, ensure_ascii=False, indent=2),
        },
    )
    messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_msg}]
    rec = api.call(messages, meta={"task": "recovery", "run_id": run["run_id"]})
    payload = rec["payload"]
    schema_audit = validate_recovery_payload(payload, expected_ref_ids, valid_model_ids)
    err = rec["error"]
    if err is None and not schema_audit["schema_valid"]:
        err = "schema_invalid"

    # Annotate matched weakness duplicate status without mutating raw LLM payload
    matched_duplicate_flags = {}
    if isinstance(payload, dict) and isinstance(payload.get("reference_matches"), list):
        for rm in payload["reference_matches"]:
            if not isinstance(rm, dict):
                continue
            rid = rm.get("ref_weakness_id")
            if rid:
                matched_duplicate_flags[rid] = [
                    {
                        "model_weakness_id": m.get("model_weakness_id"),
                        "duplicate_of": dup_lookup.get(m.get("model_weakness_id")),
                    }
                    for m in (rm.get("matches") or [])
                    if isinstance(m, dict)
                ]

    result = {
        "task": "recovery",
        "created_at": utc_now(),
        "run_id": run["run_id"],
        "provider": run["provider"],
        "paper_id": run["paper_id"],
        "condition": run["condition"],
        "prompt_sha256": prompt_sha256,
        "requested_model": rec["requested_model"],
        "response_model": rec["response_model"],
        "request_id": rec["request_id"],
        "attempts_used": rec["attempt"],
        "finish_reason": rec["finish_reason"],
        "error": err,
        "error_detail": rec["error_detail"],
        "http_status": rec["http_status"],
        "parse_mode": rec["parse_mode"],
        "temperature": rec["temperature"],
        "reasoning_effort": rec["reasoning_effort"],
        "usage": rec["usage"],
        "reasoning_tokens": rec["reasoning_tokens"],
        "estimated_cost_cny": rec["estimated_cost_cny"],
        "seconds": rec["seconds"],
        "schema_audit": schema_audit,
        "matched_duplicate_flags": matched_duplicate_flags,
        "payload": payload,
        "raw_content": rec["raw_content"],
        "archived_previous": archived,
    }
    write_json(out_path, result)
    return {"status": "ok" if err is None else "failed", "run_id": run["run_id"], "error": err, "path": str(out_path)}


def run_recovery(cfg, index, output_root, api, root=None, paper_ids=None, retry_failed=False, workers=3):
    root = Path(root) if root is not None else Path.cwd()
    output_root = Path(output_root)
    sys_p, user_t, p_sha = load_prompt_template(root / cfg["prompts"]["recovery"])
    papers_by_id = {p["paper_id"]: p for p in index["papers"]}
    target_papers = set(paper_ids) if paper_ids else None
    tasks = [
        r for r in index["runs"]
        if r["ok"] and (target_papers is None or r["paper_id"] in target_papers)
    ]
    summary = {"task": "recovery", "total": len(tasks), "ok": 0, "skipped_existing": 0, "failed": 0, "results": []}
    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
        futs = [
            pool.submit(
                _recovery_one_run,
                run,
                papers_by_id[run["paper_id"]],
                output_root / "dedup" / run["provider"] / run["paper_id"] / f"{run['condition']}.json",
                sys_p,
                user_t,
                p_sha,
                output_root / "recovery" / run["provider"] / run["paper_id"] / f"{run['condition']}.json",
                api,
                retry_failed,
            )
            for run in tasks
        ]
        for fut in as_completed(futs):
            res = fut.result()
            summary["results"].append(res)
            if res["status"] == "ok":
                summary["ok"] += 1
            elif res["status"] == "skipped_existing":
                summary["skipped_existing"] += 1
            else:
                summary["failed"] += 1
    return summary


def _canonical_weaknesses_for_run(run, dedup_path: Path, dedup_adj_map=None):
    if not _is_valid_result(dedup_path):
        raise RuntimeError(f"Missing valid dedup output required for CWC: {dedup_path}")
    dd = load_json(dedup_path)
    dup_map = {it["weakness_id"]: it.get("duplicate_of") for it in dd["payload"]["items"]}
    if dedup_adj_map:
        for wid in list(dup_map):
            q_id = f"dedup:{run['run_id']}:{wid}"
            if q_id in dedup_adj_map:
                dup_map[wid] = dedup_adj_map[q_id].get("final_duplicate_of")
    canonical = [w for w in run["weaknesses"] if dup_map.get(w["weakness_id"]) is None]
    duplicates = [w["weakness_id"] for w in run["weaknesses"] if dup_map.get(w["weakness_id"]) is not None]
    return canonical, duplicates


def _reconcile_cwc_passes(
    o_canonical_ids,
    s_canonical_ids,
    forward_payload,
    backward_payload,
    fwd_src_map,
    fwd_tgt_map,
    bwd_src_map,
    bwd_tgt_map,
):
    """Map blinded O->S and S->O passes back to (o_wid, s_wid) pairs and flag disagreements/partials."""
    fwd_edges = {}
    for rec in forward_payload["source_matches"]:
        o_wid = fwd_src_map[rec["source_id"]]
        for m in rec["matches"]:
            s_wid = fwd_tgt_map[m["target_id"]]
            fwd_edges[(o_wid, s_wid)] = {"label": m["label"], "rationale": m["rationale"]}

    bwd_edges = {}
    for rec in backward_payload["source_matches"]:
        s_wid = bwd_src_map[rec["source_id"]]
        for m in rec["matches"]:
            o_wid = bwd_tgt_map[m["target_id"]]
            bwd_edges[(o_wid, s_wid)] = {"label": m["label"], "rationale": m["rationale"]}

    all_keys = sorted(set(fwd_edges) | set(bwd_edges))
    pair_records = []
    agree_count = 0
    for o_wid, s_wid in all_keys:
        f_info = fwd_edges.get((o_wid, s_wid))
        b_info = bwd_edges.get((o_wid, s_wid))
        f_lbl = f_info["label"] if f_info else "Different"
        b_lbl = b_info["label"] if b_info else "Different"
        agree = f_lbl == b_lbl
        if agree:
            agree_count += 1
        needs_adj = (not agree) or (f_lbl == "Partial Overlap") or (b_lbl == "Partial Overlap")
        provisional = f_lbl if agree else "Ambiguous"
        pair_records.append(
            {
                "o_weakness_id": o_wid,
                "s_weakness_id": s_wid,
                "forward_label": f_lbl,
                "forward_rationale": f_info["rationale"] if f_info else None,
                "backward_label": b_lbl,
                "backward_rationale": b_info["rationale"] if b_info else None,
                "directional_agree": agree,
                "provisional_label": provisional,
                "needs_adjudication": needs_adj,
            }
        )

    # Flag degree > 1 nodes on positive edges for review
    o_deg = {oid: 0 for oid in o_canonical_ids}
    s_deg = {sid: 0 for sid in s_canonical_ids}
    for pr in pair_records:
        o_deg[pr["o_weakness_id"]] += 1
        s_deg[pr["s_weakness_id"]] += 1
    for pr in pair_records:
        pr["multi_edge_node"] = o_deg[pr["o_weakness_id"]] > 1 or s_deg[pr["s_weakness_id"]] > 1
        if pr["multi_edge_node"]:
            pr["needs_adjudication"] = True

    total_pairs_possible = len(o_canonical_ids) * len(s_canonical_ids)
    non_diff = len(all_keys)
    full_agree = (total_pairs_possible - non_diff) + agree_count
    return pair_records, {
        "total_cartesian_pairs": total_pairs_possible,
        "positive_union_pairs": non_diff,
        "positive_agree_pairs": agree_count,
        "full_matrix_directional_agreement": full_agree / total_pairs_possible if total_pairs_possible else 1.0,
        "positive_union_directional_agreement": agree_count / non_diff if non_diff else 1.0,
        "adjudication_flagged_pairs": sum(1 for pr in pair_records if pr["needs_adjudication"]),
    }


def _cwc_one_pair(
    pair_rec,
    run_lookup,
    dedup_dir: Path,
    system_prompt,
    user_template,
    prompt_sha256,
    out_path: Path,
    api,
    retry_failed=False,
    dedup_adj_map=None,
    force=False,
):
    if _is_valid_result(out_path) and not force:
        return {"status": "skipped_existing", "pair_id": pair_rec["pair_id"], "path": str(out_path)}
    if out_path.exists() and not retry_failed and not force:
        return {"status": "skipped_failed_present", "pair_id": pair_rec["pair_id"], "path": str(out_path)}
    archived = _archive_failed_file(out_path) if (out_path.exists() and (retry_failed or force)) else None

    o_run = run_lookup[(pair_rec["provider"], pair_rec["paper_id"], pair_rec["o_condition"])]
    s_run = run_lookup[(pair_rec["provider"], pair_rec["paper_id"], pair_rec["s_condition"])]
    o_canon, o_dups = _canonical_weaknesses_for_run(
        o_run, dedup_dir / pair_rec["provider"] / pair_rec["paper_id"] / f"{pair_rec['o_condition']}.json", dedup_adj_map
    )
    s_canon, s_dups = _canonical_weaknesses_for_run(
        s_run, dedup_dir / pair_rec["provider"] / pair_rec["paper_id"] / f"{pair_rec['s_condition']}.json", dedup_adj_map
    )
    o_ids = [w["weakness_id"] for w in o_canon]
    s_ids = [w["weakness_id"] for w in s_canon]

    if not o_ids or not s_ids:
        result = {
            "task": "cwc",
            "created_at": utc_now(),
            "pair_id": pair_rec["pair_id"],
            "provider": pair_rec["provider"],
            "paper_id": pair_rec["paper_id"],
            "detector": pair_rec["detector"],
            "prompt_sha256": prompt_sha256,
            "o_canonical_ids": o_ids,
            "s_canonical_ids": s_ids,
            "o_duplicate_ids": o_dups,
            "s_duplicate_ids": s_dups,
            "empty_edge_case": "both_empty" if (not o_ids and not s_ids) else "one_empty",
            "error": None,
            "schema_audit": {"schema_valid": True, "errors": []},
            "reconciled_pairs": [],
            "symmetry_summary": {
                "total_cartesian_pairs": 0,
                "positive_union_pairs": 0,
                "positive_agree_pairs": 0,
                "full_matrix_directional_agreement": 1.0,
                "positive_union_directional_agreement": 1.0,
                "adjudication_flagged_pairs": 0,
            },
            "archived_previous": archived,
        }
        write_json(out_path, result)
        return {"status": "ok", "pair_id": pair_rec["pair_id"], "path": str(out_path)}

    # Blinded ID mappings: A always = Review A (source), B always = Review B (target)
    o_blind_a = {f"A{i+1}": w["weakness_id"] for i, w in enumerate(o_canon)}
    s_blind_b = {f"B{i+1}": w["weakness_id"] for i, w in enumerate(s_canon)}
    s_blind_a = {f"A{i+1}": w["weakness_id"] for i, w in enumerate(s_canon)}
    o_blind_b = {f"B{i+1}": w["weakness_id"] for i, w in enumerate(o_canon)}

    pass_specs = [
        ("o_to_s", o_canon, s_canon, o_blind_a, s_blind_b),
        ("s_to_o", s_canon, o_canon, s_blind_a, o_blind_b),
    ]
    passes = {}
    errors = []
    for direction, src_list, tgt_list, src_map, tgt_map in pass_specs:
        src_trimmed = [_trim_weakness_for_matching(w, id_override=f"A{i+1}") for i, w in enumerate(src_list)]
        tgt_trimmed = [_trim_weakness_for_matching(w, id_override=f"B{i+1}") for i, w in enumerate(tgt_list)]
        user_msg = render_user_prompt(
            user_template,
            pair_rec["paper_id"],
            pair_rec["title"],
            "",
            extra={
                "review_a_json": json.dumps(src_trimmed, ensure_ascii=False, indent=2),
                "review_b_json": json.dumps(tgt_trimmed, ensure_ascii=False, indent=2),
            },
        )
        messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_msg}]
        rec = api.call(messages, meta={"task": "cwc", "pair_id": pair_rec["pair_id"], "direction": direction})
        payload = rec["payload"]
        sa = validate_cwc_payload(payload, list(src_map.keys()), list(tgt_map.keys()))
        err = rec["error"]
        if err is None and not sa["schema_valid"]:
            err = "schema_invalid"
        if err is not None:
            errors.append(f"{direction}:{err}")
        passes[direction] = {
            "requested_model": rec["requested_model"],
            "response_model": rec["response_model"],
            "request_id": rec["request_id"],
            "attempts_used": rec["attempt"],
            "finish_reason": rec["finish_reason"],
            "error": err,
            "error_detail": rec["error_detail"],
            "http_status": rec["http_status"],
            "parse_mode": rec["parse_mode"],
            "temperature": rec["temperature"],
            "reasoning_effort": rec["reasoning_effort"],
            "usage": rec["usage"],
            "reasoning_tokens": rec["reasoning_tokens"],
            "estimated_cost_cny": rec["estimated_cost_cny"],
            "seconds": rec["seconds"],
            "schema_audit": sa,
            "source_blind_to_real": src_map,
            "target_blind_to_real": tgt_map,
            "payload": payload,
            "raw_content": rec["raw_content"],
        }

    overall_err = "; ".join(errors) if errors else None
    reconciled_pairs = []
    sym_summary = None
    if overall_err is None:
        reconciled_pairs, sym_summary = _reconcile_cwc_passes(
            o_ids,
            s_ids,
            passes["o_to_s"]["payload"],
            passes["s_to_o"]["payload"],
            o_blind_a,
            s_blind_b,
            s_blind_a,
            o_blind_b,
        )

    result = {
        "task": "cwc",
        "created_at": utc_now(),
        "pair_id": pair_rec["pair_id"],
        "provider": pair_rec["provider"],
        "paper_id": pair_rec["paper_id"],
        "detector": pair_rec["detector"],
        "prompt_sha256": prompt_sha256,
        "o_canonical_ids": o_ids,
        "s_canonical_ids": s_ids,
        "o_duplicate_ids": o_dups,
        "s_duplicate_ids": s_dups,
        "empty_edge_case": None,
        "error": overall_err,
        "schema_audit": {"schema_valid": overall_err is None, "errors": errors},
        "passes": passes,
        "reconciled_pairs": reconciled_pairs,
        "symmetry_summary": sym_summary,
        "archived_previous": archived,
    }
    write_json(out_path, result)
    return {"status": "ok" if overall_err is None else "failed", "pair_id": pair_rec["pair_id"], "error": overall_err, "path": str(out_path)}


def run_cwc(cfg, index, output_root, api, root=None, paper_ids=None, retry_failed=False, workers=3, force_pair_ids=None):
    root = Path(root) if root is not None else Path.cwd()
    output_root = Path(output_root)
    sys_p, user_t, p_sha = load_prompt_template(root / cfg["prompts"]["cwc"])
    run_lookup = {(r["provider"], r["paper_id"], r["condition"]): r for r in index["runs"]}
    target_papers = set(paper_ids) if paper_ids else None
    force_set = set(force_pair_ids) if force_pair_ids else set()
    dedup_adj_path = output_root / "adjudication" / "dedup_adjudications.jsonl"
    dedup_adj_map = (
        {row["queue_id"]: row for row in load_jsonl(dedup_adj_path) if "queue_id" in row}
        if dedup_adj_path.exists()
        else None
    )
    tasks = [
        pr for pr in index["pairs"]
        if pr["complete"]
        and (target_papers is None or pr["paper_id"] in target_papers)
        and (not force_set or pr["pair_id"] in force_set)
    ]
    summary = {"task": "cwc", "total": len(tasks), "ok": 0, "skipped_existing": 0, "failed": 0, "results": []}
    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
        futs = [
            pool.submit(
                _cwc_one_pair,
                pr,
                run_lookup,
                output_root / "dedup",
                sys_p,
                user_t,
                p_sha,
                output_root / "cwc" / pr["provider"] / pr["paper_id"] / f"{pr['detector']}.json",
                api,
                retry_failed,
                dedup_adj_map,
                pr["pair_id"] in force_set,
            )
            for pr in tasks
        ]
        for fut in as_completed(futs):
            res = fut.result()
            summary["results"].append(res)
            if res["status"] == "ok":
                summary["ok"] += 1
            elif res["status"] == "skipped_existing":
                summary["skipped_existing"] += 1
            else:
                summary["failed"] += 1
    return summary
