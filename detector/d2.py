"""D2: three-stage structured detector (Stage 1 claim/evidence extraction -> Stage 2 weakness proposal ->
Stage 3 verification/filtering). Every stage runs in an independent context and its full output is persisted
(P1 #7). The final Stage 3 weakness list uses exactly the same schema as D1."""
from __future__ import annotations

import json
from pathlib import Path

from .common import load_json, load_prompt_template, render_user_prompt, sha256_bytes, utc_now, write_json
from .provider import DetectorAPI, token_upper_bound
from .schema import (audit_evidence_quotes, validate_stage1_payload, validate_stage2_payload,
                     validate_stage3_payload)

VARIANTS = {"original": ("original_path", "original_sha256"), "simplified": ("simplified_path", "simplified_sha256")}
STAGES = ("stage1", "stage2", "stage3")
STAGE_FILES = {"stage1": "stage1_extract.json", "stage2": "stage2_propose.json", "stage3": "stage3_verify.json"}


def _stage_record(stage, prompt_sha, record, schema_audit, quote_audit, extra=None):
    out = {"stage": stage, "prompt_sha256": prompt_sha, "created_at": utc_now(),
           "requested_model": record["requested_model"], "response_model": record["response_model"],
           "request_id": record["request_id"], "attempts_used": record["attempt"],
           "finish_reason": record["finish_reason"], "error": record["error"], "error_detail": record.get("error_detail"),
           "http_status": record["http_status"], "parse_mode": record["parse_mode"], "usage": record["usage"],
           "estimated_cost_cny": record["estimated_cost_cny"], "seconds": record["seconds"],
           "schema_audit": schema_audit, "quote_audit": quote_audit, "payload": record["payload"],
           "raw_content": record["raw_content"]}
    out.update(extra or {})
    return out


def _stage_failed(record, schema_audit):
    return record["error"] is not None or record["payload"] is None or not schema_audit["schema_valid"]


