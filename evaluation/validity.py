"""Chunked, manuscript-grounded Validity, Evidence Support, and Already-Addressed Judge runner."""
from __future__ import annotations

import json
import random
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from detector.common import load_json, load_prompt_template, render_user_prompt, utc_now, write_json

from .match import _archive_failed_file, _is_valid_result
from .schema import derive_evidence_support, normalize_validity_payload, validate_validity_payload


def _trim_weakness_for_validity(w):
    return {
        "weakness_id": w["weakness_id"],
        "title": w.get("title") or "",
        "category": w.get("category") or "",
        "severity": w.get("severity") or "",
        "target_claim_or_component": w.get("target_claim_or_component") or "",
        "issue": w.get("issue") or "",
        "evidence_quote": w.get("evidence_quote") or "",
        "evidence_section": w.get("evidence_section") or "",
        "reasoning": w.get("reasoning") or "",
    }


def _run_validity_for_single_run(
    run,
    manuscript_text,
    chunk_size,
    system_prompt,
    user_template,
    prompt_sha256,
    out_dir: Path,
    api,
    retry_failed=False,
):
    merged_path = out_dir / f"{run['condition']}.json"
    if _is_valid_result(merged_path):
        return {"status": "skipped_existing", "run_id": run["run_id"], "path": str(merged_path)}

    ws = run["weaknesses"]
    chunks = [ws[i : i + chunk_size] for i in range(0, len(ws), chunk_size)] if ws else []
    qa_status_by_id = {w["weakness_id"]: w.get("quote_audit_status", "not_found") for w in ws}

    all_evals = []
    chunk_summaries = []
    chunk_errors = []
    for chunk_idx, chunk in enumerate(chunks, start=1):
        chunk_path = out_dir / f"{run['condition']}_chunk_{chunk_idx}.json"
        if _is_valid_result(chunk_path):
            chunk_data = load_json(chunk_path)
            chunk_summaries.append({"chunk": chunk_idx, "status": "skipped_existing", "path": str(chunk_path)})
            all_evals.extend(chunk_data["payload"]["evaluations"])
            continue
        if chunk_path.exists() and not retry_failed:
            chunk_data = load_json(chunk_path)
            err = chunk_data.get("error") or "prior_chunk_failed"
            chunk_errors.append(f"chunk_{chunk_idx}:{err}")
            chunk_summaries.append({"chunk": chunk_idx, "status": "skipped_failed_present", "error": err})
            continue
        archived = _archive_failed_file(chunk_path) if (chunk_path.exists() and retry_failed) else None

        trimmed = [_trim_weakness_for_validity(w) for w in chunk]
        expected_ids = [w["weakness_id"] for w in chunk]
        user_msg = render_user_prompt(
            user_template,
            run["paper_id"],
            run["title"],
            manuscript_text,
            extra={"weaknesses_json": json.dumps(trimmed, ensure_ascii=False, indent=2)},
        )
        messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_msg}]
        rec = api.call(messages, meta={"task": "validity", "run_id": run["run_id"], "chunk": chunk_idx})
        raw_payload = rec["payload"]
        raw_sa = validate_validity_payload(raw_payload, expected_ids)
        strict_raw_valid = raw_sa["schema_valid"]
        payload = raw_payload
        sa = raw_sa
        repair_notes = []
        if rec["error"] is None and not raw_sa["schema_valid"] and isinstance(raw_payload, dict):
            norm_payload, notes = normalize_validity_payload(raw_payload)
            if notes:
                norm_sa = validate_validity_payload(norm_payload, expected_ids)
                if norm_sa["schema_valid"]:
                    payload = norm_payload
                    sa = norm_sa
                    repair_notes = notes
        err = rec["error"]
        if err is None and not sa["schema_valid"]:
            err = "schema_invalid"

        chunk_record = {
            "task": "validity_chunk",
            "created_at": utc_now(),
            "run_id": run["run_id"],
            "provider": run["provider"],
            "paper_id": run["paper_id"],
            "condition": run["condition"],
            "chunk_index": chunk_idx,
            "chunk_total": len(chunks),
            "weakness_ids": expected_ids,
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
            "strict_raw_schema_valid": strict_raw_valid,
            "repaired_schema_valid": bool(repair_notes) and sa["schema_valid"],
            "repair_notes": repair_notes,
            "schema_audit": sa,
            "payload": payload,
            "raw_content": rec["raw_content"],
            "archived_previous": archived,
        }
        write_json(chunk_path, chunk_record)
        if err is None:
            chunk_summaries.append({"chunk": chunk_idx, "status": "ok", "path": str(chunk_path)})
            all_evals.extend(payload["evaluations"])
        else:
            chunk_errors.append(f"chunk_{chunk_idx}:{err}")
            chunk_summaries.append({"chunk": chunk_idx, "status": "failed", "error": err, "path": str(chunk_path)})

    if merged_path.exists() and retry_failed and not chunk_errors:
        _archive_failed_file(merged_path)

    merged_err = "; ".join(chunk_errors) if chunk_errors else None
    enriched_evals = []
    if merged_err is None:
        by_id = {ev["weakness_id"]: ev for ev in all_evals}
        for w in ws:
            wid = w["weakness_id"]
            ev = dict(by_id[wid])
            qa_stat = qa_status_by_id[wid]
            ev["quote_audit_status"] = qa_stat
            ev["derived_evidence_support"] = derive_evidence_support(
                qa_stat,
                ev["evidence_claim_support"],
                ev["quote_faithfulness"],
            )
            enriched_evals.append(ev)
        merged_schema = validate_validity_payload({"evaluations": enriched_evals}, [w["weakness_id"] for w in ws])
    else:
        merged_schema = {"schema_valid": False, "errors": chunk_errors, "eval_count": len(all_evals)}

    merged_record = {
        "task": "validity",
        "created_at": utc_now(),
        "run_id": run["run_id"],
        "provider": run["provider"],
        "paper_id": run["paper_id"],
        "condition": run["condition"],
        "variant": run["variant"],
        "prompt_sha256": prompt_sha256,
        "chunk_size": chunk_size,
        "chunk_count": len(chunks),
        "chunks": chunk_summaries,
        "error": merged_err,
        "schema_audit": merged_schema,
        "evaluations": enriched_evals,
    }
    write_json(merged_path, merged_record)
    return {
        "status": "ok" if merged_err is None else "failed",
        "run_id": run["run_id"],
        "error": merged_err,
        "path": str(merged_path),
    }


