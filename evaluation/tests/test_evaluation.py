from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from detector.common import load_jsonl, write_json
from detector.provider import BudgetStop
from evaluation.adjudication import (
    apply_adjudications,
    export_adjudication_queues,
    export_adjudication_shards,
    merge_and_validate_adjudications,
)
from evaluation.match import _reconcile_cwc_passes
from evaluation.metrics import (
    compute_cwc,
    compute_recovery,
    compute_validity_and_evidence,
    max_bipartite_matching,
    paper_cluster_bootstrap_ci,
)
from evaluation.provider import EvaluationAPI
from evaluation.schema import (
    derive_evidence_support,
    normalize_validity_payload,
    validate_cwc_payload,
    validate_dedup_payload,
    validate_recovery_payload,
    validate_validity_payload,
)


def _make_fake_response(content, reasoning_tokens=7, reasoning_content="brief"):
    usage = SimpleNamespace(
        model_dump=lambda: {
            "prompt_tokens": 100,
            "completion_tokens": 40,
            "total_tokens": 140,
            "completion_tokens_details": {"reasoning_tokens": reasoning_tokens},
            "prompt_tokens_details": {"cached_tokens": 50},
        }
    )
    msg = SimpleNamespace(content=content, reasoning_content=reasoning_content)
    choice = SimpleNamespace(finish_reason="stop", message=msg)
    return SimpleNamespace(id="req-1", model="ZHIPU/GLM-5.3-Flash", usage=usage, choices=[choice])


class _DummyClient:
    def __init__(self, handler):
        self.calls = []
        self._handler = handler
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        return self._handler(kwargs)


def test_validate_dedup_rules():
    good = {
        "items": [
            {"weakness_id": "W1", "duplicate_of": None, "rationale": "Canonical item."},
            {"weakness_id": "W2", "duplicate_of": "W1", "rationale": "Same flaw as W1."},
            {"weakness_id": "W3", "duplicate_of": None, "rationale": "Distinct issue."},
        ]
    }
    res = validate_dedup_payload(good, ["W1", "W2", "W3"])
    assert res["schema_valid"]
    assert res["canonical_count"] == 2
    assert res["duplicate_count"] == 1

    # Forward ref rejected
    bad_forward = {
        "items": [
            {"weakness_id": "W1", "duplicate_of": "W2", "rationale": "Forward ref."},
            {"weakness_id": "W2", "duplicate_of": None, "rationale": "Canonical."},
        ]
    }
    assert not validate_dedup_payload(bad_forward, ["W1", "W2"])["schema_valid"]

    # Chained duplicate rejected
    bad_chain = {
        "items": [
            {"weakness_id": "W1", "duplicate_of": None, "rationale": "Canonical."},
            {"weakness_id": "W2", "duplicate_of": "W1", "rationale": "Dup of W1."},
            {"weakness_id": "W3", "duplicate_of": "W2", "rationale": "Dup of dup."},
        ]
    }
    assert not validate_dedup_payload(bad_chain, ["W1", "W2", "W3"])["schema_valid"]

    # Self reference rejected
    bad_self = {"items": [{"weakness_id": "W1", "duplicate_of": "W1", "rationale": "Self."}]}
    assert not validate_dedup_payload(bad_self, ["W1"])["schema_valid"]


