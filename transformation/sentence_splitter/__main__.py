from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from .common import ROOT, config, now, write_json


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Controlled English sentence splitting; drafts require human review")
    ap.add_argument("--config", type=Path, default=ROOT / "config.json")
    commands = ap.add_subparsers(dest="command", required=True)
    download = commands.add_parser("download-models", help="Explicit download, no LLM calls")
    download.add_argument("--resources-dir", type=Path, default=ROOT / "resources")
    prepare = commands.add_parser("prepare", help="Offline Markdown parsing and candidate selection")
    prepare.add_argument("--input", type=Path, required=True)
    prepare.add_argument("--output", type=Path, required=True)
    prepare.add_argument("--resources-dir", type=Path, default=ROOT / "resources")
    run = commands.add_parser("run", help="Paid serial splitter/verification calls, within configured budget")
    run.add_argument("--prepared", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("--resources-dir", type=Path, default=ROOT / "resources")
    select = run.add_mutually_exclusive_group()
    select.add_argument("--limit", type=int, default=10)
    select.add_argument("--all", action="store_true")
    final = commands.add_parser("finalize", help="Apply only valid human ACCEPT decisions")
    final.add_argument("--run", type=Path, required=True)
    final.add_argument("--review", type=Path)
    replay = commands.add_parser("recheck", help="Offline revalidation using exact saved responses; no paid calls")
    replay.add_argument("--source-run", type=Path, required=True)
    replay.add_argument("--output", type=Path, required=True)
    replay.add_argument("--resources-dir", type=Path, default=ROOT / "resources")
    batch = commands.add_parser("day4", help="Process every frozen selected Original with one shared cost ceiling")
    batch.add_argument("--project-root", type=Path, default=ROOT.parents[1])
    batch.add_argument("--papers-csv", type=Path)
    batch.add_argument("--output", type=Path, required=True)
    batch.add_argument("--resources-dir", type=Path, default=ROOT / "resources")
    batch.add_argument("--budget-cny", type=float, default=50.0)
    batch.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    cfg = config(args.config)
    if args.command == "download-models":
        import stanza
        from .nlp import PROCESSORS
        stanza.download("en", model_dir=str(args.resources_dir.resolve()), processors=PROCESSORS, package=None)
        print("Models downloaded; prepare/run will not download implicitly.")
        return
    from .pipeline import finalize, prepare as do_prepare, run as do_run
    if args.command == "finalize":
        result = finalize(args.run, args.review)
    elif args.command == "day4":
        from .nlp import Parser
        from .batch import process_papers
        parser = Parser(args.resources_dir)
        result = process_papers(args.project_root, args.output, cfg, parser, args.budget_cny, args.papers_csv, workers=args.workers)
    else:
        from .nlp import Parser
        parser = Parser(args.resources_dir)
        if args.command == "prepare":
            result = do_prepare(args.input, args.output, cfg, parser)
        elif args.command == "run":
            result = do_run(args.prepared, args.output, cfg, parser, None if args.all else args.limit)
        else:
            from .common import load_json
            from .replay import ReplayAPI
            source_manifest = load_json(args.source_run / "run.json")
            source_prepared = load_json(Path(source_manifest["prepared_dir"]) / "prepared.json")
            count = len(source_manifest["selected_ids"])
            limit = count if count < source_prepared["candidate_count"] else None
            result = do_run(source_manifest["prepared_dir"], args.output, cfg, parser, limit,
                            ReplayAPI(args.source_run, args.output, cfg))
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError) as exc:
        # These are local validation/IO errors; API exception text is never emitted here.
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(2)
