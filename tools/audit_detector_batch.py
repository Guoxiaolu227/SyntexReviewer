"""Audit a detector batch: completeness, failures, per-paper 4-condition table, D2 funnel, style-leak scan,
cost projection. Usage: python tools/audit_detector_batch.py --run-tag day8-pilot --providers deepseek,qwen"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONDITIONS = ("O-D1", "S-D1", "O-D2", "S-D2")
# Obvious writing-style / fluency vocabulary; hits are flagged for manual reading, not auto-classified.
STYLE_TERMS = re.compile(r"\b(typo|typos|grammar|grammatical|spelling|punctuation|wording|phrasing|fluency|readab\w*|"
                         r"writing style|awkward|sentence length|run-on|verbose|unclear writing|poorly written|"
                         r"well-written|formatting|markdown|ocr)\b", re.I)


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def fmt(v, digits=3):
    return "n/a" if v is None else (f"{v:.{digits}f}" if isinstance(v, float) else str(v))


def audit_provider(run_tag, provider):
    batch_dir = ROOT / "outputs" / "batches" / run_tag / provider
    manifest_path = batch_dir / "batch_manifest.json"
    if not manifest_path.exists():
        return {"provider": provider, "error": f"missing {manifest_path}"}
    manifest = load(manifest_path)
    rows, style_hits, stage_audits = [], [], []
    for run in manifest["runs"]:
        result = load(run["path"])
        weaknesses = result.get("weaknesses") or []
        for w in weaknesses:
            text = " ".join(str(w.get(k, "")) for k in ("title", "issue"))
            hits = sorted({m.group(0).lower() for m in STYLE_TERMS.finditer(text)})
            if hits:
                style_hits.append({"paper_id": run["paper_id"], "condition": run["condition"],
                                   "weakness_id": w.get("weakness_id"), "category": w.get("category"),
                                   "title": w.get("title"), "terms": hits})
        stage_files = {}
        if result.get("detector") == "D2":
            base = Path(run["path"]).parent
            for name in ("stage1_extract.json", "stage2_propose.json", "stage3_verify.json"):
                if (base / name).exists():
                    stage_files[name] = load(base / name)
            for name, sd in stage_files.items():
                stage_audits.append({"paper_id": run["paper_id"], "condition": run["condition"], "stage": name,
                                     "finish_reason": sd.get("finish_reason"), "error": sd.get("error"),
                                     "schema_valid": (sd.get("schema_audit") or {}).get("schema_valid"),
                                     "warnings": (sd.get("schema_audit") or {}).get("warnings"),
                                     "parse_mode": sd.get("parse_mode"),
                                     "skipped_reason": sd.get("skipped_reason")})
        qa = result.get("quote_audit") or {}
        rows.append({**run, "category_counts": (result.get("schema_audit") or {}).get("category_counts"),
                     "quote_counts": qa.get("counts"), "response_models": result.get("response_models") or [result.get("response_model")]})
    by_paper = {}
    for r in rows:
        by_paper.setdefault(r["paper_id"], {})[r["condition"]] = r
    failures = [r for r in rows if r["status"] != "ok"]
    length_hits = [s for s in stage_audits if (s["finish_reason"] or "") == "length"] + \
                  [r for r in rows if r.get("finish_reason") == "length"]
    verdict_totals = {}
    parse_modes, stage1_warning_runs = {}, 0
    for sa in stage_audits:
        parse_modes[sa["parse_mode"]] = parse_modes.get(sa["parse_mode"], 0) + 1
        if sa["stage"] == "stage1_extract.json" and sa.get("warnings"):
            stage1_warning_runs += 1
    retried = [{"paper_id": r["paper_id"], "condition": r["condition"], "retry_count": r.get("retry_count"),
                "attempt_1_failures": [{"error": h.get("error"), "failed_stage": h.get("failed_stage")}
                                       for h in r.get("retry_history", [])], "final_status": r["status"]}
               for r in rows if r.get("retry_count")]
    complete = {"D1": 0, "D2": 0, "all_4": 0}
    for pid, conds in by_paper.items():
        d1 = all(conds.get(c, {}).get("status") == "ok" for c in ("O-D1", "S-D1"))
        d2 = all(conds.get(c, {}).get("status") == "ok" for c in ("O-D2", "S-D2"))
        complete["D1"] += d1
        complete["D2"] += d2
        complete["all_4"] += d1 and d2
    for r in rows:
        for k, v in (r.get("verdicts") or {}).items():
            verdict_totals[k] = verdict_totals.get(k, 0) + v
    deltas = []
    for pid, conds in sorted(by_paper.items()):
        for det in ("D1", "D2"):
            o, s = conds.get(f"O-{det}"), conds.get(f"S-{det}")
            if o and s:
                deltas.append({"paper_id": pid, "detector": det, "O_weaknesses": o["weakness_count"],
                               "S_weaknesses": s["weakness_count"],
                               "delta_S_minus_O": None if o["weakness_count"] is None or s["weakness_count"] is None
                               else s["weakness_count"] - o["weakness_count"],
                               "O_claims": o.get("claims"), "S_claims": s.get("claims"),
                               "O_verdicts": o.get("verdicts"), "S_verdicts": s.get("verdicts")})
    return {"provider": provider, "model": manifest["model"], "seed": manifest["seed"], "totals": manifest["totals"],
            "prompt_sha256": manifest["prompt_sha256"], "config_sha256": manifest["config_sha256"],
            "n_papers": len(manifest["paper_ids"]), "failures": failures, "length_truncations": len(length_hits),
            "by_paper": by_paper, "deltas": deltas, "style_hits": style_hits, "stage_audits": stage_audits,
            "verdict_totals": verdict_totals, "condition_orders": manifest["condition_orders"],
            "parse_modes_by_stage_file": parse_modes, "stage1_runs_with_summary_warning": stage1_warning_runs,
            "retried_runs": retried, "complete_pairs": complete}


def projection(audits):
    out = {}
    for a in audits:
        if "totals" not in a:
            continue
        runs = a["totals"]["completed"]
        per_run = a["totals"]["total_cost_cny"] / runs if runs else None
        mean_by = {}
        for det, conds in (("D1", ("O-D1", "S-D1")), ("D2", ("O-D2", "S-D2"))):
            costs = [r.get("cost_cny") for p in a["by_paper"].values() for c in conds
                     for r in [p.get(c)] if r and r.get("cost_cny") is not None]
            mean_by[det] = sum(costs) / len(costs) if costs else None
        out[a["provider"]] = {"observed_runs": runs, "observed_cost_cny": a["totals"]["total_cost_cny"],
                              "mean_cost_per_run_cny": per_run, "mean_cost_by_detector_cny": mean_by,
                              "note": "pilot papers are mid-length; the full corpus averages longer (up to 114k chars)"}
        if mean_by["D1"] is not None and mean_by["D2"] is not None:
            out[a["provider"]]["projection_17_papers_68_runs_cny"] = 34 * (mean_by["D1"] + mean_by["D2"])
            out[a["provider"]]["projection_5_papers_20_runs_cny"] = 10 * (mean_by["D1"] + mean_by["D2"])
    return out


def render_md(run_tag, audits, proj):
    L = [f"# Detector batch audit: `{run_tag}`", "", f"Generated {datetime.now(timezone.utc).isoformat()}", ""]
    for a in audits:
        if "totals" not in a:
            L += [f"## {a['provider']}: {a['error']}", ""]
            continue
        t = a["totals"]
        L += [f"## {a['provider']} ({a['model']})", "",
              f"- runs: {t['completed']} (ok {t['succeeded']}, failed {t['failed']}); API calls {t['total_calls']}; "
              f"tokens in/out {t['total_prompt_tokens']}/{t['total_completion_tokens']}; "
              f"est. cost CNY {t['total_cost_cny']:.4f}; total time {t['total_seconds']:.0f}s",
              f"- `finish_reason=length` truncations: {a['length_truncations']}",
              f"- Stage 3 verdict totals (all D2 runs): {a['verdict_totals'] or 'n/a'}",
              f"- retried runs (single `--retry-failed` pass, attempt-1 files archived): {len(a['retried_runs'])}; "
              f"complete O/S pairs: D1 {a['complete_pairs']['D1']}/{a['n_papers']}, D2 {a['complete_pairs']['D2']}/{a['n_papers']}, "
              f"all four conditions {a['complete_pairs']['all_4']}/{a['n_papers']}",
              f"- recorded parse modes over D2 stage files: {a['parse_modes_by_stage_file']}; "
              f"Stage 1 runs with non-fatal missing-summary warning: {a['stage1_runs_with_summary_warning']}", ""]
        if a["retried_runs"]:
            L += ["### Runs that needed a retry", "", "| paper | condition | attempt-1 failure | final status |", "| --- | --- | --- | --- |"]
            for r in a["retried_runs"]:
                L.append(f"| {r['paper_id']} | {r['condition']} | {r['attempt_1_failures']} | {r['final_status']} |")
            L.append("")
        if a["failures"]:
            L += ["### Failed runs (kept, not hidden)", "", "| paper | condition | error | failed stage | note |", "| --- | --- | --- | --- | --- |"]
            for r in a["failures"]:
                L.append(f"| {r['paper_id']} | {r['condition']} | {r['error']} | {r['failed_stage']} | schema_valid={r['schema_valid']} |")
            L.append("")
        L += ["### Per paper x condition", "",
              "| paper | cond | status | weaknesses | D2 funnel (claims, cand, verdicts) | quote exact | cost CNY | sec |",
              "| --- | --- | --- | ---: | --- | ---: | ---: | ---: |"]
        for pid, conds in sorted(a["by_paper"].items()):
            for c in a["condition_orders"][pid]:
                r = conds.get(c)
                if not r:
                    L.append(f"| {pid} | {c} | missing | | | | | |")
                    continue
                funnel = f"{r.get('claims')}, {r.get('candidates')}, {r.get('verdicts')}" if r["detector"] == "D2" else "-"
                L.append(f"| {pid} | {c} | {r['status']} | {fmt(r['weakness_count'])} | {funnel} | {fmt(r['quote_exact_rate'], 2)} | "
                         f"{fmt(r.get('cost_cny'), 4)} | {fmt(r.get('seconds'), 1)} |")
        L += ["", "### O vs S descriptive differences (S minus O weakness count; no inference)", "",
              "| paper | detector | O | S | S-O | O claims / S claims | O verdicts | S verdicts |", "| --- | --- | ---: | ---: | ---: | --- | --- | --- |"]
        for d in a["deltas"]:
            L.append(f"| {d['paper_id']} | {d['detector']} | {fmt(d['O_weaknesses'])} | {fmt(d['S_weaknesses'])} | "
                     f"{fmt(d['delta_S_minus_O'])} | {fmt(d['O_claims'])} / {fmt(d['S_claims'])} | {d['O_verdicts']} | {d['S_verdicts']} |")
        L += ["", f"### Style-vocabulary flags (manual review needed): {len(a['style_hits'])}", ""]
        for h in a["style_hits"]:
            L.append(f"- {h['paper_id']} {h['condition']} {h['weakness_id']} [{h['category']}] \"{h['title']}\" terms={h['terms']}")
        L.append("")
    L += ["## Cost projection (CNY, estimates from usage x configured prices; not actual debit)", "", "```json",
          json.dumps(proj, indent=2), "```", ""]
    return "\n".join(L)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-tag", required=True)
    parser.add_argument("--providers", default="deepseek,qwen")
    args = parser.parse_args()
    audits = [audit_provider(args.run_tag, p) for p in args.providers.split(",") if p]
    proj = projection(audits)
    out_dir = ROOT / "outputs" / "batches" / args.run_tag
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "audit_report.json").write_text(json.dumps({"run_tag": args.run_tag, "audits": audits, "projection": proj},
                                                          ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "audit_report.md").write_text(render_md(args.run_tag, audits, proj), encoding="utf-8")
    print(f"wrote {out_dir / 'audit_report.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