def test_validate_recovery_and_cwc_and_validity():
    rec_good = {
        "reference_matches": [
            {
                "ref_weakness_id": "r1",
                "best_match_label": "Equivalent",
                "matches": [{"model_weakness_id": "W1", "label": "Equivalent", "rationale": "Exact flaw match."}],
                "summary_rationale": "Matched W1.",
            },
            {
                "ref_weakness_id": "r2",
                "best_match_label": "Different",
                "matches": [],
                "summary_rationale": "Not covered.",
            },
        ]
    }
    assert validate_recovery_payload(rec_good, ["r1", "r2"], ["W1", "W2"])["schema_valid"]

    rec_inconsistent = {
        "reference_matches": [
            {
                "ref_weakness_id": "r1",
                "best_match_label": "Different",
                "matches": [{"model_weakness_id": "W1", "label": "Partial Overlap", "rationale": "Overlap."}],
                "summary_rationale": "Mismatch.",
            }
        ]
    }
    assert not validate_recovery_payload(rec_inconsistent, ["r1"], ["W1"])["schema_valid"]

    cwc_good = {
        "source_matches": [
            {"source_id": "A1", "matches": [{"target_id": "B1", "label": "Partial Overlap", "rationale": "Related."}], "unmatched_reason": None},
            {"source_id": "A2", "matches": [], "unmatched_reason": "No corresponding issue in Review B."},
        ]
    }
    assert validate_cwc_payload(cwc_good, ["A1", "A2"], ["B1"])["schema_valid"]

    val_good = {
        "evaluations": [
            {
                "weakness_id": "W1",
                "validity": "Valid",
                "evidence_claim_support": "supports",
                "quote_faithfulness": "faithful",
                "already_addressed": "no",
                "already_addressed_evidence": None,
                "verified_paper_location": "Section 4.2",
                "rationale": "Grounded.",
            }
        ]
    }
    assert validate_validity_payload(val_good, ["W1"])["schema_valid"]

    val_bad_aa = {
        "evaluations": [
            {
                "weakness_id": "W1",
                "validity": "Valid",
                "evidence_claim_support": "supports",
                "quote_faithfulness": "faithful",
                "already_addressed": "yes",
                "already_addressed_evidence": None,
                "verified_paper_location": "Section 4.2",
                "rationale": "Missing AA evidence.",
            }
        ]
    }
    assert not validate_validity_payload(val_bad_aa, ["W1"])["schema_valid"]


def test_derive_evidence_support_truth_table():
    assert derive_evidence_support("exact", "supports", "faithful") == "exact_quotation"
    assert derive_evidence_support("normalized_only", "supports", "faithful") == "accurate_paraphrase"
    assert derive_evidence_support("not_found", "supports", "faithful") == "accurate_paraphrase"
    assert derive_evidence_support("exact", "insufficient", "faithful") == "insufficient"
    assert derive_evidence_support("exact", "supports", "inaccurate_or_ungrounded") == "insufficient"
    assert derive_evidence_support("exact", "contradicted_or_misquoted", "faithful") == "insufficient"
    assert derive_evidence_support("exact", "uncertain", "faithful") == "uncertain"
    assert derive_evidence_support("missing_quote", "supports", "faithful") == "missing_evidence"
    assert derive_evidence_support("exact", "missing_evidence", "faithful") == "missing_evidence"


def test_bipartite_cwc_and_edge_cases():
    # Many-to-one / complete bipartite capping: 2 O nodes match 1 S node -> max matching = 1
    m, pairs = max_bipartite_matching(["O1", "O2"], ["S1"], [("O1", "S1"), ("O2", "S1")])
    assert m == 1
    assert len(pairs) == 1

    res = compute_cwc(["O1", "O2"], ["S1"], {("O1", "S1"): "Equivalent", ("O2", "S1"): "Equivalent"})
    assert res["strict_matches"] == 1
    assert pytest.approx(res["cwc_strict"], 1e-9) == 2.0 / 3.0

    # Both empty -> 1.0 with flag
    both = compute_cwc([], [], {})
    assert both["both_empty"] is True
    assert both["cwc_strict"] == 1.0

    # One empty -> 0.0 with flag
    one = compute_cwc(["O1"], [], {})
    assert one["one_empty"] is True
    assert one["cwc_strict"] == 0.0