def run_validity(cfg, index, output_root, api, root=None, paper_ids=None, retry_failed=False, workers=2):
    """Run validity/evidence adjudication grouped by (paper_id, variant) to maximize prefix-cache reuse."""
    root = Path(root) if root is not None else Path.cwd()
    output_root = Path(output_root)
    sys_p, user_t, p_sha = load_prompt_template(root / cfg["prompts"]["validity"])
    chunk_size = int(cfg.get("validity_chunk_size", 8))
    papers_by_id = {p["paper_id"]: p for p in index["papers"]}
    target_papers = set(paper_ids) if paper_ids else None

    groups = {}
    for run in index["runs"]:
        if not run["ok"]:
            continue
        if target_papers is not None and run["paper_id"] not in target_papers:
            continue
        groups.setdefault((run["paper_id"], run["variant"]), []).append(run)

    seed = int(cfg.get("seed", 20261127))

    def _run_group(group_key, group_runs):
        pid, variant = group_key
        paper_rec = papers_by_id[pid]
        rel_md = paper_rec["original_path"] if variant == "O" else paper_rec["simplified_path"]
        manuscript_text = (root / rel_md).read_text(encoding="utf-8")
        # Deterministic blinded-order shuffle within shared-manuscript prefix group
        ordered_runs = sorted(group_runs, key=lambda r: r["run_id"])
        rng = random.Random(f"{seed}:{pid}:{variant}")
        rng.shuffle(ordered_runs)
        out_items = []
        for run in ordered_runs:
            out_dir = output_root / "validity" / run["provider"] / pid
            out_dir.mkdir(parents=True, exist_ok=True)
            out_items.append(
                _run_validity_for_single_run(
                    run,
                    manuscript_text,
                    chunk_size,
                    sys_p,
                    user_t,
                    p_sha,
                    out_dir,
                    api,
                    retry_failed=retry_failed,
                )
            )
        return out_items

    total_runs = sum(len(v) for v in groups.values())
    summary = {"task": "validity", "total": total_runs, "ok": 0, "skipped_existing": 0, "failed": 0, "results": []}
    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
        futs = [pool.submit(_run_group, gk, gruns) for gk, gruns in sorted(groups.items())]
        for fut in as_completed(futs):
            for res in fut.result():
                summary["results"].append(res)
                if res["status"] == "ok":
                    summary["ok"] += 1
                elif res["status"] == "skipped_existing":
                    summary["skipped_existing"] += 1
                else:
                    summary["failed"] += 1
    return summary


