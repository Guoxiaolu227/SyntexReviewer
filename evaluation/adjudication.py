"""Blinded adjudication queue export and human/AI-agent adjudication merge utilities."""
from __future__ import annotations

import csv
import json
import random
import re
from pathlib import Path

from detector.common import load_json, load_jsonl, utc_now, write_json

from .match import _is_valid_result
from .schema import (
    ALREADY_ADDRESSED,
    EVIDENCE_CLAIM_SUPPORTS,
    MATCH_LABELS,
    QUOTE_FAITHFULNESS,
    VALIDITY_LABELS,
    derive_evidence_support,
)

_STOPWORDS = {
    "that", "this", "with", "from", "have", "been", "were", "their", "they", "which", "when", "where",
    "what", "there", "these", "those", "such", "than", "then", "also", "more", "most", "some", "many",
    "into", "over", "under", "between", "about", "paper", "method", "model", "models", "authors",
    "results", "experiments", "using", "based", "however", "while", "only", "does", "should", "could",
    "would", "will", "not", "without", "because", "through", "across", "within", "show", "shows",
    "claim", "claims", "section", "table", "figure",
}


def _write_jsonl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    path.write_text(text, encoding="utf-8")


def _write_csv(path: Path, rows, fieldnames):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fieldnames})


def _content_tokens(text):
    tokens = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {t for t in tokens if len(t) >= 4 and t not in _STOPWORDS}


def _jaccard(a_tokens, b_tokens):
    if not a_tokens or not b_tokens:
        return 0.0
    return len(a_tokens & b_tokens) / len(a_tokens | b_tokens)


