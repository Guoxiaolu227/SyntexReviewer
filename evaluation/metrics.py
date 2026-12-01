"""Protocol-exact metric computations, bipartite CWC, paper-cluster bootstrap CIs, and D2 stage drift."""
from __future__ import annotations

import math
import random
from pathlib import Path

from detector.common import CONDITIONS, load_json, load_jsonl, utc_now, write_json

from .match import _is_valid_result


def max_bipartite_matching(left_ids, right_ids, edges):
    """Exact Kuhn maximum-cardinality bipartite matching ensuring 1-to-1 CWC Dice capping."""
    left_list = list(left_ids)
    right_set = set(right_ids)
    adj = {lid: [] for lid in left_list}
    for l_id, r_id in sorted(set(edges)):
        if l_id in adj and r_id in right_set:
            adj[l_id].append(r_id)

    match_right = {}

    def _dfs(u, seen):
        for v in adj[u]:
            if v in seen:
                continue
            seen.add(v)
            if v not in match_right or _dfs(match_right[v], seen):
                match_right[v] = u
                return True
        return False

    for u in left_list:
        _dfs(u, set())

    matched_pairs = sorted((u, v) for v, u in match_right.items())
    return len(matched_pairs), matched_pairs


def compute_cwc(o_canonical_ids, s_canonical_ids, pair_labels):
    """Compute strict (Equivalent) and inclusive (Equivalent+Partial Overlap) CWC Dice scores."""
    o_ids = list(o_canonical_ids)
    s_ids = list(s_canonical_ids)
    n_o, n_s = len(o_ids), len(s_ids)
    both_empty = n_o == 0 and n_s == 0
    one_empty = (n_o == 0) ^ (n_s == 0)

    if both_empty:
        return {
            "cwc_strict": 1.0,
            "cwc_inclusive": 1.0,
            "both_empty": True,
            "one_empty": False,
            "o_count": 0,
            "s_count": 0,
            "strict_matches": 0,
            "inclusive_matches": 0,
            "strict_matched_pairs": [],
            "inclusive_matched_pairs": [],
            "o_only_strict_ids": [],
            "s_only_strict_ids": [],
            "ambiguous_pair_count": 0,
        }
    if one_empty:
        return {
            "cwc_strict": 0.0,
            "cwc_inclusive": 0.0,
            "both_empty": False,
            "one_empty": True,
            "o_count": n_o,
            "s_count": n_s,
            "strict_matches": 0,
            "inclusive_matches": 0,
            "strict_matched_pairs": [],
            "inclusive_matched_pairs": [],
            "o_only_strict_ids": list(o_ids),
            "s_only_strict_ids": list(s_ids),
            "ambiguous_pair_count": 0,
        }

    strict_edges = []
    inclusive_edges = []
    ambiguous_count = 0
    for (o_id, s_id), lbl in pair_labels.items():
        if lbl == "Equivalent":
            strict_edges.append((o_id, s_id))
            inclusive_edges.append((o_id, s_id))
        elif lbl == "Partial Overlap":
            inclusive_edges.append((o_id, s_id))
        elif lbl == "Ambiguous":
            ambiguous_count += 1

    m_strict, strict_pairs = max_bipartite_matching(o_ids, s_ids, strict_edges)
    m_incl, incl_pairs = max_bipartite_matching(o_ids, s_ids, inclusive_edges)
    matched_o_strict = {o for o, _ in strict_pairs}
    matched_s_strict = {s for _, s in strict_pairs}
    denom = n_o + n_s
    return {
        "cwc_strict": (2.0 * m_strict) / denom,
        "cwc_inclusive": (2.0 * m_incl) / denom,
        "both_empty": False,
        "one_empty": False,
        "o_count": n_o,
        "s_count": n_s,
        "strict_matches": m_strict,
        "inclusive_matches": m_incl,
        "strict_matched_pairs": strict_pairs,
        "inclusive_matched_pairs": incl_pairs,
        "o_only_strict_ids": [oid for oid in o_ids if oid not in matched_o_strict],
        "s_only_strict_ids": [sid for sid in s_ids if sid not in matched_s_strict],
        "ambiguous_pair_count": ambiguous_count,
    }


