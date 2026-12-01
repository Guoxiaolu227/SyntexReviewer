"""Resumable, randomized-order batch runner for the 2x2 design (O/S x D1/D2) over a paper subset."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from .common import (load_json, load_prompt_template, randomize_paper_conditions, sha256_file, utc_now,
                     write_json)
from .d1 import run_d1
from .d2 import run_d2
from .provider import BudgetStop, FatalAPI

CONDITION_MAP = {"O-D1": ("original", "D1", "d1_result.json"), "S-D1": ("simplified", "D1", "d1_result.json"),
                 "O-D2": ("original", "D2", "d2_result.json"), "S-D2": ("simplified", "D2", "d2_result.json")}
SUBSET_FLAGS = {"day8_pilot_3": "day8_pilot_3", "cross_validation_5": "cross_validation_5"}


def resolve_paper_subset(manifest, subset=None, papers=None):
    all_ids = [p["paper_id"] for p in manifest["papers"]]
    if papers:
        unknown = [p for p in papers if p not in all_ids]
        if unknown:
            raise ValueError(f"Unknown paper ids: {unknown}")
        return sorted(papers)
    if subset in (None, "all_17"):
        return sorted(all_ids)
    if subset in SUBSET_FLAGS:
        return sorted(p["paper_id"] for p in manifest["papers"] if p.get(SUBSET_FLAGS[subset]) is True)
    raise ValueError(f"Unknown subset {subset!r}")


def _run_ok(result):
    return bool(result) and result.get("error") is None and ((result.get("schema_audit") or {}).get("schema_valid") is True)


def summarize_run(paper_id, condition, result_path, result, reused):
    detector = result.get("detector")
    quote_audit = result.get("quote_audit") or {}
    row = {"paper_id": paper_id, "condition": condition, "detector": detector, "path": str(result_path),
           "reused_existing_result": reused, "status": "ok" if _run_ok(result) else "failed",
           "error": result.get("error"), "failed_stage": result.get("failed_stage"),
           "schema_valid": (result.get("schema_audit") or {}).get("schema_valid"),
           "weakness_count": None if result.get("weaknesses") is None else len(result["weaknesses"]),
           "quote_exact_rate": quote_audit.get("exact_rate")}
    if detector == "D2":
        s = result.get("stage_summary") or {}
        row.update(calls=s.get("total_calls"), prompt_tokens=s.get("total_prompt_tokens"),
                   completion_tokens=s.get("total_completion_tokens"), cost_cny=s.get("total_estimated_cost_cny"),
                   seconds=s.get("total_seconds"), claims=s.get("stage1_claim_count"),
                   candidates=s.get("stage2_candidate_count"), verdicts=s.get("stage3_verdict_counts"))
    else:
        usage = result.get("usage") or {}
        row.update(calls=result.get("attempts_used"), prompt_tokens=usage.get("prompt_tokens"),
                   completion_tokens=usage.get("completion_tokens"), cost_cny=result.get("estimated_cost_cny"),
                   seconds=result.get("seconds"), finish_reason=result.get("finish_reason"))
    return row


def _totals(runs):
    costs = [r.get("cost_cny") for r in runs]
    return {"completed": len(runs), "succeeded": sum(r["status"] == "ok" for r in runs),
            "failed": sum(r["status"] != "ok" for r in runs),
            "total_calls": sum(r.get("calls") or 0 for r in runs),
            "total_prompt_tokens": sum(r.get("prompt_tokens") or 0 for r in runs),
            "total_completion_tokens": sum(r.get("completion_tokens") or 0 for r in runs),
            "total_cost_cny": sum(c for c in costs if c is not None),
            "runs_with_unknown_cost": sum(c is None for c in costs),
            "total_retried_runs": sum(1 for r in runs if r.get("retry_count")),
            "total_seconds": sum(r.get("seconds") or 0 for r in runs)}


def run_batch(provider_name, run_tag, subset=None, papers=None, config_path="detector/config.json",
              project_root=".", seed=None, budget_cny=None, dry_run=False, retry_failed=False, client=None,
              progress=print):
    root = Path(project_root).resolve()
    cfg_path = root / config_path
    cfg = load_json(cfg_path)
    if provider_name not in cfg["providers"]:
        raise ValueError(f"Unknown provider {provider_name!r}")
    manifest_path = root / cfg["manifest_path"]
    manifest = load_json(manifest_path)
    paper_ids = resolve_paper_subset(manifest, subset, papers)
    seed = cfg["seed"] if seed is None else seed
    orders = randomize_paper_conditions(paper_ids, seed)
    total = len(paper_ids) * 4
    budget = budget_cny if budget_cny is not None else cfg["budget_cny"]
    plan = [(pid, cond) for pid in paper_ids for cond in orders[pid]]

    if dry_run:
        items, bound = [], 0.0
        for pid, cond in plan:
            variant, detector, _ = CONDITION_MAP[cond]
            fn = run_d1 if detector == "D1" else run_d2
            res = fn(pid, variant, provider_name, run_tag, config_path=config_path, project_root=project_root, dry_run=True)
            cost = res.get("max_cost_upper_bound_cny", res.get("max_cost_upper_bound_cny_3_stages"))
            bound += cost
            items.append({"paper_id": pid, "condition": cond, "max_cost_upper_bound_cny": cost})
        return {"dry_run": True, "provider": provider_name, "seed": seed, "paper_ids": paper_ids,
                "condition_orders": orders, "plan": items, "total_max_cost_upper_bound_cny": bound}

    batch_dir = root / "outputs" / "batches" / run_tag / provider_name
    ledger_dir = batch_dir / "ledger"
    manifest_out = batch_dir / "batch_manifest.json"
    d2_paths = cfg["d2_prompt_paths"]
    state = {"run_tag": run_tag, "provider": provider_name, "model": cfg["providers"][provider_name]["model"],
             "seed": seed, "subset": subset, "paper_ids": paper_ids, "condition_orders": orders,
             "budget_cny": budget, "config_sha256": sha256_file(cfg_path), "manifest_sha256": sha256_file(manifest_path),
             "prompt_sha256": {"d1": load_prompt_template(root / cfg["d1_prompt_path"])[2],
                               **{k: load_prompt_template(root / v)[2] for k, v in d2_paths.items()}},
             "started_at": utc_now(), "updated_at": None, "completed_at": None, "runs": [], "totals": None}
    prior_history = {}
    if manifest_out.exists():  # keep original start time and retry history when resuming
        previous = load_json(manifest_out)
        state["started_at"] = previous.get("started_at", state["started_at"])
        prior_history = {(r["paper_id"], r["condition"]): r.get("retry_history", []) for r in previous.get("runs", [])}

    def save(done=False):
        state["updated_at"] = utc_now()
        state["totals"] = _totals(state["runs"])
        if done:
            state["completed_at"] = state["updated_at"]
        write_json(manifest_out, state)

    try:
        for index, (pid, cond) in enumerate(plan, start=1):
            variant, detector, filename = CONDITION_MAP[cond]
            result_path = root / "outputs" / variant / run_tag / provider_name / pid / filename
            result, reused = None, False
            history = list(prior_history.get((pid, cond), []))
            if result_path.exists():
                existing = load_json(result_path)
                if _run_ok(existing) or not retry_failed:
                    result, reused = existing, True
                else:  # P1 #8: archive the failed attempt (result + stage files) before it is overwritten
                    archive = result_path.parent / "failed_attempts" / f"{detector.lower()}_attempt_{len(history) + 1}"
                    archive.mkdir(parents=True, exist_ok=True)
                    for name in (filename, "stage1_extract.json", "stage2_propose.json", "stage3_verify.json"):
                        if (result_path.parent / name).exists():
                            shutil.copy2(result_path.parent / name, archive / name)
                    old = summarize_run(pid, cond, result_path, existing, False)
                    history.append({"error": old["error"], "failed_stage": old["failed_stage"],
                                    "schema_valid": old["schema_valid"], "cost_cny": old.get("cost_cny"),
                                    "archived_dir": str(archive), "archived_at": utc_now()})
            if result is None:
                fn = run_d1 if detector == "D1" else run_d2
                result = fn(pid, variant, provider_name, run_tag, config_path=config_path, project_root=project_root,
                            budget_cny=budget, client=client, ledger_dir=ledger_dir)
            row = summarize_run(pid, cond, result_path, result, reused)
            row["retry_count"], row["retry_history"] = len(history), history
            state["runs"] = [r for r in state["runs"] if not (r["paper_id"] == pid and r["condition"] == cond)] + [row]
            save()
            rate = row["quote_exact_rate"]
            progress(f"[{index}/{total}] {pid} {cond} {row['status']}{' (reused)' if reused else ''} "
                     f"weak={row['weakness_count']} quote_exact={'n/a' if rate is None else f'{rate:.2f}'} "
                     f"cost={row.get('cost_cny')} sec={None if row.get('seconds') is None else round(row['seconds'], 1)}"
                     + (f" error={row['error']} stage={row['failed_stage']}" if row["status"] != "ok" else ""))
            sys.stdout.flush()
    except (BudgetStop, FatalAPI):
        save()
        raise
    save(done=True)
    return state
