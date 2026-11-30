from __future__ import annotations

import argparse
import json
import sys

from .common import load_json, randomize_paper_conditions
from .d1 import run_d1
from .batch import run_batch
from .d2 import run_d2


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m detector")
    sub = parser.add_subparsers(dest="command", required=True)
    d1 = sub.add_parser("d1", help="Run the one-shot detector on one paper/variant")
    d1.add_argument("--paper", required=True)
    d1.add_argument("--variant", choices=["original", "simplified"], required=True)
    d1.add_argument("--provider", choices=["deepseek", "qwen"], required=True)
    d1.add_argument("--run-tag", required=True)
    d1.add_argument("--dry-run", action="store_true")
    d1.add_argument("--budget-cny", type=float, default=None)
    d1.add_argument("--config", default="detector/config.json")
    d2 = sub.add_parser("d2", help="Run the three-stage structured detector on one paper/variant")
    d2.add_argument("--paper", required=True)
    d2.add_argument("--variant", choices=["original", "simplified"], required=True)
    d2.add_argument("--provider", choices=["deepseek", "qwen"], required=True)
    d2.add_argument("--run-tag", required=True)
    d2.add_argument("--dry-run", action="store_true")
    d2.add_argument("--budget-cny", type=float, default=None)
    d2.add_argument("--config", default="detector/config.json")
    bt = sub.add_parser("batch", help="Run the randomized 4-condition (O/S x D1/D2) batch over a paper subset")
    bt.add_argument("--provider", choices=["deepseek", "qwen"], required=True)
    bt.add_argument("--run-tag", required=True)
    bt.add_argument("--subset", choices=["day8_pilot_3", "cross_validation_5", "all_17"], default=None)
    bt.add_argument("--papers", default=None, help="comma-separated paper ids (overrides --subset)")
    bt.add_argument("--seed", type=int, default=None)
    bt.add_argument("--budget-cny", type=float, default=None)
    bt.add_argument("--dry-run", action="store_true")
    bt.add_argument("--retry-failed", action="store_true")
    bt.add_argument("--config", default="detector/config.json")
    plan = sub.add_parser("plan-order", help="Print the deterministic randomized condition order per paper")
    plan.add_argument("--seed", type=int, default=20261127)
    plan.add_argument("--config", default="detector/config.json")
    args = parser.parse_args(argv)
    if args.command == "plan-order":
        cfg = load_json(args.config)
        manifest = load_json(cfg["manifest_path"])
        order = randomize_paper_conditions([p["paper_id"] for p in manifest["papers"]], args.seed)
        print(json.dumps({"seed": args.seed, "orders": order}, indent=2))
        return 0
    if args.command == "batch":
        papers = [p for p in args.papers.split(",") if p] if args.papers else None
        out = run_batch(args.provider, args.run_tag, subset=args.subset, papers=papers, config_path=args.config,
                        seed=args.seed, budget_cny=args.budget_cny, dry_run=args.dry_run, retry_failed=args.retry_failed)
        if args.dry_run:
            print(json.dumps(out, indent=2))
            return 0
        print(json.dumps(out["totals"], indent=2))
        return 0 if out["totals"]["failed"] == 0 else 2
    if args.command == "d2":
        result = run_d2(args.paper, args.variant, args.provider, args.run_tag, config_path=args.config,
                        dry_run=args.dry_run, budget_cny=args.budget_cny)
        if args.dry_run:
            print(json.dumps(result, indent=2))
            return 0
        s = result["stage_summary"]
        brief = {"paper_id": result["paper_id"], "variant": result["variant"], "provider": result["provider"],
                 "response_models": result["response_models"], "error": result["error"],
                 "failed_stage": result["failed_stage"], "claims": s["stage1_claim_count"],
                 "candidates": s["stage2_candidate_count"], "verdicts": s["stage3_verdict_counts"],
                 "final_weaknesses": s["stage3_final_weakness_count"],
                 "quote_exact_rate": {k: s[f"{k}_quote_exact_rate"] for k in ("stage1", "stage2", "stage3")},
                 "per_stage": {k: {"finish": v["finish_reason"], "schema_valid": v["schema_valid"],
                                   "in": (v["usage"] or {}).get("prompt_tokens"), "out": (v["usage"] or {}).get("completion_tokens"),
                                   "sec": round(v["seconds"], 1), "cny": v["estimated_cost_cny"]}
                               for k, v in s["per_stage"].items()},
                 "total_prompt_tokens": s["total_prompt_tokens"], "total_completion_tokens": s["total_completion_tokens"],
                 "total_cost_cny": s["total_estimated_cost_cny"], "total_seconds": round(s["total_seconds"], 1),
                 "final_schema_valid": (result["schema_audit"] or {}).get("schema_valid")}
        print(json.dumps(brief, indent=2))
        return 0 if result["error"] is None and brief["final_schema_valid"] else 2
    result = run_d1(args.paper, args.variant, args.provider, args.run_tag, config_path=args.config,
                    dry_run=args.dry_run, budget_cny=args.budget_cny)
    if args.dry_run:
        print(json.dumps(result, indent=2))
        return 0
    brief = {k: result[k] for k in ("paper_id", "variant", "provider", "requested_model", "response_model", "finish_reason",
                                    "error", "parse_mode", "usage", "estimated_cost_cny", "seconds", "attempts_used")}
    brief["schema_valid"] = result["schema_audit"]["schema_valid"]
    brief["weakness_count"] = result["schema_audit"]["weakness_count"]
    brief["quote_counts"] = (result["quote_audit"] or {}).get("counts")
    print(json.dumps(brief, indent=2))
    return 0 if result["error"] is None and brief["schema_valid"] else 2


if __name__ == "__main__":
    sys.exit(main())