def test_recovery_and_validity_denominators():
    refs = [
        {"ref_weakness_id": "r1", "agreement_validity_1_to_5": 5, "low_agreement_1_to_2": False},
        {"ref_weakness_id": "r2", "agreement_validity_1_to_5": 2, "low_agreement_1_to_2": True},
    ]
    rec = compute_recovery(refs, {"r1": "Partial Overlap", "r2": "Equivalent"})
    assert rec["all"]["strict_rate"] == 0.5
    assert rec["all"]["inclusive_rate"] == 1.0
    assert rec["agreement_ge_3"]["strict_rate"] == 0.0
    assert rec["low_agreement_1_to_2"]["strict_rate"] == 1.0

    rows = [
        {
            "weakness_id": "W1",
            "final_duplicate_of": None,
            "final_validity": "Valid",
            "final_evidence_support": "exact_quotation",
            "final_already_addressed": "yes",
            "matched_to_human_ref": False,
        },
        {
            "weakness_id": "W2",
            "final_duplicate_of": "W1",  # duplicate excluded from denominators
            "final_validity": "Valid",
            "final_evidence_support": "exact_quotation",
            "final_already_addressed": "no",
            "matched_to_human_ref": False,
        },
        {
            "weakness_id": "W3",
            "final_duplicate_of": None,
            "final_validity": "Partially Valid",
            "final_evidence_support": "insufficient",
            "final_already_addressed": "no",
            "matched_to_human_ref": True,
        },
        {
            "weakness_id": "W4",
            "final_duplicate_of": None,
            "final_validity": "Uncertain",  # excluded from determinate denominator
            "final_evidence_support": "uncertain",
            "final_already_addressed": "uncertain",
            "matched_to_human_ref": False,
        },
    ]
    ve = compute_validity_and_evidence(rows)
    assert ve["raw_count"] == 4
    assert ve["duplicate_count"] == 1
    assert ve["canonical_count"] == 3
    assert ve["determinate_validity_count"] == 2
    assert ve["validity_strict_rate"] == 0.5
    assert ve["validity_inclusive_rate"] == 1.0
    assert ve["already_addressed_rate"] == pytest.approx(1.0 / 3.0)
    assert ve["determinate_evidence_count"] == 2
    assert ve["evidence_support_rate"] == 0.5


def test_bootstrap_determinism():
    ci1 = paper_cluster_bootstrap_ci([0.1, -0.05, 0.2, 0.0, 0.15], n_boot=500, seed=20261127)
    ci2 = paper_cluster_bootstrap_ci([0.1, -0.05, 0.2, 0.0, 0.15], n_boot=500, seed=20261127)
    assert ci1 == ci2
    assert ci1["ci95_low"] <= ci1["mean"] <= ci1["ci95_high"]