def _locate_manuscript_excerpt(manuscript_text, evidence_quote, verified_location, evidence_section, window=1200):
    """Find the best grounded snippet (~1200 chars) in the frozen manuscript for adjudication inspection."""
    if not manuscript_text:
        return ""
    quote = (evidence_quote or "").strip()
    if quote:
        idx = manuscript_text.find(quote)
        if idx != -1:
            half = max(200, (window - len(quote)) // 2)
            start = max(0, idx - half)
            end = min(len(manuscript_text), start + window)
            return manuscript_text[start:end]
        # Try longest non-ellipsis sub-chunk
        parts = [p.strip() for p in re.split(r"\.{3,}|…", quote) if len(p.strip()) >= 24]
        parts.sort(key=len, reverse=True)
        for part in parts:
            probe = part[:120]
            idx = manuscript_text.find(probe)
            if idx != -1:
                start = max(0, idx - 300)
                return manuscript_text[start : min(len(manuscript_text), start + window)]
            m = re.search(re.sub(r"\s+", r"\\s+", re.escape(probe[:80])), manuscript_text, re.I)
            if m:
                start = max(0, m.start() - 300)
                return manuscript_text[start : min(len(manuscript_text), start + window)]

    # Fallback: search section/location heading keywords (e.g., "Section 4.2", "Table 2")
    for hint in (verified_location or "", evidence_section or ""):
        for sec_match in re.finditer(r"(?:Section|Table|Figure|Appendix)\s+([A-Z0-9]+(?:\.[0-9]+)*)", hint, re.I):
            token = sec_match.group(0)
            m = re.search(r"(?:^|\n)\s*#*\s*" + re.escape(token), manuscript_text, re.I)
            if m:
                start = max(0, m.start() - 100)
                return manuscript_text[start : min(len(manuscript_text), start + window)]
            pos = manuscript_text.lower().find(token.lower())
            if pos != -1:
                start = max(0, pos - 200)
                return manuscript_text[start : min(len(manuscript_text), start + window)]

    return manuscript_text[:window]


def _blind_weakness_payload(w):
    return {
        "title": w.get("title") or "",
        "category": w.get("category") or "",
        "severity": w.get("severity") or "",
        "target_claim_or_component": w.get("target_claim_or_component") or "",
        "issue": w.get("issue") or "",
        "evidence_quote": w.get("evidence_quote") or "",
        "evidence_section": w.get("evidence_section") or "",
        "reasoning": w.get("reasoning") or "",
    }


def _ledger_summary(output_root: Path):
    ledger_path = output_root / "ledger" / "requests.jsonl"
    by_judge = {}
    for row in load_jsonl(ledger_path):
        if row.get("event") != "settle":
            continue
        judge = row.get("judge") or "unknown"
        bucket = by_judge.setdefault(
            judge,
            {
                "calls": 0,
                "errors": 0,
                "prompt_tokens": 0,
                "cached_tokens": 0,
                "completion_tokens": 0,
                "reasoning_tokens": 0,
                "estimated_cost_cny": 0.0,
            },
        )
        bucket["calls"] += 1
        if row.get("error") is not None:
            bucket["errors"] += 1
        usage = row.get("usage") or {}
        if isinstance(usage, dict):
            bucket["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
            bucket["completion_tokens"] += int(usage.get("completion_tokens") or 0)
            cached = usage.get("prompt_cache_hit_tokens")
            if cached is None:
                cached = ((usage.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0
            bucket["cached_tokens"] += int(cached or 0)
        if isinstance(row.get("reasoning_tokens"), int):
            bucket["reasoning_tokens"] += row["reasoning_tokens"]
        if isinstance(row.get("estimated_cost_cny"), (int, float)):
            bucket["estimated_cost_cny"] += float(row["estimated_cost_cny"])
    return by_judge


def export_adjudication_queues(cfg, index, output_root, root=None):
    """Export 4 adjudication queues (3 strictly blinded with separate keys) and queue_summary.json."""
    root = Path(root) if root is not None else Path.cwd()
    output_root = Path(output_root)
    adj_dir = output_root / "adjudication"
    adj_dir.mkdir(parents=True, exist_ok=True)
    seed = int(cfg.get("seed", 20261127))

    papers_by_id = {p["paper_id"]: p for p in index["papers"]}
    runs_by_id = {r["run_id"]: r for r in index["runs"] if r["ok"]}
    manuscript_cache = {}
    for pid, prec in papers_by_id.items():
        manuscript_cache[(pid, "O")] = (root / prec["original_path"]).read_text(encoding="utf-8")
        manuscript_cache[(pid, "S")] = (root / prec["simplified_path"]).read_text(encoding="utf-8")

    # 1. Dedup queue: every item flagged duplicate_of != None
    dedup_rows = []
    dedup_ok = 0
    dedup_total_flagged = 0
    for run in index["runs"]:
        if not run["ok"]:
            continue
        dp = output_root / "dedup" / run["provider"] / run["paper_id"] / f"{run['condition']}.json"
        if not _is_valid_result(dp):
            continue
        dedup_ok += 1
        ddata = load_json(dp)
        w_by_id = {w["weakness_id"]: w for w in run["weaknesses"]}
        for item in ddata["payload"]["items"]:
            dup_of = item.get("duplicate_of")
            if dup_of is not None:
                dedup_total_flagged += 1
                dedup_rows.append(
                    {
                        "queue_id": f"dedup:{run['run_id']}:{item['weakness_id']}",
                        "run_id": run["run_id"],
                        "paper_id": run["paper_id"],
                        "title": run["title"],
                        "weakness_id": item["weakness_id"],
                        "proposed_duplicate_of": dup_of,
                        "judge_rationale": item.get("rationale"),
                        "candidate_weakness": _blind_weakness_payload(w_by_id[item["weakness_id"]]),
                        "canonical_target": _blind_weakness_payload(w_by_id[dup_of]),
                    }
                )
    _write_jsonl(adj_dir / "dedup_queue.jsonl", dedup_rows)

    # 2. Recovery queue (strictly blinded): all Equivalent/Partial Overlap + high-Jaccard (>=0.22) Different pairs
    rec_blinded = []
    rec_keys = {}
    rec_ok = 0
    rec_counts = {"Equivalent": 0, "Partial Overlap": 0, "Different_high_jaccard": 0}
    raw_rec_candidates = []
    for run in index["runs"]:
        if not run["ok"]:
            continue
        rp = output_root / "recovery" / run["provider"] / run["paper_id"] / f"{run['condition']}.json"
        if not _is_valid_result(rp):
            continue
        rec_ok += 1
        rdata = load_json(rp)
        paper_rec = papers_by_id[run["paper_id"]]
        ref_by_id = {rw["ref_weakness_id"]: rw for rw in paper_rec["ref_weaknesses"]}
        w_by_id = {w["weakness_id"]: w for w in run["weaknesses"]}
        for rm in rdata["payload"]["reference_matches"]:
            rid = rm["ref_weakness_id"]
            rw = ref_by_id[rid]
            ref_toks = _content_tokens(rw["span"] + " " + " ".join(rw.get("target_claims") or []))
            matched_ids = set()
            for m in rm["matches"]:
                mid = m["model_weakness_id"]
                matched_ids.add(mid)
                rec_counts[m["label"]] += 1
                raw_rec_candidates.append(
                    {
                        "uid": f"{run['run_id']}::{rid}::{mid}",
                        "run": run,
                        "rw": rw,
                        "mw": w_by_id[mid],
                        "judge_label": m["label"],
                        "judge_rationale": m["rationale"],
                        "trigger": f"positive_{m['label']}",
                        "jaccard": None,
                    }
                )
            for mw in run["weaknesses"]:
                mid = mw["weakness_id"]
                if mid in matched_ids:
                    continue
                m_toks = _content_tokens(
                    " ".join(
                        [
                            mw.get("title") or "",
                            mw.get("target_claim_or_component") or "",
                            mw.get("issue") or "",
                        ]
                    )
                )
                jac = _jaccard(ref_toks, m_toks)
                if jac >= 0.22:
                    rec_counts["Different_high_jaccard"] += 1
                    raw_rec_candidates.append(
                        {
                            "uid": f"{run['run_id']}::{rid}::{mid}",
                            "run": run,
                            "rw": rw,
                            "mw": mw,
                            "judge_label": "Different",
                            "judge_rationale": rm.get("summary_rationale"),
                            "trigger": "different_high_content_jaccard",
                            "jaccard": round(jac, 4),
                        }
                    )

    rng_rec = random.Random(f"{seed}:recovery_queue")
    rng_rec.shuffle(raw_rec_candidates)
    for idx, item in enumerate(raw_rec_candidates, start=1):
        qid = f"REC-{idx:04d}"
        run = item["run"]
        rw = item["rw"]
        mw = item["mw"]
        rec_blinded.append(
            {
                "queue_id": qid,
                "paper_id": run["paper_id"],
                "title": run["title"],
                "trigger": item["trigger"],
                "judge_label": item["judge_label"],
                "judge_rationale": item["judge_rationale"],
                "content_jaccard": item["jaccard"],
                "reference_weakness": {
                    "ref_weakness_id": rw["ref_weakness_id"],
                    "span": rw["span"],
                    "target_claims": rw.get("target_claims") or [],
                    "types": rw.get("types") or {},
                    "agreement_validity_1_to_5": rw.get("agreement_validity_1_to_5"),
                },
                "model_weakness": _blind_weakness_payload(mw),
            }
        )
        rec_keys[qid] = {
            "provider": run["provider"],
            "paper_id": run["paper_id"],
            "condition": run["condition"],
            "variant": run["variant"],
            "detector": run["detector"],
            "ref_weakness_id": rw["ref_weakness_id"],
            "model_weakness_id": mw["weakness_id"],
        }
    _write_jsonl(adj_dir / "recovery_queue_blinded.jsonl", rec_blinded)
    write_json(adj_dir / "recovery_queue_key.json", rec_keys)

    # 3. CWC queue (strictly blinded): directional disagreements, Partial Overlaps, or multi-edge nodes
    cwc_ok = 0
    raw_cwc_candidates = []
    sym_stats = {"total_cartesian": 0, "positive_union": 0, "positive_agree": 0}
    for pr in index["pairs"]:
        if not pr["complete"]:
            continue
        cp = output_root / "cwc" / pr["provider"] / pr["paper_id"] / f"{pr['detector']}.json"
        if not _is_valid_result(cp):
            continue
        cwc_ok += 1
        cdata = load_json(cp)
        sym = cdata.get("symmetry_summary") or {}
        sym_stats["total_cartesian"] += int(sym.get("total_cartesian_pairs") or 0)
        sym_stats["positive_union"] += int(sym.get("positive_union_pairs") or 0)
        sym_stats["positive_agree"] += int(sym.get("positive_agree_pairs") or 0)

        o_run = runs_by_id[f"{pr['provider']}:{pr['paper_id']}:{pr['o_condition']}"]
        s_run = runs_by_id[f"{pr['provider']}:{pr['paper_id']}:{pr['s_condition']}"]
        o_by_id = {w["weakness_id"]: w for w in o_run["weaknesses"]}
        s_by_id = {w["weakness_id"]: w for w in s_run["weaknesses"]}

        for rp in cdata.get("reconciled_pairs") or []:
            if not rp.get("needs_adjudication"):
                continue
            raw_cwc_candidates.append(
                {
                    "pair_rec": pr,
                    "rp": rp,
                    "o_item": o_by_id[rp["o_weakness_id"]],
                    "s_item": s_by_id[rp["s_weakness_id"]],
                }
            )

    rng_cwc = random.Random(f"{seed}:cwc_queue")
    rng_cwc.shuffle(raw_cwc_candidates)
    cwc_blinded = []
    cwc_keys = {}
    for idx, item in enumerate(raw_cwc_candidates, start=1):
        qid = f"CWC-{idx:04d}"
        pr = item["pair_rec"]
        rp = item["rp"]
        flip = rng_cwc.random() < 0.5
        if not flip:
            item_a = _blind_weakness_payload(item["o_item"])
            item_b = _blind_weakness_payload(item["s_item"])
            lbl_a_to_b = rp["forward_label"]
            rat_a_to_b = rp["forward_rationale"]
            lbl_b_to_a = rp["backward_label"]
            rat_b_to_a = rp["backward_rationale"]
            orientation = "A=first_B=second"
        else:
            item_a = _blind_weakness_payload(item["s_item"])
            item_b = _blind_weakness_payload(item["o_item"])
            lbl_a_to_b = rp["backward_label"]
            rat_a_to_b = rp["backward_rationale"]
            lbl_b_to_a = rp["forward_label"]
            rat_b_to_a = rp["forward_rationale"]
            orientation = "A=second_B=first"

        cwc_blinded.append(
            {
                "queue_id": qid,
                "paper_id": pr["paper_id"],
                "title": pr["title"],
                "pass1_label": lbl_a_to_b,
                "pass1_rationale": rat_a_to_b,
                "pass2_label": lbl_b_to_a,
                "pass2_rationale": rat_b_to_a,
                "directional_agree": rp["directional_agree"],
                "multi_edge_node": bool(rp.get("multi_edge_node")),
                "item_a": item_a,
                "item_b": item_b,
            }
        )
        cwc_keys[qid] = {
            "pair_id": pr["pair_id"],
            "provider": pr["provider"],
            "paper_id": pr["paper_id"],
            "detector": pr["detector"],
            "o_weakness_id": rp["o_weakness_id"],
            "s_weakness_id": rp["s_weakness_id"],
            "orientation": orientation,
        }
    _write_jsonl(adj_dir / "cwc_queue_blinded.jsonl", cwc_blinded)
    write_json(adj_dir / "cwc_queue_key.json", cwc_keys)

    # 4. Validity & Evidence queue (strictly blinded)
    val_ok = 0
    raw_val_candidates = []
    for run in index["runs"]:
        if not run["ok"]:
            continue
        vp = output_root / "validity" / run["provider"] / run["paper_id"] / f"{run['condition']}.json"
        if not _is_valid_result(vp):
            continue
        val_ok += 1
        vdata = load_json(vp)
        w_by_id = {w["weakness_id"]: w for w in run["weaknesses"]}
        manuscript = manuscript_cache[(run["paper_id"], run["variant"])]
        for ev in vdata["evaluations"]:
            qa_stat = ev["quote_audit_status"]
            triggers = []
            if ev["validity"] in {"Invalid", "Uncertain"}:
                triggers.append(f"validity:{ev['validity']}")
            if ev["evidence_claim_support"] in {"insufficient", "contradicted_or_misquoted", "uncertain", "missing_evidence"}:
                triggers.append(f"support:{ev['evidence_claim_support']}")
            if ev["quote_faithfulness"] != "faithful":
                triggers.append(f"quote:{ev['quote_faithfulness']}")
            if ev["already_addressed"] in {"yes", "uncertain"}:
                triggers.append(f"addressed:{ev['already_addressed']}")
            if ev.get("repair_notes"):
                triggers.append("schema_repaired")
            if qa_stat == "not_found" and ev["evidence_claim_support"] == "supports":
                triggers.append("quote_not_found_but_judge_supports")
            if not triggers:
                continue
            w = w_by_id[ev["weakness_id"]]
            excerpt = _locate_manuscript_excerpt(
                manuscript,
                w.get("evidence_quote"),
                ev.get("verified_paper_location"),
                w.get("evidence_section"),
            )
            raw_val_candidates.append(
                {
                    "run": run,
                    "w": w,
                    "ev": ev,
                    "triggers": triggers,
                    "excerpt": excerpt,
                }
            )

    rng_val = random.Random(f"{seed}:validity_queue")
    rng_val.shuffle(raw_val_candidates)
    val_blinded = []
    val_keys = {}
    for idx, item in enumerate(raw_val_candidates, start=1):
        qid = f"VAL-{idx:04d}"
        run = item["run"]
        w = item["w"]
        ev = item["ev"]
        val_blinded.append(
            {
                "queue_id": qid,
                "paper_id": run["paper_id"],
                "title": run["title"],
                "triggers": item["triggers"],
                "quote_audit_status": ev["quote_audit_status"],
                "judge_assessment": {
                    "validity": ev["validity"],
                    "evidence_claim_support": ev["evidence_claim_support"],
                    "quote_faithfulness": ev["quote_faithfulness"],
                    "already_addressed": ev["already_addressed"],
                    "already_addressed_evidence": ev.get("already_addressed_evidence"),
                    "verified_paper_location": ev.get("verified_paper_location"),
                    "derived_evidence_support": ev.get("derived_evidence_support"),
                    "rationale": ev.get("rationale"),
                },
                "weakness": _blind_weakness_payload(w),
                "manuscript_excerpt": item["excerpt"],
            }
        )
        val_keys[qid] = {
            "run_id": run["run_id"],
            "provider": run["provider"],
            "paper_id": run["paper_id"],
            "condition": run["condition"],
            "variant": run["variant"],
            "detector": run["detector"],
            "weakness_id": w["weakness_id"],
        }
    _write_jsonl(adj_dir / "validity_queue_blinded.jsonl", val_blinded)
    write_json(adj_dir / "validity_queue_key.json", val_keys)

    n_ok_runs = index["total_ok_runs"]
    n_complete_pairs = sum(sum(v.values()) for v in index["complete_pair_counts"].values())
    cart = sym_stats["total_cartesian"]
    pos_u = sym_stats["positive_union"]
    full_agree = (cart - pos_u + sym_stats["positive_agree"]) if cart else None
    summary = {
        "generated_at": utc_now(),
        "completion": {
            "dedup": f"{dedup_ok}/{n_ok_runs}",
            "recovery": f"{rec_ok}/{n_ok_runs}",
            "cwc": f"{cwc_ok}/{n_complete_pairs}",
            "validity": f"{val_ok}/{n_ok_runs}",
        },
        "cwc_symmetry": {
            "total_cartesian_pairs": cart,
            "positive_union_pairs": pos_u,
            "positive_agree_pairs": sym_stats["positive_agree"],
            "full_matrix_directional_agreement": full_agree / cart if cart else None,
            "positive_union_directional_agreement": sym_stats["positive_agree"] / pos_u if pos_u else None,
        },
        "queues": {
            "dedup_queue": len(dedup_rows),
            "recovery_queue_blinded": len(rec_blinded),
            "recovery_breakdown": rec_counts,
            "cwc_queue_blinded": len(cwc_blinded),
            "validity_queue_blinded": len(val_blinded),
        },
        "ledger_by_judge": _ledger_summary(output_root),
    }
    write_json(adj_dir / "queue_summary.json", summary)
    return summary


def apply_adjudications(cfg, index, output_root, adjudication_dir=None, ignore_adjudications=False):
    """Merge optional AI-agent/human adjudications with Judge outputs and export audited tables."""
    output_root = Path(output_root)
    adj_dir = Path(adjudication_dir) if adjudication_dir else (output_root / "adjudication")
    tables_dir = output_root / "tables"
    tables_dir.mkdir(parents=True, exist_ok=True)

    papers_by_id = {p["paper_id"]: p for p in index["papers"]}

    # Load optional adjudication decisions (disabled when snapshotting raw LLM-judge-only baseline)
    if ignore_adjudications:
        dedup_adj, rec_adj, cwc_adj, val_adj = {}, {}, {}, {}
    else:
        dedup_adj = {row["queue_id"]: row for row in load_jsonl(adj_dir / "dedup_adjudications.jsonl") if "queue_id" in row}
        rec_key = load_json(adj_dir / "recovery_queue_key.json") if (adj_dir / "recovery_queue_key.json").exists() else {}
        rec_adj = {}
        for row in load_jsonl(adj_dir / "recovery_adjudications.jsonl"):
            k = rec_key.get(row.get("queue_id"))
            if k:
                rec_adj[(k["provider"], k["paper_id"], k["condition"], k["ref_weakness_id"], k["model_weakness_id"])] = row

        cwc_key = load_json(adj_dir / "cwc_queue_key.json") if (adj_dir / "cwc_queue_key.json").exists() else {}
        cwc_adj = {}
        for row in load_jsonl(adj_dir / "cwc_adjudications.jsonl"):
            k = cwc_key.get(row.get("queue_id"))
            if k:
                cwc_adj[(k["pair_id"], k["o_weakness_id"], k["s_weakness_id"])] = row

        val_key = load_json(adj_dir / "validity_queue_key.json") if (adj_dir / "validity_queue_key.json").exists() else {}
        val_adj = {}
        for row in load_jsonl(adj_dir / "validity_adjudications.jsonl"):
            k = val_key.get(row.get("queue_id"))
            if k:
                val_adj[(k["run_id"], k["weakness_id"])] = row

    # Collect per-run recovery matched model IDs for novelty tracking
    matched_model_ids = {}
    recovery_table_rows = []
    for run in index["runs"]:
        if not run["ok"]:
            continue
        rp = output_root / "recovery" / run["provider"] / run["paper_id"] / f"{run['condition']}.json"
        if not _is_valid_result(rp):
            continue
        rdata = load_json(rp)
        ref_by_id = {rw["ref_weakness_id"]: rw for rw in papers_by_id[run["paper_id"]]["ref_weaknesses"]}
        for rm in rdata["payload"]["reference_matches"]:
            rid = rm["ref_weakness_id"]
            rw = ref_by_id[rid]
            adj_map = {}
            for m in rm["matches"]:
                mid = m["model_weakness_id"]
                key = (run["provider"], run["paper_id"], run["condition"], rid, mid)
                adj = rec_adj.get(key)
                final_lbl = adj.get("final_label", m["label"]) if adj else m["label"]
                adj_status = "ai_agent_adjudicated" if adj else "llm_judge_only"
                adj_id = adj.get("adjudicator_id") if adj else "LLM-judge:ZHIPU/GLM-5.3-Flash"
                adj_map[mid] = (final_lbl, adj_status, adj_id, m["label"])
                if final_lbl in {"Equivalent", "Partial Overlap"}:
                    matched_model_ids.setdefault(run["run_id"], {})[mid] = final_lbl
                recovery_table_rows.append(
                    {
                        "run_id": run["run_id"],
                        "provider": run["provider"],
                        "paper_id": run["paper_id"],
                        "condition": run["condition"],
                        "variant": run["variant"],
                        "detector": run["detector"],
                        "ref_weakness_id": rid,
                        "agreement_validity_1_to_5": rw.get("agreement_validity_1_to_5"),
                        "model_weakness_id": mid,
                        "judge_label": m["label"],
                        "final_label": final_lbl,
                        "adjudication_status": adj_status,
                        "adjudicator_id": adj_id,
                        "adjudication_rationale": adj.get("rationale") if adj else m["rationale"],
                    }
                )
            # Also apply any upgraded Different->Positive adjudications from high-Jaccard queue
            for (p, pid, cond, r_id, m_id), adj in rec_adj.items():
                if (p, pid, cond, r_id) == (run["provider"], run["paper_id"], run["condition"], rid) and m_id not in adj_map:
                    final_lbl = adj.get("final_label", "Different")
                    if final_lbl in {"Equivalent", "Partial Overlap"}:
                        matched_model_ids.setdefault(run["run_id"], {})[m_id] = final_lbl
                    recovery_table_rows.append(
                        {
                            "run_id": run["run_id"],
                            "provider": run["provider"],
                            "paper_id": run["paper_id"],
                            "condition": run["condition"],
                            "variant": run["variant"],
                            "detector": run["detector"],
                            "ref_weakness_id": rid,
                            "agreement_validity_1_to_5": rw.get("agreement_validity_1_to_5"),
                            "model_weakness_id": m_id,
                            "judge_label": "Different",
                            "final_label": final_lbl,
                            "adjudication_status": "ai_agent_adjudicated",
                            "adjudicator_id": adj.get("adjudicator_id", "AI-agent:adjudicator"),
                            "adjudication_rationale": adj.get("rationale", ""),
                        }
                    )

    # Weakness adjudication table
    weakness_rows = []
    for run in index["runs"]:
        if not run["ok"]:
            continue
        dp = output_root / "dedup" / run["provider"] / run["paper_id"] / f"{run['condition']}.json"
        vp = output_root / "validity" / run["provider"] / run["paper_id"] / f"{run['condition']}.json"
        dedup_map = {}
        if _is_valid_result(dp):
            for it in load_json(dp)["payload"]["items"]:
                dedup_map[it["weakness_id"]] = it.get("duplicate_of")
        val_map = {}
        if _is_valid_result(vp):
            for ev in load_json(vp)["evaluations"]:
                val_map[ev["weakness_id"]] = ev
        rec_matches_for_run = matched_model_ids.get(run["run_id"], {})

        for w in run["weaknesses"]:
            wid = w["weakness_id"]
            dq_id = f"dedup:{run['run_id']}:{wid}"
            d_adj = dedup_adj.get(dq_id)
            raw_dup = dedup_map.get(wid)
            final_dup = d_adj.get("final_duplicate_of", raw_dup) if d_adj else raw_dup

            ev = val_map.get(wid, {})
            v_adj = val_adj.get((run["run_id"], wid))
            raw_val = ev.get("validity", "Uncertain")
            raw_ecs = ev.get("evidence_claim_support", "uncertain")
            raw_qf = ev.get("quote_faithfulness", "uncertain")
            raw_aa = ev.get("already_addressed", "uncertain")
            qa_stat = ev.get("quote_audit_status", w.get("quote_audit_status", "not_found"))

            final_val = v_adj.get("final_validity", raw_val) if v_adj else raw_val
            final_ecs = v_adj.get("final_evidence_claim_support", raw_ecs) if v_adj else raw_ecs
            final_qf = v_adj.get("final_quote_faithfulness", raw_qf) if v_adj else raw_qf
            final_aa = v_adj.get("final_already_addressed", raw_aa) if v_adj else raw_aa
            final_ev_sup = derive_evidence_support(qa_stat, final_ecs, final_qf)

            weakness_rows.append(
                {
                    "run_id": run["run_id"],
                    "provider": run["provider"],
                    "paper_id": run["paper_id"],
                    "condition": run["condition"],
                    "variant": run["variant"],
                    "detector": run["detector"],
                    "weakness_id": wid,
                    "category": w.get("category"),
                    "severity": w.get("severity"),
                    "judge_duplicate_of": raw_dup,
                    "final_duplicate_of": final_dup,
                    "quote_audit_status": qa_stat,
                    "judge_validity": raw_val,
                    "final_validity": final_val,
                    "judge_evidence_claim_support": raw_ecs,
                    "final_evidence_claim_support": final_ecs,
                    "judge_quote_faithfulness": raw_qf,
                    "final_quote_faithfulness": final_qf,
                    "final_evidence_support": final_ev_sup,
                    "judge_already_addressed": raw_aa,
                    "final_already_addressed": final_aa,
                    "matched_to_human_ref": wid in rec_matches_for_run,
                    "matched_ref_label": rec_matches_for_run.get(wid),
                    "verified_paper_location": v_adj.get("verified_paper_location", ev.get("verified_paper_location")) if v_adj else ev.get("verified_paper_location"),
                    "adjudication_status": "ai_agent_adjudicated" if v_adj else "llm_judge_only",
                    "adjudicator_id": v_adj.get("adjudicator_id") if v_adj else "LLM-judge:ZHIPU/GLM-5.3",
                    "adjudication_rationale": v_adj.get("rationale", ev.get("rationale")) if v_adj else ev.get("rationale"),
                }
            )

    # CWC match table
    cwc_rows = []
    for pr in index["pairs"]:
        if not pr["complete"]:
            continue
        cp = output_root / "cwc" / pr["provider"] / pr["paper_id"] / f"{pr['detector']}.json"
        if not _is_valid_result(cp):
            continue
        cdata = load_json(cp)
        for rp in cdata.get("reconciled_pairs") or []:
            key = (pr["pair_id"], rp["o_weakness_id"], rp["s_weakness_id"])
            adj = cwc_adj.get(key)
            if adj:
                final_lbl = adj["final_label"]
                adj_status = "ai_agent_adjudicated"
                adj_id = adj.get("adjudicator_id", "AI-agent:adjudicator")
                adj_rat = adj.get("rationale", "")
            else:
                # If unreviewed and directional_agree, use agreed label; if disagreed, keep Ambiguous conservative fallback (or Partial Overlap reported transparently)
                final_lbl = rp["provisional_label"]
                adj_status = "llm_judge_agreed" if rp["directional_agree"] else "needs_adjudication_unresolved"
                adj_id = "LLM-judge:ZHIPU/GLM-5.3-Flash"
                adj_rat = rp.get("forward_rationale") or rp.get("backward_rationale") or ""
            cwc_rows.append(
                {
                    "pair_id": pr["pair_id"],
                    "provider": pr["provider"],
                    "paper_id": pr["paper_id"],
                    "detector": pr["detector"],
                    "o_weakness_id": rp["o_weakness_id"],
                    "s_weakness_id": rp["s_weakness_id"],
                    "forward_label": rp["forward_label"],
                    "backward_label": rp["backward_label"],
                    "directional_agree": rp["directional_agree"],
                    "provisional_label": rp["provisional_label"],
                    "final_label": final_lbl,
                    "adjudication_status": adj_status,
                    "adjudicator_id": adj_id,
                    "adjudication_rationale": adj_rat,
                }
            )

    _write_jsonl(tables_dir / "weakness_adjudication_table.jsonl", weakness_rows)
    if weakness_rows:
        _write_csv(tables_dir / "weakness_adjudication_table.csv", weakness_rows, list(weakness_rows[0].keys()))

    _write_jsonl(tables_dir / "recovery_match_table.jsonl", recovery_table_rows)
    if recovery_table_rows:
        _write_csv(tables_dir / "recovery_match_table.csv", recovery_table_rows, list(recovery_table_rows[0].keys()))

    _write_jsonl(tables_dir / "cwc_match_table.jsonl", cwc_rows)
    if cwc_rows:
        _write_csv(tables_dir / "cwc_match_table.csv", cwc_rows, list(cwc_rows[0].keys()))

    return {
        "generated_at": utc_now(),
        "weakness_rows": len(weakness_rows),
        "recovery_rows": len(recovery_table_rows),
        "cwc_rows": len(cwc_rows),
        "applied_adjudications": {
            "dedup": len(dedup_adj),
            "recovery": len(rec_adj),
            "cwc": len(cwc_adj),
            "validity": len(val_adj),
        },
    }


_SHARD_QUEUE_SPECS = {
    "dedup": ("dedup_queue.jsonl", 1),
    "recovery": ("recovery_queue_blinded.jsonl", 4),
    "cwc": ("cwc_queue_blinded.jsonl", 3),
    "validity": ("validity_queue_blinded.jsonl", 4),
}


def _split_even(rows, n_shards):
    n_shards = max(1, int(n_shards))
    base, rem = divmod(len(rows), n_shards)
    chunks = []
    start = 0
    for i in range(n_shards):
        end = start + base + (1 if i < rem else 0)
        chunks.append(rows[start:end])
        start = end
    return chunks


def export_adjudication_shards(
    output_root,
    cwc_shards=3,
    recovery_shards=4,
    validity_shards=4,
    only=None,
):
    """Split exported adjudication queues into even shards under adjudication/shards/."""
    output_root = Path(output_root)
    adj_dir = output_root / "adjudication"
    shards_dir = adj_dir / "shards"
    shards_dir.mkdir(parents=True, exist_ok=True)

    counts_cfg = {
        "dedup": ("dedup_queue.jsonl", 1),
        "recovery": ("recovery_queue_blinded.jsonl", int(recovery_shards)),
        "cwc": ("cwc_queue_blinded.jsonl", int(cwc_shards)),
        "validity": ("validity_queue_blinded.jsonl", int(validity_shards)),
    }
    target_kinds = list(only) if only else ["dedup", "recovery", "cwc", "validity"]
    manifest = {}
    for kind in target_kinds:
        if kind not in counts_cfg:
            raise ValueError(f"Unknown shard kind: {kind!r}")
        q_filename, n_shards = counts_cfg[kind]
        rows = load_jsonl(adj_dir / q_filename)
        for old_shard in shards_dir.glob(f"{kind}_shard_*.jsonl"):
            old_shard.unlink()
        parts = _split_even(rows, n_shards)
        shard_files = []
        for idx, part in enumerate(parts, start=1):
            sp = shards_dir / f"{kind}_shard_{idx}.jsonl"
            _write_jsonl(sp, part)
            shard_files.append({"path": str(sp), "count": len(part)})
        manifest[kind] = {"total": len(rows), "shards": shard_files}
    return manifest


def _nonempty_str(val):
    return isinstance(val, str) and bool(val.strip())


def merge_and_validate_adjudications(output_root, kinds=("dedup", "recovery", "cwc", "validity")):
    """Strictly validate all shard adjudications against queue IDs/enums, merge them, and write audit stats."""
    output_root = Path(output_root)
    adj_dir = output_root / "adjudication"
    shards_dir = adj_dir / "shards"
    existing_audit_path = adj_dir / "adjudication_audit.json"
    audit = load_json(existing_audit_path) if existing_audit_path.exists() else {"generated_at": utc_now(), "kinds": {}}
    audit["generated_at"] = utc_now()

    for kind in kinds:
        if kind not in _SHARD_QUEUE_SPECS:
            raise ValueError(f"Unknown adjudication kind: {kind!r}")
        q_filename, _ = _SHARD_QUEUE_SPECS[kind]
        q_rows = load_jsonl(adj_dir / q_filename)
        q_by_id = {row["queue_id"]: row for row in q_rows}

        shard_paths = sorted(shards_dir.glob(f"{kind}_adjudications_shard_*.jsonl"))
        if not shard_paths:
            raise RuntimeError(f"No shard adjudication files found for {kind!r} in {shards_dir}")

        merged_by_id = {}
        errors = []
        for sp in shard_paths:
            for line_no, raw_line in enumerate(sp.read_text(encoding="utf-8").splitlines(), start=1):
                if not raw_line.strip():
                    continue
                try:
                    row = json.loads(raw_line)
                except ValueError as exc:
                    errors.append(f"{sp.name}:{line_no}: invalid JSON ({exc})")
                    continue
                if not isinstance(row, dict):
                    errors.append(f"{sp.name}:{line_no}: row is not a JSON object")
                    continue
                qid = row.get("queue_id")
                if not _nonempty_str(qid):
                    errors.append(f"{sp.name}:{line_no}: missing queue_id")
                    continue
                if qid not in q_by_id:
                    errors.append(f"{sp.name}:{line_no}: unknown queue_id {qid!r}")
                    continue
                if qid in merged_by_id:
                    errors.append(f"{sp.name}:{line_no}: duplicate queue_id {qid!r}")
                    continue

                if not _nonempty_str(row.get("adjudicator_id")):
                    errors.append(f"{qid}: missing adjudicator_id")
                if not _nonempty_str(row.get("rationale")):
                    errors.append(f"{qid}: missing rationale")

                q_item = q_by_id[qid]
                if kind == "dedup":
                    f_dup = row.get("final_duplicate_of")
                    if f_dup is not None and f_dup != q_item["proposed_duplicate_of"]:
                        errors.append(
                            f"{qid}: final_duplicate_of {f_dup!r} must be null or {q_item['proposed_duplicate_of']!r}"
                        )
                elif kind in ("recovery", "cwc"):
                    if row.get("final_label") not in MATCH_LABELS:
                        errors.append(f"{qid}: invalid final_label {row.get('final_label')!r}")
                elif kind == "validity":
                    if row.get("final_validity") not in VALIDITY_LABELS:
                        errors.append(f"{qid}: invalid final_validity {row.get('final_validity')!r}")
                    if row.get("final_evidence_claim_support") not in EVIDENCE_CLAIM_SUPPORTS:
                        errors.append(
                            f"{qid}: invalid final_evidence_claim_support {row.get('final_evidence_claim_support')!r}"
                        )
                    if row.get("final_quote_faithfulness") not in QUOTE_FAITHFULNESS:
                        errors.append(
                            f"{qid}: invalid final_quote_faithfulness {row.get('final_quote_faithfulness')!r}"
                        )
                    if row.get("final_already_addressed") not in ALREADY_ADDRESSED:
                        errors.append(f"{qid}: invalid final_already_addressed {row.get('final_already_addressed')!r}")
                    if not _nonempty_str(row.get("verified_paper_location")):
                        errors.append(f"{qid}: missing verified_paper_location")

                merged_by_id[qid] = row

        missing = [row["queue_id"] for row in q_rows if row["queue_id"] not in merged_by_id]
        if missing:
            errors.append(f"{kind}: missing {len(missing)} queue_ids (first 5: {missing[:5]})")
        if errors:
            raise ValueError(f"Adjudication validation failed for {kind!r}:\n" + "\n".join(errors[:25]))

        ordered_rows = [merged_by_id[row["queue_id"]] for row in q_rows]
        _write_jsonl(adj_dir / f"{kind}_adjudications.jsonl", ordered_rows)

        # Compute confusion / override audit vs LLM Judge
        total = len(ordered_rows)
        if kind == "dedup":
            confirmed = sum(1 for r in ordered_rows if r["final_duplicate_of"] is not None)
            overturned = total - confirmed
            audit["kinds"][kind] = {
                "total": total,
                "confirmed_duplicates": confirmed,
                "overturned_to_canonical": overturned,
                "override_rate": overturned / total if total else 0.0,
                "overturned_queue_ids": [r["queue_id"] for r in ordered_rows if r["final_duplicate_of"] is None],
            }
        elif kind == "recovery":
            transitions = {}
            agreed = 0
            for q_row, a_row in zip(q_rows, ordered_rows):
                jl = q_row["judge_label"]
                fl = a_row["final_label"]
                if jl == fl:
                    agreed += 1
                key = f"{jl} -> {fl}"
                transitions[key] = transitions.get(key, 0) + 1
            audit["kinds"][kind] = {
                "total": total,
                "agreed_with_judge": agreed,
                "overridden": total - agreed,
                "agreement_rate": agreed / total if total else 1.0,
                "override_rate": (total - agreed) / total if total else 0.0,
                "transitions": transitions,
            }
        elif kind == "cwc":
            agree_both_passes = 0
            agree_provisional = 0
            final_counts = {}
            transitions = {}
            for q_row, a_row in zip(q_rows, ordered_rows):
                fl = a_row["final_label"]
                final_counts[fl] = final_counts.get(fl, 0) + 1
                p1, p2 = q_row["pass1_label"], q_row["pass2_label"]
                prov = p1 if p1 == p2 else "Ambiguous"
                if prov == fl:
                    agree_provisional += 1
                if p1 == p2 == fl:
                    agree_both_passes += 1
                key = f"({p1}, {p2}) -> {fl}"
                transitions[key] = transitions.get(key, 0) + 1
            audit["kinds"][kind] = {
                "total": total,
                "agreed_with_symmetric_judge": agree_provisional,
                "symmetric_items": sum(1 for q in q_rows if q["pass1_label"] == q["pass2_label"]),
                "final_label_counts": final_counts,
                "transitions": transitions,
            }
        elif kind == "validity":
            dim_stats = {}
            for dim, j_key, f_key in (
                ("validity", "validity", "final_validity"),
                ("evidence_claim_support", "evidence_claim_support", "final_evidence_claim_support"),
                ("quote_faithfulness", "quote_faithfulness", "final_quote_faithfulness"),
                ("already_addressed", "already_addressed", "final_already_addressed"),
            ):
                agreed = 0
                trans = {}
                for q_row, a_row in zip(q_rows, ordered_rows):
                    jv = q_row["judge_assessment"][j_key]
                    fv = a_row[f_key]
                    if jv == fv:
                        agreed += 1
                    tk = f"{jv} -> {fv}"
                    trans[tk] = trans.get(tk, 0) + 1
                dim_stats[dim] = {
                    "agreed": agreed,
                    "overridden": total - agreed,
                    "override_rate": (total - agreed) / total if total else 0.0,
                    "transitions": trans,
                }
            audit["kinds"][kind] = {"total": total, "dimensions": dim_stats}

    write_json(existing_audit_path, audit)
    return audit