def repair_existing_validity(cfg, index, output_root, root=None):
    """Apply deterministic audited normalization offline to failed saved validity chunks and re-merge."""
    output_root = Path(output_root)
    chunk_size = int(cfg.get("validity_chunk_size", 8))
    checked = 0
    already_valid = 0
    repaired = 0
    still_failed = []

    for run in index["runs"]:
        if not run["ok"]:
            continue
        checked += 1
        out_dir = output_root / "validity" / run["provider"] / run["paper_id"]
        merged_path = out_dir / f"{run['condition']}.json"
        if _is_valid_result(merged_path):
            already_valid += 1
            continue

        ws = run["weaknesses"]
        chunks = [ws[i : i + chunk_size] for i in range(0, len(ws), chunk_size)] if ws else []
        qa_status_by_id = {w["weakness_id"]: w.get("quote_audit_status", "not_found") for w in ws}

        all_evals = []
        chunk_summaries = []
        chunk_errors = []
        run_repair_notes = []
        strict_all_raw = True
        prompt_sha = None

        for chunk_idx, chunk in enumerate(chunks, start=1):
            chunk_path = out_dir / f"{run['condition']}_chunk_{chunk_idx}.json"
            if not chunk_path.exists():
                chunk_errors.append(f"chunk_{chunk_idx}:missing_chunk_file")
                continue
            cdata = load_json(chunk_path)
            prompt_sha = prompt_sha or cdata.get("prompt_sha256")
            if _is_valid_result(chunk_path):
                all_evals.extend(cdata["payload"]["evaluations"])
                notes = list(cdata.get("repair_notes") or [])
                if notes:
                    strict_all_raw = False
                    run_repair_notes.extend(notes)
                chunk_summaries.append({"chunk": chunk_idx, "status": "ok", "path": str(chunk_path)})
                continue

            strict_all_raw = False
            expected_ids = cdata.get("weakness_ids") or [w["weakness_id"] for w in chunk]
            norm_payload, notes = normalize_validity_payload(cdata.get("payload"))
            new_sa = validate_validity_payload(norm_payload, expected_ids)
            if notes and new_sa["schema_valid"] and cdata.get("error") in (None, "schema_invalid"):
                archived_chunk = _archive_failed_file(chunk_path)
                updated_chunk = dict(cdata)
                updated_chunk["strict_raw_schema_valid"] = False
                updated_chunk["repaired_schema_valid"] = True
                updated_chunk["repair_notes"] = notes
                updated_chunk["schema_audit"] = new_sa
                updated_chunk["payload"] = norm_payload
                updated_chunk["error"] = None
                updated_chunk["repaired_at"] = utc_now()
                updated_chunk["archived_previous"] = archived_chunk
                write_json(chunk_path, updated_chunk)
                all_evals.extend(norm_payload["evaluations"])
                run_repair_notes.extend(notes)
                chunk_summaries.append({"chunk": chunk_idx, "status": "repaired", "path": str(chunk_path)})
            else:
                err = cdata.get("error") or "schema_invalid"
                chunk_errors.append(f"chunk_{chunk_idx}:{err}")
                chunk_summaries.append({"chunk": chunk_idx, "status": "failed", "error": err, "path": str(chunk_path)})

        if chunk_errors:
            still_failed.append({"run_id": run["run_id"], "errors": chunk_errors})
            continue

        archived_merged = _archive_failed_file(merged_path) if merged_path.exists() else None
        by_id = {ev["weakness_id"]: ev for ev in all_evals}
        enriched_evals = []
        for w in ws:
            wid = w["weakness_id"]
            ev = dict(by_id[wid])
            qa_stat = qa_status_by_id[wid]
            ev["quote_audit_status"] = qa_stat
            ev["derived_evidence_support"] = derive_evidence_support(
                qa_stat,
                ev["evidence_claim_support"],
                ev["quote_faithfulness"],
            )
            enriched_evals.append(ev)
        merged_schema = validate_validity_payload({"evaluations": enriched_evals}, [w["weakness_id"] for w in ws])
        merged_record = {
            "task": "validity",
            "created_at": utc_now(),
            "run_id": run["run_id"],
            "provider": run["provider"],
            "paper_id": run["paper_id"],
            "condition": run["condition"],
            "variant": run["variant"],
            "prompt_sha256": prompt_sha,
            "chunk_size": chunk_size,
            "chunk_count": len(chunks),
            "chunks": chunk_summaries,
            "strict_raw_schema_valid": strict_all_raw,
            "repaired_schema_valid": bool(run_repair_notes),
            "repair_notes": run_repair_notes,
            "error": None if merged_schema["schema_valid"] else "schema_invalid",
            "schema_audit": merged_schema,
            "evaluations": enriched_evals,
            "archived_previous": archived_merged,
        }
        write_json(merged_path, merged_record)
        repaired += 1

    return {
        "checked": checked,
        "already_valid": already_valid,
        "repaired": repaired,
        "remaining_failed": len(still_failed),
        "failed_details": still_failed,
    }
