"""Seeded frozen-paper batch with per-paper checkpoints and one concurrent shared budget."""
from __future__ import annotations

import csv
import json
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from . import __version__
from .common import ROOT, digest, fingerprint, jsonl, load_json, now, write_json
from .pipeline import prepare, run
from .provider import API


def process_papers(project_root, output, cfg, parser, budget_cny=50.0, papers_csv=None, api=None, workers=4):
    project_root, output = Path(project_root).resolve(), Path(output).resolve()
    if not 0 < budget_cny <= 50:
        raise ValueError("Day 4 shared cost ceiling must be between 0 and 50 CNY")
    if not isinstance(workers, int) or not 1 <= workers <= 8:
        raise ValueError("workers must be between 1 and 8")
    cfg = {**cfg, "budget_cny": float(budget_cny)}
    source_csv = Path(papers_csv) if papers_csv else project_root / "data/metadata/papers.csv"
    with source_csv.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    selected_path = project_root / "data/metadata/selected_paper_ids.json"
    selected = set(load_json(selected_path)["selected_paper_ids"]) if selected_path.exists() else {r["paper_id"] for r in rows}
    rows = [r for r in rows if r["paper_id"] in selected]
    if len({r["paper_id"] for r in rows}) != len(rows):
        raise ValueError("papers.csv contains duplicate selected paper IDs")
    output.mkdir(parents=True, exist_ok=True)
    accounting = output / "shared_accounting"
    accounting.mkdir(exist_ok=True)
    batch_api = api or API(cfg, accounting)
    if batch_api.cfg["budget_cny"] != budget_cny:
        batch_api.cfg = cfg
    price_file = accounting / "pricing_snapshot.json"
    if not price_file.exists():
        from .pricing import capture_prices
        capture_prices(cfg, price_file)
    batch_manifest_path = output / "batch.json"
    identity = {"schema_version": 1, "module_version": __version__, "workers": workers,
        "selected_ids": [r["paper_id"] for r in rows], "authorized_budget_cny": budget_cny,
        "config": cfg, "papers_csv_sha256": digest(source_csv.read_bytes()),
        "selected_ids_sha256": digest(selected_path.read_bytes()) if selected_path.exists() else None,
        "source_policy": "only papers.csv rows with frozen Original file and exact recorded markdown SHA-256",
        "accounting_dir": str(accounting),
        "execution_policy": "bounded parallelism across papers; serial calls within each paper; shared atomic budget ledger"}
    batch_fingerprint = fingerprint(identity)
    migrated_batch_from = None
    if batch_manifest_path.exists():
        old = load_json(batch_manifest_path)
        old_identity = {k: v for k, v in old.items() if k not in {"batch_fingerprint", "status", "updated_at", "summary"}}
        old_identity.pop("created_at", None)
        if old["batch_fingerprint"] != batch_fingerprint:
            # Resume a v1 serial batch safely under the identical selection/config/accounting. Only worker policy differs.
            legacy = {k: v for k, v in identity.items() if k != "workers"}
            legacy["execution_policy"] = "serial shared budget ledger"
            old_legacy = {k: v for k, v in old_identity.items() if k not in {"workers", "execution_policy"}}
            if fingerprint(old_legacy) != fingerprint({k: v for k, v in legacy.items() if k != "execution_policy"}):
                raise ValueError("Batch configuration/selection changed; use a new output directory")
            migrated_batch_from = old["batch_fingerprint"]
            old.update(identity)
            old["batch_fingerprint"] = batch_fingerprint
            old["resume_migration"] = {"from_batch_fingerprint": migrated_batch_from,
                                        "from_policy": "serial", "to_policy": "bounded-parallel-papers",
                                        "note": "Existing sentence audits/responses and shared ledger reused; no completed call repeated"}
            write_json(batch_manifest_path, old)
    else:
        if any(p.name != "shared_accounting" for p in output.iterdir()):
            raise ValueError("New Day 4 output directory must be empty")
        write_json(batch_manifest_path, {**identity, "batch_fingerprint": batch_fingerprint, "created_at": now(), "status": "running"})

    migration = load_json(batch_manifest_path).get("resume_migration", {})
    migrated_batch_from = migrated_batch_from or migration.get("from_batch_fingerprint")
    existing = {}
    paper_report = output / "papers.json"
    if paper_report.exists():
        old_report = load_json(paper_report)
        if old_report.get("batch_fingerprint") in {batch_fingerprint, migrated_batch_from}:
            existing = {item["paper_id"]: item for item in old_report.get("papers", [])}
    outcomes = []
    eligible = []
    # Freeze-verify and prepare all eligible sources before any per-paper workers enter the shared API budget.
    for index, row in enumerate(rows, 1):
        pid = row["paper_id"]
        original = project_root / row["original_markdown"]
        item = existing.get(pid, {"paper_id": pid, "title": row["title"], "original_markdown": str(original),
            "eligibility": {"freeze_status": row.get("freeze_status"), "original_file_status": row.get("original_file_status")}})
        if row.get("freeze_status") != "frozen" or row.get("original_file_status") != "frozen" or not original.is_file():
            item.update({"status": "SKIPPED_ORIGINAL_NOT_FROZEN", "reason": "No frozen Original.md"})
            outcomes.append(item)
            continue
        source_hash = digest(original.read_bytes())
        expected = row.get("original_markdown_sha256") or row.get("markdown_sha256")
        if not expected or source_hash != expected or (row.get("markdown_sha256") and source_hash != row["markdown_sha256"]):
            item.update({"status": "SKIPPED_ORIGINAL_HASH_MISMATCH", "source_sha256": source_hash, "expected_sha256": expected})
            outcomes.append(item)
            continue
        item.update({"source_sha256": source_hash, "original_markdown": str(original)})
        paper_dir = output / pid
        prepared_dir, run_dir = paper_dir / "prepared", paper_dir / "run"
        paper_dir.mkdir(exist_ok=True)
        if (run_dir / "run.json").exists():
            prior_run = load_json(run_dir / "run.json")
            if prior_run.get("status") == "completed" and len(prior_run.get("selected_ids", [])) == load_json(prepared_dir / "prepared.json").get("candidate_count"):
                item.update({"status": "COMPLETED", "prepared_dir": str(prepared_dir), "run_dir": str(run_dir),
                             "candidate_count": len(prior_run["selected_ids"]),
                             "completed_count": len(jsonl(run_dir / "audit.jsonl")),
                             "draft_changes": sum(row.get("draft_applied", False) for row in jsonl(run_dir / "audit.jsonl")),
                             "draft_sha256": digest((run_dir / "simplified.draft.md").read_bytes()),
                             "diff_sha256": digest((run_dir / "changes.diff").read_bytes())})
                outcomes.append(item)
                continue
        print(json.dumps({"paper": f"{index}/{len(rows)}", "paper_id": pid, "stage": "prepare_or_resume_frozen_original"}), flush=True)
        if (prepared_dir / "prepared.json").exists():
            prepared = load_json(prepared_dir / "prepared.json")
            if prepared["source"]["sha256"] != source_hash:
                item.update({"status": "FAILED", "error_type": "PreparedSourceHashMismatch"})
                outcomes.append(item)
                continue
        else:
            try:
                prepare(original, prepared_dir, cfg, parser)
                prepared = load_json(prepared_dir / "prepared.json")
            except Exception as exc:
                item.update({"status": "FAILED", "error_type": type(exc).__name__})
                outcomes.append(item)
                continue
        item.update({"prepared_dir": str(prepared_dir), "run_dir": str(run_dir),
                     "eligible_paragraphs": prepared["paragraphs"],
                     "parsed_sentences": len(jsonl(prepared_dir / "sentences.jsonl")),
                     "candidate_count": prepared["candidate_count"], "status": "READY"})
        outcomes.append(item)
        eligible.append((index, item, prepared_dir, run_dir, prepared))
        write_json(paper_report, {"updated_at": now(), "batch_fingerprint": batch_fingerprint, "papers": outcomes})

    def execute(entry):
        index, item, prepared_dir, run_dir, prepared = entry
        print(json.dumps({"paper": f"{index}/{len(rows)}", "paper_id": item["paper_id"], "stage": "run_candidates",
                          "candidate_count": prepared["candidate_count"]}), flush=True)
        try:
            result = run(prepared_dir, run_dir, cfg, parser, limit=None, api=batch_api, progress=False)
            updated = {**item, "status": "COMPLETED" if result["completed_count"] == result["selected_count"] else "PARTIAL_BUDGET_OR_FAILURE",
                "completed_count": result["completed_count"], "draft_changes": result["draft_changes"],
                "per_paper_api_attempts": result.get("per_paper_api_attempts"),
                "shared_budget_committed_cny": batch_api.accounts()["budget_committed_cny"],
                "draft_sha256": digest((run_dir / "simplified.draft.md").read_bytes()),
                "diff_sha256": digest((run_dir / "changes.diff").read_bytes())}
        except Exception as exc:
            updated = {**item, "status": "FAILED", "error_type": type(exc).__name__,
                       "shared_budget_committed_cny": batch_api.accounts()["budget_committed_cny"]}
        return index, updated

    pending = iter(eligible)
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="sentence-split") as pool:
        active = {}
        def submit_next():
            try:
                entry = next(pending)
            except StopIteration:
                return False
            future = pool.submit(execute, entry)
            active[future] = entry
            return True
        for _ in range(min(workers, len(eligible))):
            submit_next()
        while active:
            done, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in done:
                active.pop(future)
                _, item = future.result()
                outcomes = [existing_item for existing_item in outcomes if existing_item["paper_id"] != item["paper_id"]]
                outcomes.append(item)
                outcomes.sort(key=lambda x: next((i for i, r in enumerate(rows) if r["paper_id"] == x["paper_id"]), len(rows)))
                write_json(paper_report, {"updated_at": now(), "batch_fingerprint": batch_fingerprint, "papers": outcomes})
                print(json.dumps({"paper": f"{next(i for i,r in enumerate(rows,1) if r['paper_id']==item['paper_id'])}/{len(rows)}",
                                  "paper_id": item["paper_id"], "status": item["status"],
                                  "candidate_count": item.get("candidate_count"), "draft_changes": item.get("draft_changes"),
                                  "shared_budget_committed_cny": batch_api.accounts()["budget_committed_cny"]}, ensure_ascii=False), flush=True)
                if batch_api.accounts()["budget_committed_cny"] < budget_cny:
                    submit_next()
    account = batch_api.accounts()
    counts = {}
    for item in outcomes:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    final = {"updated_at": now(), "batch_fingerprint": batch_fingerprint,
        "status": "completed" if all(x["status"] in {"COMPLETED", "SKIPPED_ORIGINAL_NOT_FROZEN", "SKIPPED_ORIGINAL_HASH_MISMATCH"} for x in outcomes) else "partial",
        "paper_status_counts": counts, "papers": outcomes,
        "shared_cost": {k: v for k, v in account.items() if k != "attempts"},
        "total_api_requests": len(account["attempts"]), "workers": workers,
        "all_candidate_outputs_in_review": True,
        "note": "Day 4 drafts remain isolated under transformation artifacts and require Day 5 sentence-level audit; no result is canonical Simplified until accepted."}
    write_json(paper_report, final)
    run_manifest = load_json(batch_manifest_path)
    run_manifest.update({"status": final["status"], "updated_at": now(), "summary": final})
    write_json(batch_manifest_path, run_manifest)
    return final