def compute_recovery(ref_weaknesses, ref_best_labels):
    """Compute strict and inclusive Human Weakness Recovery overall and stratified by agreement."""
    def _slice_stats(refs):
        n = len(refs)
        if n == 0:
            return {"n": 0, "strict_hits": 0, "inclusive_hits": 0, "strict_rate": None, "inclusive_rate": None}
        strict_hits = sum(1 for rw in refs if ref_best_labels.get(rw["ref_weakness_id"]) == "Equivalent")
        incl_hits = sum(
            1 for rw in refs if ref_best_labels.get(rw["ref_weakness_id"]) in {"Equivalent", "Partial Overlap"}
        )
        return {
            "n": n,
            "strict_hits": strict_hits,
            "inclusive_hits": incl_hits,
            "strict_rate": strict_hits / n,
            "inclusive_rate": incl_hits / n,
        }

    agr_ge_3 = [rw for rw in ref_weaknesses if not rw.get("low_agreement_1_to_2")]
    agr_1_2 = [rw for rw in ref_weaknesses if rw.get("low_agreement_1_to_2")]
    return {
        "all": _slice_stats(ref_weaknesses),
        "agreement_ge_3": _slice_stats(agr_ge_3),
        "low_agreement_1_to_2": _slice_stats(agr_1_2),
    }


def compute_validity_and_evidence(all_run_weaknesses):
    """Compute protocol Validity Rate, Evidence Support Rate, duplicates, already_addressed, and novel stats."""
    duplicates = [w for w in all_run_weaknesses if w.get("final_duplicate_of") is not None]
    canonical = [w for w in all_run_weaknesses if w.get("final_duplicate_of") is None]

    val_counts = {"Valid": 0, "Partially Valid": 0, "Invalid": 0, "Uncertain": 0}
    ev_counts = {
        "exact_quotation": 0,
        "accurate_paraphrase": 0,
        "insufficient": 0,
        "uncertain": 0,
        "missing_evidence": 0,
    }
    aa_counts = {"yes": 0, "no": 0, "uncertain": 0}
    novel_counts = {"Valid": 0, "Partially Valid": 0, "Invalid": 0, "Uncertain": 0, "total": 0}

    for w in canonical:
        v = w.get("final_validity", "Uncertain")
        val_counts[v] = val_counts.get(v, 0) + 1
        es = w.get("final_evidence_support", "uncertain")
        ev_counts[es] = ev_counts.get(es, 0) + 1
        aa = w.get("final_already_addressed", "uncertain")
        aa_counts[aa] = aa_counts.get(aa, 0) + 1
        if not w.get("matched_to_human_ref"):
            novel_counts["total"] += 1
            novel_counts[v] = novel_counts.get(v, 0) + 1

    det_val = val_counts["Valid"] + val_counts["Partially Valid"] + val_counts["Invalid"]
    det_ev = ev_counts["exact_quotation"] + ev_counts["accurate_paraphrase"] + ev_counts["insufficient"]
    supporting_ev = ev_counts["exact_quotation"] + ev_counts["accurate_paraphrase"]

    return {
        "raw_count": len(all_run_weaknesses),
        "duplicate_count": len(duplicates),
        "canonical_count": len(canonical),
        "validity_counts": val_counts,
        "determinate_validity_count": det_val,
        "validity_strict_rate": val_counts["Valid"] / det_val if det_val else None,
        "validity_inclusive_rate": (val_counts["Valid"] + val_counts["Partially Valid"]) / det_val if det_val else None,
        "uncertain_validity_rate": val_counts["Uncertain"] / len(canonical) if canonical else None,
        "evidence_support_counts": ev_counts,
        "determinate_evidence_count": det_ev,
        "evidence_support_rate": supporting_ev / det_ev if det_ev else None,
        "exact_quotation_rate_of_determinate": ev_counts["exact_quotation"] / det_ev if det_ev else None,
        "already_addressed_counts": aa_counts,
        "already_addressed_rate": aa_counts["yes"] / len(canonical) if canonical else None,
        "novel_unmatched_counts": novel_counts,
    }


def compute_type_diversity(canonical_weaknesses):
    counts = {}
    for w in canonical_weaknesses:
        cat = w.get("category") or "unknown"
        counts[cat] = counts.get(cat, 0) + 1
    total = sum(counts.values())
    entropy = 0.0
    if total > 0:
        for n in counts.values():
            p = n / total
            if p > 0:
                entropy -= p * math.log2(p)
    return {"distinct_categories": len(counts), "shannon_entropy_bits": entropy, "category_counts": counts}