def run_d2(paper_id, variant, provider_name, run_tag, config_path="detector/config.json", project_root=".",
           dry_run=False, budget_cny=None, client=None, ledger_dir=None):
    root = Path(project_root).resolve()
    cfg = load_json(root / config_path)
    if provider_name not in cfg["providers"]:
        raise ValueError(f"Unknown provider {provider_name!r}")
    if variant not in VARIANTS:
        raise ValueError(f"Unknown variant {variant!r}")
    provider_cfg = cfg["providers"][provider_name]
    manifest = load_json(root / cfg["manifest_path"])
    entry = next((p for p in manifest["papers"] if p["paper_id"] == paper_id), None)
    if entry is None:
        raise ValueError(f"Paper {paper_id} not in paired-corpus manifest")
    path_key, sha_key = VARIANTS[variant]
    text_bytes = (root / entry[path_key]).read_bytes()
    if sha256_bytes(text_bytes) != entry[sha_key]:
        raise ValueError(f"SHA-256 mismatch for {paper_id} {variant}; refusing to run")
    manuscript = text_bytes.decode("utf-8")
    prompts = {s: load_prompt_template(root / cfg["d2_prompt_paths"][s]) for s in STAGES}
    prices = provider_cfg["prices_cny_per_million"]

    def max_cost(messages):
        return (token_upper_bound(messages) * prices["input_miss"] + provider_cfg["max_tokens"] * prices["output"]) / 1e6

    summary = {"paper_id": paper_id, "variant": variant, "provider": provider_name, "model": provider_cfg["model"],
               "input_file_sha256_verified": True, "input_chars": len(manuscript),
               "prompt_sha256": {s: prompts[s][2] for s in STAGES}, "temperature": provider_cfg["temperature"],
               "extra_body": provider_cfg.get("extra_body")}

    def build(stage, extra=None):
        system, user_template, _ = prompts[stage]
        return [{"role": "system", "content": system},
                {"role": "user", "content": render_user_prompt(user_template, paper_id, entry["title"], manuscript, extra)}]

    if dry_run:
        # Stage 2/3 inputs are not known yet; bound them with the Stage 1/2 maximum output size.
        filler = "x" * provider_cfg["max_tokens"] * 4
        bound = (max_cost(build("stage1")) + max_cost(build("stage2", {"stage1_json": filler}))
                 + max_cost(build("stage3", {"stage2_json": filler})))
        return {"dry_run": True, **summary, "max_cost_upper_bound_cny_3_stages": bound}

    out_root = root / "outputs" / variant / run_tag / provider_name
    paper_dir = out_root / paper_id
    api = DetectorAPI(provider_cfg, ledger_dir or out_root / "ledger",
                      budget_cny if budget_cny is not None else cfg["budget_cny"], client=client)
    meta = {"paper_id": paper_id, "variant": variant, "detector": "D2", "run_tag": run_tag}
    stages, files = {}, {}
    state = {"failed_stage": None, "error": None}

    def finish(final_weaknesses, schema_audit, quote_audit):
        recs = [stages[s] for s in STAGES if s in stages]
        usage = [r["usage"] or {} for r in recs]
        costs = [r["estimated_cost_cny"] for r in recs]
        s1, s2, s3 = (stages.get(s) for s in STAGES)
        s1p = (s1 or {}).get("payload") or {}
        s2p = (s2 or {}).get("payload") or {}
        s3a = (s3 or {}).get("schema_audit") or {}
        stage_summary = {
            "stage1_claim_count": len(s1p.get("claims", [])) if s1 and s1["schema_audit"]["schema_valid"] else None,
            "stage2_candidate_count": len(s2p.get("weaknesses", [])) if s2 and s2["schema_audit"]["schema_valid"] else None,
            "stage3_verdict_counts": s3a.get("verdict_counts"),
            "stage3_final_weakness_count": len(final_weaknesses) if final_weaknesses is not None else None,
            "stage1_quote_exact_rate": ((s1 or {}).get("quote_audit") or {}).get("exact_rate"),
            "stage2_quote_exact_rate": ((s2 or {}).get("quote_audit") or {}).get("exact_rate"),
            "stage3_quote_exact_rate": ((s3 or {}).get("quote_audit") or {}).get("exact_rate"),
            "per_stage": {s: {"usage": stages[s]["usage"], "estimated_cost_cny": stages[s]["estimated_cost_cny"],
                              "seconds": stages[s]["seconds"], "finish_reason": stages[s]["finish_reason"],
                              "error": stages[s]["error"], "schema_valid": stages[s]["schema_audit"]["schema_valid"]}
                          for s in STAGES if s in stages and not stages[s].get("skipped_reason")},
            "total_calls": sum(1 for r in recs if not r.get("skipped_reason")),
            "total_prompt_tokens": sum(u.get("prompt_tokens", 0) or 0 for u in usage),
            "total_completion_tokens": sum(u.get("completion_tokens", 0) or 0 for u in usage),
            "total_estimated_cost_cny": None if any(c is None for c in costs) else sum(costs),
            "total_seconds": sum(r["seconds"] or 0 for r in recs), "stage_files": files}
        result = {"detector": "D2", "run_tag": run_tag, "created_at": utc_now(), **summary,
                  "reported_version_note": provider_cfg.get("reported_version_note"),
                  "requested_model": provider_cfg["model"],
                  "response_models": sorted({r["response_model"] for r in recs if r.get("response_model")}),
                  "error": state["error"], "failed_stage": state["failed_stage"], "schema_audit": schema_audit,
                  "quote_audit": quote_audit, "weaknesses": final_weaknesses, "stage_summary": stage_summary}
        write_json(paper_dir / "d2_result.json", result)
        return result

    def run_stage(stage, messages, validator, id_field):
        record = api.call(messages, meta={**meta, "stage": stage})
        payload = record["payload"]
        schema_audit = validator(payload)
        quotes = None
        if isinstance(payload, dict):
            items = payload.get("claims" if stage == "stage1" else "weaknesses")
            if isinstance(items, list):
                quotes = audit_evidence_quotes(items, manuscript, id_field=id_field)
        rec = _stage_record(stage, prompts[stage][2], record, schema_audit, quotes)
        write_json(paper_dir / STAGE_FILES[stage], rec)
        files[stage] = STAGE_FILES[stage]
        stages[stage] = rec
        return record, schema_audit, rec

    # ---- Stage 1
    record, audit, rec = run_stage("stage1", build("stage1"), validate_stage1_payload, "claim_id")
    if _stage_failed(record, audit):
        state.update(failed_stage="stage1", error=record["error"] or "schema_invalid")
        return finish(None, None, None)
    # ---- Stage 2
    stage1_json = json.dumps(record["payload"], ensure_ascii=False, indent=2)
    record, audit, rec = run_stage("stage2", build("stage2", {"stage1_json": stage1_json}), validate_stage2_payload,
                                   "weakness_id")
    if _stage_failed(record, audit):
        state.update(failed_stage="stage2", error=record["error"] or "schema_invalid")
        return finish(None, None, None)
    candidates = record["payload"]["weaknesses"]
    # ---- Stage 3
    if not candidates:
        skipped = {"stage": "stage3", "skipped_reason": "no_stage2_candidates", "payload": {"verifications": [], "weaknesses": []},
                   "usage": None, "estimated_cost_cny": 0.0, "seconds": 0.0, "finish_reason": None, "error": None,
                   "response_model": None, "schema_audit": {"schema_valid": True, "errors": [], "verdict_counts": {},
                                                            "weakness_count": 0, "category_counts": {}, "severity_counts": {}},
                   "quote_audit": audit_evidence_quotes([], manuscript), "prompt_sha256": prompts["stage3"][2]}
        write_json(paper_dir / STAGE_FILES["stage3"], skipped)
        files["stage3"], stages["stage3"] = STAGE_FILES["stage3"], skipped
        return finish([], skipped["schema_audit"], skipped["quote_audit"])
    stage2_json = json.dumps(record["payload"], ensure_ascii=False, indent=2)
    expected = [w["weakness_id"] for w in candidates]
    record, audit, rec = run_stage("stage3", build("stage3", {"stage2_json": stage2_json}),
                                   lambda p: validate_stage3_payload(p, expected_candidate_ids=expected), "weakness_id")
    if _stage_failed(record, audit):
        state.update(failed_stage="stage3", error=record["error"] or "schema_invalid")
        return finish(None, audit, rec["quote_audit"])
    return finish(record["payload"]["weaknesses"], audit, rec["quote_audit"])
