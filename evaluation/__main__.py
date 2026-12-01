"""CLI entrypoint for SyntexReview evaluation pipeline."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from detector.common import load_json

from .adjudication import (
    apply_adjudications,
    export_adjudication_queues,
    export_adjudication_shards,
    merge_and_validate_adjudications,
)
from .match import run_cwc, run_dedup, run_recovery
from .metrics import compute_all_metrics
from .prepare import prepare_evaluation_index
from .provider import EvaluationAPI
from .validity import repair_existing_validity, run_validity


def _load_or_prepare_index(cfg, output_root: Path):
    idx_path = output_root / "prepared_index.json"
    if idx_path.exists():
        return load_json(idx_path)
    return prepare_evaluation_index(cfg, output_root)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m evaluation", description="SyntexReview evaluation pipeline")
    sub = parser.add_subparsers(dest="command", required=True)

    for cmd in (
        "prepare",
        "dedup",
        "recovery",
        "cwc",
        "validity",
        "export-queues",
        "export-shards",
        "merge-adjudications",
        "apply-adjudications",
        "metrics",
    ):
        sp = sub.add_parser(cmd)
        sp.add_argument("--config", default="evaluation/config.json")
        sp.add_argument("--output-root", default=None)
        if cmd in ("dedup", "recovery", "cwc", "validity"):
            sp.add_argument("--papers", nargs="*", default=None)
            sp.add_argument("--retry-failed", action="store_true")
            sp.add_argument("--workers", type=int, default=2 if cmd == "validity" else 3)
        if cmd == "cwc":
            sp.add_argument("--force-pairs", nargs="*", default=None)
        if cmd == "validity":
            sp.add_argument("--repair-existing", action="store_true")
        if cmd == "export-shards":
            sp.add_argument("--only", nargs="*", default=None)
        if cmd == "merge-adjudications":
            sp.add_argument("--kinds", nargs="*", default=None)
        if cmd == "apply-adjudications":
            sp.add_argument("--adjudication-dir", default=None)
            sp.add_argument("--ignore-adjudications", action="store_true")
        if cmd == "metrics":
            sp.add_argument("--output-name", default="metrics_report.json")

    args = parser.parse_args(argv)
    cfg = load_json(args.config)
    output_root = Path(args.output_root) if args.output_root else (Path("outputs/evaluation") / cfg["run_tag"])
    output_root.mkdir(parents=True, exist_ok=True)
    ledger_dir = output_root / "ledger"

    if args.command == "prepare":
        res = prepare_evaluation_index(cfg, output_root)
        print(
            json.dumps(
                {
                    "n_papers": res["n_papers"],
                    "total_ref_weaknesses": res["total_ref_weaknesses"],
                    "total_ok_runs": res["total_ok_runs"],
                    "total_failed_runs": res["total_failed_runs"],
                    "total_ok_weaknesses": res["total_ok_weaknesses"],
                    "complete_pair_counts": res["complete_pair_counts"],
                    "failed_run_ids": [r["run_id"] for r in res["runs"] if not r["ok"]],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return

    index = _load_or_prepare_index(cfg, output_root)

    if args.command == "dedup":
        api = EvaluationAPI(cfg["judges"]["matching"], ledger_dir, cfg["budget_cny"])
        res = run_dedup(cfg, index, output_root, api, paper_ids=args.papers, retry_failed=args.retry_failed, workers=args.workers)
        print(json.dumps({k: v for k, v in res.items() if k != "results"}, ensure_ascii=False, indent=2))
        if res["failed"]:
            print("Failed:", [r for r in res["results"] if r["status"] == "failed"])
    elif args.command == "recovery":
        api = EvaluationAPI(cfg["judges"]["matching"], ledger_dir, cfg["budget_cny"])
        res = run_recovery(cfg, index, output_root, api, paper_ids=args.papers, retry_failed=args.retry_failed, workers=args.workers)
        print(json.dumps({k: v for k, v in res.items() if k != "results"}, ensure_ascii=False, indent=2))
        if res["failed"]:
            print("Failed:", [r for r in res["results"] if r["status"] == "failed"])
    elif args.command == "cwc":
        api = EvaluationAPI(cfg["judges"]["matching"], ledger_dir, cfg["budget_cny"])
        res = run_cwc(
            cfg,
            index,
            output_root,
            api,
            paper_ids=args.papers,
            retry_failed=args.retry_failed,
            workers=args.workers,
            force_pair_ids=args.force_pairs,
        )
        print(json.dumps({k: v for k, v in res.items() if k != "results"}, ensure_ascii=False, indent=2))
        if res["failed"]:
            print("Failed:", [r for r in res["results"] if r["status"] == "failed"])
    elif args.command == "validity":
        if args.repair_existing:
            res = repair_existing_validity(cfg, index, output_root)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return
        api = EvaluationAPI(cfg["judges"]["validity"], ledger_dir, cfg["budget_cny"])
        res = run_validity(cfg, index, output_root, api, paper_ids=args.papers, retry_failed=args.retry_failed, workers=args.workers)
        print(json.dumps({k: v for k, v in res.items() if k != "results"}, ensure_ascii=False, indent=2))
        if res["failed"]:
            print("Failed:", [r for r in res["results"] if r["status"] == "failed"])
    elif args.command == "export-queues":
        res = export_adjudication_queues(cfg, index, output_root)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "export-shards":
        res = export_adjudication_shards(output_root, only=args.only)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "merge-adjudications":
        kinds = tuple(args.kinds) if args.kinds else ("dedup", "recovery", "cwc", "validity")
        res = merge_and_validate_adjudications(output_root, kinds=kinds)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "apply-adjudications":
        res = apply_adjudications(
            cfg,
            index,
            output_root,
            adjudication_dir=args.adjudication_dir,
            ignore_adjudications=args.ignore_adjudications,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
    elif args.command == "metrics":
        res = compute_all_metrics(cfg, index, output_root, output_name=args.output_name)
        print(
            json.dumps(
                {
                    "n_papers": res["n_papers"],
                    "total_ok_runs": res["total_ok_runs"],
                    "total_failed_runs": res["total_failed_runs"],
                    "complete_pair_counts": res["complete_pair_counts"],
                    "aggregates": {
                        prov: {
                            det: {
                                st: {
                                    "n": vals["n_complete_pairs"],
                                    "cwc_strict": vals["cwc_strict"]["mean"],
                                    "cwc_inclusive": vals["cwc_inclusive"]["mean"],
                                    "delta_recovery_strict": vals["deltas_s_minus_o"]["recovery_strict"]["mean"],
                                    "delta_validity_strict": vals["deltas_s_minus_o"]["validity_strict"]["mean"],
                                }
                                for st, vals in det_map.items()
                            }
                            for det, det_map in prov_map.items()
                        }
                        for prov, prov_map in res["aggregates"].items()
                    },
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