def paper_cluster_bootstrap_ci(values, n_boot=10000, seed=20261127):
    """Deterministic percentile 95% CI resampling paper-level observations."""
    clean = [float(v) for v in values if v is not None]
    n = len(clean)
    if n == 0:
        return {"n": 0, "mean": None, "ci95_low": None, "ci95_high": None}
    mean_val = sum(clean) / n
    if n == 1:
        return {"n": 1, "mean": mean_val, "ci95_low": mean_val, "ci95_high": mean_val}
    rng = random.Random(seed)
    means = []
    for _ in range(n_boot):
        sample = [clean[rng.randrange(n)] for _ in range(n)]
        means.append(sum(sample) / n)
    means.sort()
    lo_idx = int(0.025 * (n_boot - 1))
    hi_idx = int(0.975 * (n_boot - 1))
    return {"n": n, "mean": mean_val, "ci95_low": means[lo_idx], "ci95_high": means[hi_idx]}


def compute_all_metrics(cfg, index, output_root, output_name="metrics_report.json"):
    """Compute paper-level metrics, paired S-O deltas, version-stratified aggregates, and D2 stage drift."""
    output_root = Path(output_root)
    tables_dir = output_root / "tables"
    seed = int(cfg.get("seed", 20261127))

    papers_by_id = {p["paper_id"]: p for p in index["papers"]}

    # Load adjudicated tables when available, falling back to raw evaluation outputs
    w_table_path = tables_dir / "weakness_adjudication_table.jsonl"
    r_table_path = tables_dir / "recovery_match_table.jsonl"
    c_table_path = tables_dir / "cwc_match_table.jsonl"

    weakness_rows = load_jsonl(w_table_path)
    recovery_rows = load_jsonl(r_table_path)
    cwc_rows = load_jsonl(c_table_path)

    rows_by_run = {}
    for row in weakness_rows:
        rows_by_run.setdefault(row["run_id"], []).append(row)

    # Best label per (run_id, ref_weakness_id)
    rec_best_by_run = {}
    for row in recovery_rows:
        run_id = row["run_id"]
        rid = row["ref_weakness_id"]
        lbl = row["final_label"]
        rank = {"Different": 0, "Partial Overlap": 1, "Equivalent": 2, "Ambiguous": 0}.get(lbl, 0)
        cur = rec_best_by_run.setdefault(run_id, {}).get(rid)
        cur_rank = {"Different": 0, "Partial Overlap": 1, "Equivalent": 2, "Ambiguous": 0}.get(cur, 0)
        if rank > cur_rank:
            rec_best_by_run[run_id][rid] = lbl

    # CWC pair labels per pair_id
    cwc_labels_by_pair = {}
    for row in cwc_rows:
        cwc_labels_by_pair.setdefault(row["pair_id"], {})[(row["o_weakness_id"], row["s_weakness_id"])] = row["final_label"]

    run_metrics = []
    run_metric_by_id = {}
    for run in index["runs"]:
        if not run["ok"]:
            run_metrics.append(
                {
                    "run_id": run["run_id"],
                    "provider": run["provider"],
                    "paper_id": run["paper_id"],
                    "condition": run["condition"],
                    "variant": run["variant"],
                    "detector": run["detector"],
                    "ok": False,
                    "error": run.get("error"),
                }
            )
            continue
        rid = run["run_id"]
        r_ws = rows_by_run.get(rid, [])
        paper_rec = papers_by_id[run["paper_id"]]
        rec_stats = compute_recovery(paper_rec["ref_weaknesses"], rec_best_by_run.get(rid, {}))
        val_stats = compute_validity_and_evidence(r_ws)
        canonical_ws = [w for w in r_ws if w.get("final_duplicate_of") is None]
        div_stats = compute_type_diversity(canonical_ws)
        entry = {
            "run_id": rid,
            "provider": run["provider"],
            "paper_id": run["paper_id"],
            "condition": run["condition"],
            "variant": run["variant"],
            "detector": run["detector"],
            "version_overlap_tier": paper_rec.get("version_overlap_tier"),
            "five_gram_release_coverage": paper_rec.get("five_gram_release_coverage"),
            "ok": True,
            "recovery": rec_stats,
            "validity_and_evidence": val_stats,
            "type_diversity": div_stats,
            "stage_summary": run.get("stage_summary"),
        }
        run_metrics.append(entry)
        run_metric_by_id[rid] = entry

    pair_metrics = []
    for pr in index["pairs"]:
        if not pr["complete"]:
            pair_metrics.append(
                {
                    "pair_id": pr["pair_id"],
                    "provider": pr["provider"],
                    "paper_id": pr["paper_id"],
                    "detector": pr["detector"],
                    "complete": False,
                    "o_error": pr.get("o_error"),
                    "s_error": pr.get("s_error"),
                }
            )
            continue

        o_run_id = f"{pr['provider']}:{pr['paper_id']}:{pr['o_condition']}"
        s_run_id = f"{pr['provider']}:{pr['paper_id']}:{pr['s_condition']}"
        o_m = run_metric_by_id[o_run_id]
        s_m = run_metric_by_id[s_run_id]
        cp = output_root / "cwc" / pr["provider"] / pr["paper_id"] / f"{pr['detector']}.json"
        cdata = load_json(cp) if _is_valid_result(cp) else {}
        o_canon = [
            w["weakness_id"] for w in rows_by_run.get(o_run_id, []) if w.get("final_duplicate_of") is None
        ] or (cdata.get("o_canonical_ids") or [])
        s_canon = [
            w["weakness_id"] for w in rows_by_run.get(s_run_id, []) if w.get("final_duplicate_of") is None
        ] or (cdata.get("s_canonical_ids") or [])
        cwc_res = compute_cwc(o_canon, s_canon, cwc_labels_by_pair.get(pr["pair_id"], {}))

        # O-only vs S-only validity breakdown (non-strict-matched canonical items)
        o_only_set = set(cwc_res["o_only_strict_ids"])
        s_only_set = set(cwc_res["s_only_strict_ids"])
        o_only_ws = [w for w in rows_by_run.get(o_run_id, []) if w["weakness_id"] in o_only_set]
        s_only_ws = [w for w in rows_by_run.get(s_run_id, []) if w["weakness_id"] in s_only_set]

        def _delta(s_val, o_val):
            return (s_val - o_val) if (s_val is not None and o_val is not None) else None

        deltas = {
            "canonical_count": s_m["validity_and_evidence"]["canonical_count"] - o_m["validity_and_evidence"]["canonical_count"],
            "recovery_strict": _delta(s_m["recovery"]["all"]["strict_rate"], o_m["recovery"]["all"]["strict_rate"]),
            "recovery_inclusive": _delta(s_m["recovery"]["all"]["inclusive_rate"], o_m["recovery"]["all"]["inclusive_rate"]),
            "recovery_ge3_strict": _delta(
                s_m["recovery"]["agreement_ge_3"]["strict_rate"], o_m["recovery"]["agreement_ge_3"]["strict_rate"]
            ),
            "validity_strict": _delta(
                s_m["validity_and_evidence"]["validity_strict_rate"],
                o_m["validity_and_evidence"]["validity_strict_rate"],
            ),
            "validity_inclusive": _delta(
                s_m["validity_and_evidence"]["validity_inclusive_rate"],
                o_m["validity_and_evidence"]["validity_inclusive_rate"],
            ),
            "evidence_support": _delta(
                s_m["validity_and_evidence"]["evidence_support_rate"],
                o_m["validity_and_evidence"]["evidence_support_rate"],
            ),
            "already_addressed_rate": _delta(
                s_m["validity_and_evidence"]["already_addressed_rate"],
                o_m["validity_and_evidence"]["already_addressed_rate"],
            ),
            "distinct_categories": _delta(
                s_m["type_diversity"]["distinct_categories"],
                o_m["type_diversity"]["distinct_categories"],
            ),
        }

        d2_drift = None
        if pr["detector"] == "D2" and o_m.get("stage_summary") and s_m.get("stage_summary"):
            oss, sss = o_m["stage_summary"], s_m["stage_summary"]
            d2_drift = {
                "o_stage1_claims": oss.get("stage1_claim_count"),
                "s_stage1_claims": sss.get("stage1_claim_count"),
                "delta_stage1_claims": (sss.get("stage1_claim_count") or 0) - (oss.get("stage1_claim_count") or 0),
                "o_stage2_candidates": oss.get("stage2_candidate_count"),
                "s_stage2_candidates": sss.get("stage2_candidate_count"),
                "delta_stage2_candidates": (sss.get("stage2_candidate_count") or 0) - (oss.get("stage2_candidate_count") or 0),
                "o_stage3_verdicts": oss.get("stage3_verdict_counts"),
                "s_stage3_verdicts": sss.get("stage3_verdict_counts"),
                "o_stage3_final": oss.get("stage3_final_weakness_count"),
                "s_stage3_final": sss.get("stage3_final_weakness_count"),
                "delta_stage3_final": (sss.get("stage3_final_weakness_count") or 0) - (oss.get("stage3_final_weakness_count") or 0),
            }

        paper_rec = papers_by_id[pr["paper_id"]]
        pair_metrics.append(
            {
                "pair_id": pr["pair_id"],
                "provider": pr["provider"],
                "paper_id": pr["paper_id"],
                "detector": pr["detector"],
                "complete": True,
                "five_gram_release_coverage": paper_rec.get("five_gram_release_coverage"),
                "version_overlap_tier": paper_rec.get("version_overlap_tier"),
                "cwc": cwc_res,
                "o_only_validity": compute_validity_and_evidence(o_only_ws),
                "s_only_validity": compute_validity_and_evidence(s_only_ws),
                "deltas_s_minus_o": deltas,
                "d2_stage_drift": d2_drift,
            }
        )

    # Aggregate paired summaries + version-overlap stratifications (P1 #5)
    strata = {
        "all_complete": lambda pm: True,
        "coverage_ge_50": lambda pm: (pm.get("five_gram_release_coverage") or 0.0) >= 0.50,
        "coverage_ge_70": lambda pm: (pm.get("five_gram_release_coverage") or 0.0) >= 0.70,
        "coverage_lt_50": lambda pm: (pm.get("five_gram_release_coverage") or 0.0) < 0.50,
    }
    aggregates = {}
    for prov in cfg["detector_providers"]:
        aggregates[prov] = {}
        for det in ("D1", "D2"):
            complete_pms = [pm for pm in pair_metrics if pm["complete"] and pm["provider"] == prov and pm["detector"] == det]
            det_agg = {}
            for s_name, pred in strata.items():
                sub = [pm for pm in complete_pms if pred(pm)]
                cwc_strict_vals = [pm["cwc"]["cwc_strict"] for pm in sub]
                cwc_incl_vals = [pm["cwc"]["cwc_inclusive"] for pm in sub]
                delta_keys = (
                    "canonical_count",
                    "recovery_strict",
                    "recovery_inclusive",
                    "recovery_ge3_strict",
                    "validity_strict",
                    "validity_inclusive",
                    "evidence_support",
                    "already_addressed_rate",
                    "distinct_categories",
                )
                delta_summary = {
                    dk: paper_cluster_bootstrap_ci([pm["deltas_s_minus_o"][dk] for pm in sub], seed=seed)
                    for dk in delta_keys
                }
                # Condition-level pooled O and S summaries across the stratum's complete pairs
                o_ws_pool = []
                s_ws_pool = []
                o_only_pool = []
                s_only_pool = []
                for pm in sub:
                    o_rid = f"{prov}:{pm['paper_id']}:O-{det}"
                    s_rid = f"{prov}:{pm['paper_id']}:S-{det}"
                    o_ws_pool.extend(rows_by_run.get(o_rid, []))
                    s_ws_pool.extend(rows_by_run.get(s_rid, []))
                    o_only_set = set(pm["cwc"]["o_only_strict_ids"])
                    s_only_set = set(pm["cwc"]["s_only_strict_ids"])
                    o_only_pool.extend(w for w in rows_by_run.get(o_rid, []) if w["weakness_id"] in o_only_set)
                    s_only_pool.extend(w for w in rows_by_run.get(s_rid, []) if w["weakness_id"] in s_only_set)

                det_agg[s_name] = {
                    "n_complete_pairs": len(sub),
                    "paper_ids": [pm["paper_id"] for pm in sub],
                    "cwc_strict": paper_cluster_bootstrap_ci(cwc_strict_vals, seed=seed),
                    "cwc_inclusive": paper_cluster_bootstrap_ci(cwc_incl_vals, seed=seed),
                    "deltas_s_minus_o": delta_summary,
                    "pooled_o": compute_validity_and_evidence(o_ws_pool),
                    "pooled_s": compute_validity_and_evidence(s_ws_pool),
                    "pooled_o_only": compute_validity_and_evidence(o_only_pool),
                    "pooled_s_only": compute_validity_and_evidence(s_only_pool),
                }
            aggregates[prov][det] = det_agg

    report = {
        "schema_version": 1,
        "generated_at": utc_now(),
        "run_tag": cfg["run_tag"],
        "n_papers": index["n_papers"],
        "total_ok_runs": index["total_ok_runs"],
        "total_failed_runs": index["total_failed_runs"],
        "complete_pair_counts": index["complete_pair_counts"],
        "failed_runs": [r for r in run_metrics if not r["ok"]],
        "incomplete_pairs": [pm for pm in pair_metrics if not pm["complete"]],
        "aggregates": aggregates,
        "pair_metrics": pair_metrics,
        "run_metrics": run_metrics,
    }
    write_json(output_root / output_name, report)
    return report