def test_reconcile_cwc_and_blinded_queue_no_leakage(tmp_path):
    # Create synthetic workspace + frozen paper + evaluation outputs
    orig_md = tmp_path / "Original.md"
    simp_md = tmp_path / "Simplified.md"
    orig_md.write_text("# Intro\nWe evaluate accuracy on ImageNet with ResNet-50 in Section 4.\n", encoding="utf-8")
    simp_md.write_text("# Intro\nWe evaluate accuracy on ImageNet. We use ResNet-50 in Section 4.\n", encoding="utf-8")

    out_root = tmp_path / "eval_out"
    o_w1 = {
        "weakness_id": "W1",
        "title": "Missing baseline",
        "category": "experimental_design_or_evaluation",
        "severity": "major",
        "target_claim_or_component": "ResNet-50 comparison",
        "issue": "Lacks strong baseline.",
        "evidence_quote": "evaluate accuracy on ImageNet",
        "evidence_section": "Section 4",
        "reasoning": "Only ResNet-50 tested.",
        "quote_audit_status": "exact",
    }
    s_w1 = dict(o_w1, title="Weak baseline comparison")

    index = {
        "papers": [
            {
                "paper_id": "P1",
                "title": "Test Paper",
                "original_path": "Original.md",
                "simplified_path": "Simplified.md",
                "ref_weaknesses": [
                    {
                        "ref_weakness_id": "r1",
                        "span": "Missing strong baseline comparison on ImageNet.",
                        "target_claims": ["ResNet-50 claim"],
                        "types": {"insufficient": True},
                        "agreement_validity_1_to_5": 5,
                        "low_agreement_1_to_2": False,
                    }
                ],
            }
        ],
        "runs": [
            {
                "run_id": "qwen:P1:O-D1",
                "provider": "qwen",
                "paper_id": "P1",
                "title": "Test Paper",
                "condition": "O-D1",
                "variant": "O",
                "detector": "D1",
                "ok": True,
                "weaknesses": [o_w1],
            },
            {
                "run_id": "qwen:P1:S-D1",
                "provider": "qwen",
                "paper_id": "P1",
                "title": "Test Paper",
                "condition": "S-D1",
                "variant": "S",
                "detector": "D1",
                "ok": True,
                "weaknesses": [s_w1],
            },
        ],
        "pairs": [
            {
                "pair_id": "qwen:P1:D1",
                "provider": "qwen",
                "paper_id": "P1",
                "title": "Test Paper",
                "detector": "D1",
                "o_condition": "O-D1",
                "s_condition": "S-D1",
                "complete": True,
            }
        ],
        "total_ok_runs": 2,
        "complete_pair_counts": {"qwen": {"D1": 1, "D2": 0}},
    }

    for cond in ("O-D1", "S-D1"):
        write_json(
            out_root / "dedup" / "qwen" / "P1" / f"{cond}.json",
            {
                "error": None,
                "schema_audit": {"schema_valid": True},
                "payload": {"items": [{"weakness_id": "W1", "duplicate_of": None, "rationale": "Unique."}]},
            },
        )
        write_json(
            out_root / "recovery" / "qwen" / "P1" / f"{cond}.json",
            {
                "error": None,
                "schema_audit": {"schema_valid": True},
                "payload": {
                    "reference_matches": [
                        {
                            "ref_weakness_id": "r1",
                            "best_match_label": "Partial Overlap",
                            "matches": [{"model_weakness_id": "W1", "label": "Partial Overlap", "rationale": "Overlap."}],
                            "summary_rationale": "Partial.",
                        }
                    ]
                },
            },
        )
        write_json(
            out_root / "validity" / "qwen" / "P1" / f"{cond}.json",
            {
                "error": None,
                "schema_audit": {"schema_valid": True},
                "evaluations": [
                    {
                        "weakness_id": "W1",
                        "validity": "Invalid" if cond == "S-D1" else "Valid",
                        "evidence_claim_support": "supports",
                        "quote_faithfulness": "faithful",
                        "already_addressed": "no",
                        "already_addressed_evidence": None,
                        "verified_paper_location": "Section 4",
                        "quote_audit_status": "exact",
                        "derived_evidence_support": "exact_quotation",
                        "rationale": "Check.",
                    }
                ],
            },
        )

    fwd = {"source_matches": [{"source_id": "A1", "matches": [{"target_id": "B1", "label": "Partial Overlap", "rationale": "Overlap."}], "unmatched_reason": None}]}
    bwd = {"source_matches": [{"source_id": "A1", "matches": [], "unmatched_reason": "Missed back."}]}
    reconciled, sym = _reconcile_cwc_passes(
        ["W1"], ["W1"], fwd, bwd, {"A1": "W1"}, {"B1": "W1"}, {"A1": "W1"}, {"B1": "W1"}
    )
    assert len(reconciled) == 1
    assert reconciled[0]["directional_agree"] is False
    assert reconciled[0]["needs_adjudication"] is True
    write_json(
        out_root / "cwc" / "qwen" / "P1" / "D1.json",
        {
            "error": None,
            "schema_audit": {"schema_valid": True},
            "o_canonical_ids": ["W1"],
            "s_canonical_ids": ["W1"],
            "reconciled_pairs": reconciled,
            "symmetry_summary": sym,
        },
    )

    summary = export_adjudication_queues({"seed": 20261127}, index, out_root, root=tmp_path)
    assert summary["queues"]["cwc_queue_blinded"] == 1
    assert summary["queues"]["recovery_queue_blinded"] == 2
    assert summary["queues"]["validity_queue_blinded"] == 1

    # Strict blinding assertion: no condition/provider/detector metadata leaked into blinded JSONLs
    forbidden_tokens = ("o-d1", "s-d1", "original", "simplified", "deepseek", "qwen")
    for fn in ("cwc_queue_blinded.jsonl", "recovery_queue_blinded.jsonl", "validity_queue_blinded.jsonl"):
        text_lower = (out_root / "adjudication" / fn).read_text(encoding="utf-8").lower()
        for tok in forbidden_tokens:
            assert tok not in text_lower, f"Blinding leak {tok!r} in {fn}"

    # Apply sample adjudication and verify merge preserves judge & final labels
    (out_root / "adjudication" / "cwc_adjudications.jsonl").write_text(
        json.dumps({"queue_id": "CWC-0001", "final_label": "Equivalent", "adjudicator_id": "AI-agent:test", "rationale": "Same."}) + "\n",
        encoding="utf-8",
    )
    applied = apply_adjudications({"seed": 20261127}, index, out_root)
    assert applied["applied_adjudications"]["cwc"] == 1
    cwc_rows = load_jsonl(out_root / "tables" / "cwc_match_table.jsonl")
    assert cwc_rows[0]["final_label"] == "Equivalent"
    assert cwc_rows[0]["adjudication_status"] == "ai_agent_adjudicated"


