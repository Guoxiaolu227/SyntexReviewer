"""D1: one-shot substantive-weakness detector."""
from __future__ import annotations

from pathlib import Path

from .common import (load_json, load_prompt_template, render_user_prompt, sha256_bytes, sha256_text, utc_now,
                     write_json)
from .provider import DetectorAPI, token_upper_bound
from .schema import audit_evidence_quotes, validate_weaknesses_payload

VARIANTS = {"original": ("original_path", "original_sha256"), "simplified": ("simplified_path", "simplified_sha256")}


def run_d1(paper_id, variant, provider_name, run_tag, config_path="detector/config.json", project_root=".",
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
    system, user_template, prompt_sha = load_prompt_template(root / cfg["d1_prompt_path"])
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": render_user_prompt(user_template, paper_id, entry["title"], manuscript)}]
    prices = provider_cfg["prices_cny_per_million"]
    bound = token_upper_bound(messages)
    max_cost = (bound * prices["input_miss"] + provider_cfg["max_tokens"] * prices["output"]) / 1_000_000
    summary = {"paper_id": paper_id, "variant": variant, "provider": provider_name, "model": provider_cfg["model"],
               "input_file_sha256_verified": True, "prompt_sha256": prompt_sha, "input_chars": len(manuscript),
               "input_token_upper_bound": bound, "max_cost_upper_bound_cny": max_cost,
               "temperature": provider_cfg["temperature"], "extra_body": provider_cfg.get("extra_body")}
    if dry_run:
        return {"dry_run": True, **summary}
    out_root = root / "outputs" / variant / run_tag / provider_name
    api = DetectorAPI(provider_cfg, ledger_dir or out_root / "ledger", budget_cny if budget_cny is not None else cfg["budget_cny"],
                      client=client)
    record = api.call(messages, meta={"paper_id": paper_id, "variant": variant, "detector": "D1", "run_tag": run_tag})
    payload = record["payload"]
    weaknesses = payload.get("weaknesses") if isinstance(payload, dict) else None
    schema_audit = validate_weaknesses_payload(payload)
    quote_audit = audit_evidence_quotes(weaknesses, manuscript) if isinstance(weaknesses, list) else None
    result = {"detector": "D1", "run_tag": run_tag, "created_at": utc_now(), **summary,
              "reported_version_note": provider_cfg.get("reported_version_note"),
              "input_sha256": record["input_sha256"], "requested_model": record["requested_model"],
              "response_model": record["response_model"], "request_id": record["request_id"],
              "attempts_used": record["attempt"], "finish_reason": record["finish_reason"], "error": record["error"], "error_detail": record.get("error_detail"),
              "http_status": record["http_status"], "parse_mode": record["parse_mode"], "usage": record["usage"],
              "estimated_cost_cny": record["estimated_cost_cny"], "seconds": record["seconds"],
              "schema_audit": schema_audit, "quote_audit": quote_audit, "weaknesses": weaknesses,
              "raw_content": record["raw_content"], "prompt_text_sha256": sha256_text(system + "\n" + user_template)}
    write_json(out_root / paper_id / "d1_result.json", result)
    return result
