"""Load and integrity-verify frozen manuscripts, CLAIMCHECK reference weaknesses, and main-v1 detector outputs."""
from __future__ import annotations

from pathlib import Path

from detector.common import CONDITIONS, load_json, load_jsonl, sha256_file, utc_now, write_json
from detector.schema import audit_evidence_quotes

CONDITION_TO_DIR = {"O": "original", "S": "simplified"}


def _run_is_ok(record):
    return (
        isinstance(record, dict)
        and record.get("error") is None
        and bool((record.get("schema_audit") or {}).get("schema_valid"))
    )


def prepare_evaluation_index(cfg, output_root, root=None):
    """Verify frozen texts, index all main-v1 runs & reference weaknesses, and persist prepared_index.json."""
    root = Path(root) if root is not None else Path.cwd()
    output_root = Path(output_root)
    run_tag = cfg["run_tag"]
    manifest = load_json(root / cfg["manifest_path"])
    papers = manifest["papers"]
    paper_ids = [p["paper_id"] for p in papers]
    paper_id_set = set(paper_ids)

    reviews_by_paper = {}
    for row in load_jsonl(root / cfg["reviews_path"]):
        pid = row.get("paper_id")
        if pid in paper_id_set:
            reviews_by_paper[pid] = row

    missing_reviews = [pid for pid in paper_ids if pid not in reviews_by_paper]
    if missing_reviews:
        raise RuntimeError(f"Missing reviews in {cfg['reviews_path']} for frozen papers: {missing_reviews}")

    paper_records = []
    runs = []
    pairs = []
    total_ref_weaknesses = 0
    total_ok_runs = 0
    total_failed_runs = 0
    total_model_weaknesses = 0
    quote_audit_mismatches = []

    for paper in papers:
        pid = paper["paper_id"]
        orig_path = root / paper["original_path"]
        simp_path = root / paper["simplified_path"]
        if not orig_path.exists() or not simp_path.exists():
            raise FileNotFoundError(f"Missing frozen manuscript for {pid}: {orig_path} / {simp_path}")

        orig_sha = sha256_file(orig_path)
        simp_sha = sha256_file(simp_path)
        if orig_sha != paper["original_sha256"]:
            raise RuntimeError(f"{pid}: Original.md SHA-256 mismatch ({orig_sha} != {paper['original_sha256']})")
        if simp_sha != paper["simplified_sha256"]:
            raise RuntimeError(f"{pid}: Simplified.md SHA-256 mismatch ({simp_sha} != {paper['simplified_sha256']})")

        manuscript_texts = {
            "O": orig_path.read_text(encoding="utf-8"),
            "S": simp_path.read_text(encoding="utf-8"),
        }
        review = reviews_by_paper[pid]
        ref_weaknesses = []
        for idx, rw in enumerate(review.get("weaknesses") or []):
            wid = rw.get("weakness_id") or f"{pid}:ref{idx + 1}"
            agr = rw.get("agreement_validity_1_to_5")
            ref_weaknesses.append(
                {
                    "ref_weakness_id": wid,
                    "span": rw.get("span") or rw.get("span_normalized") or "",
                    "target_claims": rw.get("target_claims") or [],
                    "types": rw.get("types") or {},
                    "confidence_grounding_1_to_5": rw.get("confidence_grounding_1_to_5"),
                    "agreement_validity_1_to_5": agr,
                    "low_agreement_1_to_2": isinstance(agr, (int, float)) and agr <= 2,
                    "subjectivity_1_to_5": rw.get("subjectivity_1_to_5"),
                    "source_annotation_status": rw.get("source_annotation_status"),
                }
            )
        total_ref_weaknesses += len(ref_weaknesses)

        paper_records.append(
            {
                "paper_id": pid,
                "title": paper["title"],
                "original_path": paper["original_path"],
                "original_sha256": orig_sha,
                "simplified_path": paper["simplified_path"],
                "simplified_sha256": simp_sha,
                "five_gram_release_coverage": paper.get("five_gram_release_coverage"),
                "version_overlap_tier": paper.get("version_overlap_tier"),
                "submission_version_status": paper.get("submission_version_status"),
                "paper_version_matches_review": paper.get("paper_version_matches_review"),
                "review_id": review.get("review_id"),
                "review_scope": review.get("review_scope"),
                "ref_weakness_count": len(ref_weaknesses),
                "ref_weaknesses": ref_weaknesses,
            }
        )

        for provider in cfg["detector_providers"]:
            cond_status = {}
            for cond in CONDITIONS:
                variant, det = cond.split("-")
                det_lower = det.lower()
                rel_result_path = f"outputs/{CONDITION_TO_DIR[variant]}/{run_tag}/{provider}/{pid}/{det_lower}_result.json"
                abs_result_path = root / rel_result_path
                if not abs_result_path.exists():
                    cond_status[cond] = {"ok": False, "result_path": rel_result_path, "error": "missing_result_file"}
                    total_failed_runs += 1
                    runs.append(
                        {
                            "run_id": f"{provider}:{pid}:{cond}",
                            "provider": provider,
                            "paper_id": pid,
                            "title": paper["title"],
                            "condition": cond,
                            "variant": variant,
                            "detector": det,
                            "result_path": rel_result_path,
                            "ok": False,
                            "error": "missing_result_file",
                            "weakness_count": 0,
                            "weaknesses": [],
                        }
                    )
                    continue

                rec = load_json(abs_result_path)
                ok = _run_is_ok(rec)
                ws = rec.get("weaknesses") if isinstance(rec.get("weaknesses"), list) else []
                fresh_quote_audit = audit_evidence_quotes(ws, manuscript_texts[variant])
                saved_qa = rec.get("quote_audit")
                if ok and saved_qa and saved_qa.get("counts") != fresh_quote_audit["counts"]:
                    quote_audit_mismatches.append(f"{provider}:{pid}:{cond}")
                qa_by_id = {item["weakness_id"]: item["status"] for item in fresh_quote_audit["items"]}

                if ok:
                    total_ok_runs += 1
                    total_model_weaknesses += len(ws)
                else:
                    total_failed_runs += 1

                cond_status[cond] = {
                    "ok": ok,
                    "result_path": rel_result_path,
                    "error": rec.get("error"),
                    "schema_errors": (rec.get("schema_audit") or {}).get("errors") or [],
                    "weakness_count": len(ws),
                }

                clean_ws = []
                for w in ws:
                    wid = w.get("weakness_id")
                    clean_ws.append(
                        {
                            "weakness_id": wid,
                            "title": w.get("title"),
                            "category": w.get("category"),
                            "severity": w.get("severity"),
                            "target_claim_or_component": w.get("target_claim_or_component"),
                            "issue": w.get("issue"),
                            "evidence_quote": w.get("evidence_quote"),
                            "evidence_section": w.get("evidence_section"),
                            "reasoning": w.get("reasoning"),
                            "quote_audit_status": qa_by_id.get(wid, "not_found"),
                            "source_candidate_id": w.get("source_candidate_id"),
                            "linked_claim_ids": w.get("linked_claim_ids"),
                        }
                    )

                run_entry = {
                    "run_id": f"{provider}:{pid}:{cond}",
                    "provider": provider,
                    "paper_id": pid,
                    "title": paper["title"],
                    "condition": cond,
                    "variant": variant,
                    "detector": det,
                    "result_path": rel_result_path,
                    "result_sha256": sha256_file(abs_result_path),
                    "ok": ok,
                    "error": rec.get("error"),
                    "schema_valid": bool((rec.get("schema_audit") or {}).get("schema_valid")),
                    "schema_errors": (rec.get("schema_audit") or {}).get("errors") or [],
                    "weakness_count": len(clean_ws),
                    "quote_audit_counts": fresh_quote_audit["counts"],
                    "stage_summary": rec.get("stage_summary") if det == "D2" else None,
                    "weaknesses": clean_ws,
                }
                runs.append(run_entry)

            for det in ("D1", "D2"):
                o_cond, s_cond = f"O-{det}", f"S-{det}"
                o_ok = cond_status[o_cond]["ok"]
                s_ok = cond_status[s_cond]["ok"]
                pairs.append(
                    {
                        "pair_id": f"{provider}:{pid}:{det}",
                        "provider": provider,
                        "paper_id": pid,
                        "title": paper["title"],
                        "detector": det,
                        "o_condition": o_cond,
                        "s_condition": s_cond,
                        "complete": o_ok and s_ok,
                        "o_ok": o_ok,
                        "s_ok": s_ok,
                        "o_error": cond_status[o_cond].get("error"),
                        "s_error": cond_status[s_cond].get("error"),
                    }
                )

    if quote_audit_mismatches:
        raise RuntimeError(f"Fresh quote audit diverged from saved detector quote_audit: {quote_audit_mismatches}")

    pair_counts = {}
    for prov in cfg["detector_providers"]:
        pair_counts[prov] = {
            det: sum(1 for pr in pairs if pr["provider"] == prov and pr["detector"] == det and pr["complete"])
            for det in ("D1", "D2")
        }

    index = {
        "schema_version": 1,
        "generated_at": utc_now(),
        "run_tag": run_tag,
        "n_papers": len(paper_records),
        "total_ref_weaknesses": total_ref_weaknesses,
        "total_runs": len(runs),
        "total_ok_runs": total_ok_runs,
        "total_failed_runs": total_failed_runs,
        "total_ok_weaknesses": total_model_weaknesses,
        "complete_pair_counts": pair_counts,
        "papers": paper_records,
        "runs": runs,
        "pairs": pairs,
    }
    write_json(output_root / "prepared_index.json", index)
    return index