def test_evaluation_api_reasoning_effort_and_budget(tmp_path):
    cfg = {
        "name": "glm_flash",
        "model": "ZHIPU/GLM-5.3-Flash",
        "temperature": 0,
        "reasoning_effort": "low",
        "max_tokens": 256,
        "timeout_seconds": 30,
        "max_retries": 1,
        "response_format": {"type": "json_object"},
        "prices_cny_per_million": {"input_hit": 0.5, "input_miss": 1.0, "output": 4.0},
    }
    client = _DummyClient(lambda kw: _make_fake_response('{"ok": true}', reasoning_tokens=3))
    api = EvaluationAPI(cfg, tmp_path / "ledger", budget_cny=1.0, client=client, sleep=lambda _: None)
    rec = api.call([{"role": "user", "content": "hi"}], meta={"task": "smoke"})
    assert rec["error"] is None
    assert rec["reasoning_tokens"] == 3
    assert client.calls[0]["reasoning_effort"] == "low"
    rows = load_jsonl(tmp_path / "ledger" / "requests.jsonl")
    assert [r["event"] for r in rows] == ["reserve", "settle"]
    assert rows[1]["reasoning_tokens"] == 3

    # Pre-connect socket failure charges 0.0 CNY
    class APIConnectionError(Exception):
        pass

    err_inner = PermissionError(10013, "blocked")
    err_inner.winerror = 10013
    exc = APIConnectionError("Connection error.")
    exc.__cause__ = err_inner
    fail_client = _DummyClient(lambda kw: (_ for _ in ()).throw(exc))
    api_fail = EvaluationAPI(cfg, tmp_path / "ledger2", budget_cny=1.0, client=fail_client, sleep=lambda _: None)
    rec2 = api_fail.call([{"role": "user", "content": "hi"}])
    assert rec2["estimated_cost_cny"] == 0.0
    assert rec2["error_detail"] == "pre_connect_local_blocked"
    assert len(fail_client.calls) == 1  # fail fast without burning retries

    # Budget exhaustion raises BudgetStop cleanly
    api_tiny = EvaluationAPI(cfg, tmp_path / "ledger3", budget_cny=0.0001, client=client, sleep=lambda _: None)
    with pytest.raises(BudgetStop):
        api_tiny.call([{"role": "user", "content": "hi"}])


def test_normalize_validity_payload():
    clean = {
        "evaluations": [
            {
                "weakness_id": "W1",
                "validity": "Valid",
                "evidence_claim_support": "supports",
                "quote_faithfulness": "faithful",
                "already_addressed": "no",
                "already_addressed_evidence": None,
                "verified_paper_location": "Section 3",
                "rationale": "Exact match.",
            }
        ]
    }
    norm_clean, notes_clean = normalize_validity_payload(clean)
    assert notes_clean == []
    assert norm_clean == clean

    messy = {
        "evaluations": [
            {
                "weakness_id": "W1",
                "validity": "Valid",
                "evidence_claim_support": "supports",
                "quote_faithfulness": "faithful",
                "already_addressed": "no",
                "already_addressed_evidence": None,
                "verified_paper_location": "Section 4.1",
                "rationel": "Typo key rationale.",
            },
            {
                "weakness_id": "W2",
                "validity": "Partially Valid",
                "evidence_claim_support": "supports",
                "quote_faithfulness": "faithful",
                "already_addressed": "partially mitigated in Table 2 but ablation missing",
                "verified_paper_location": None,
                "rationalae": "Another typo.",
            },
            {
                "weakness_id": "W3",
                "validity": "Partially Valid",
                "evidence_claim_support": "supports",
                "quote_faithfulness": "faithful",
                "already_addressed": None,
                "verified_paper_location": "Section 3.2",
                "reasoning": "Recovered from reasoning.",
            },
        ]
    }
    norm_messy, notes_messy = normalize_validity_payload(messy)
    assert len(notes_messy) >= 6
    assert validate_validity_payload(norm_messy, ["W1", "W2", "W3"])["schema_valid"]
    e1, e2, e3 = norm_messy["evaluations"]
    assert e1["rationale"] == "Typo key rationale."
    assert e2["already_addressed"] == "uncertain"
    assert e2["raw_already_addressed"].startswith("partially mitigated")
    assert e2["already_addressed_evidence"].startswith("partially mitigated")
    assert e2["verified_paper_location"] == "unlocated_in_raw_json"
    assert e3["already_addressed"] == "uncertain"
    assert e3["raw_already_addressed"] is None
    assert e3["rationale"] == "Recovered from reasoning."


def test_export_shards_and_merge_validation(tmp_path):
    out_root = tmp_path / "eval_out"
    adj_dir = out_root / "adjudication"
    adj_dir.mkdir(parents=True, exist_ok=True)
    # Create synthetic recovery and dedup queues
    (adj_dir / "dedup_queue.jsonl").write_text(
        json.dumps({"queue_id": "D-1", "proposed_duplicate_of": "W1"}) + "\n", encoding="utf-8"
    )
    rec_rows = [
        {"queue_id": f"REC-{i:04d}", "judge_label": "Partial Overlap" if i < 5 else "Equivalent"}
        for i in range(1, 7)
    ]
    (adj_dir / "recovery_queue_blinded.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rec_rows), encoding="utf-8"
    )
    (adj_dir / "cwc_queue_blinded.jsonl").write_text("", encoding="utf-8")
    (adj_dir / "validity_queue_blinded.jsonl").write_text("", encoding="utf-8")

    manifest = export_adjudication_shards(out_root, cwc_shards=1, recovery_shards=2, validity_shards=1)
    assert manifest["recovery"]["total"] == 6
    assert [s["count"] for s in manifest["recovery"]["shards"]] == [3, 3]

    shards_dir = adj_dir / "shards"
    (shards_dir / "dedup_adjudications_shard_1.jsonl").write_text(
        json.dumps({"queue_id": "D-1", "final_duplicate_of": None, "adjudicator_id": "AI-agent:t", "rationale": "Distinct."}) + "\n",
        encoding="utf-8",
    )
    for s_idx, ids in [(1, ["REC-0001", "REC-0002", "REC-0003"]), (2, ["REC-0004", "REC-0005", "REC-0006"])]:
        rows = [
            {"queue_id": qid, "final_label": "Different" if qid == "REC-0001" else "Partial Overlap", "adjudicator_id": "AI-agent:t", "rationale": "Checked."}
            for qid in ids
        ]
        (shards_dir / f"recovery_adjudications_shard_{s_idx}.jsonl").write_text(
            "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8"
        )

    audit = merge_and_validate_adjudications(out_root, kinds=("dedup", "recovery"))
    assert audit["kinds"]["dedup"]["overturned_to_canonical"] == 1
    assert audit["kinds"]["recovery"]["total"] == 6
    assert audit["kinds"]["recovery"]["transitions"]["Partial Overlap -> Different"] == 1

    # Invalid enum rejected
    (shards_dir / "dedup_adjudications_shard_1.jsonl").write_text(
        json.dumps({"queue_id": "D-1", "final_duplicate_of": "W99", "adjudicator_id": "AI-agent:t", "rationale": "Bad."}) + "\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="final_duplicate_of"):
        merge_and_validate_adjudications(out_root, kinds=("dedup",))


