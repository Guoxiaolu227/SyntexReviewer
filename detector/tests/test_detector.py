import json
import types
from pathlib import Path

import pytest

from detector.common import (load_prompt_template, randomize_paper_conditions, render_user_prompt, sha256_bytes,
                             sha256_text, write_json)
from detector.d1 import run_d1
from detector.provider import BudgetStop, DetectorAPI, FatalAPI, resolve_api_key, usage_cost
from detector.schema import audit_evidence_quotes, parse_json_content, validate_weaknesses_payload

ROOT = Path(__file__).resolve().parents[2]
SECRET = "sk-test-SECRET-VALUE-123"


def weakness(wid="W1", **over):
    base = {"weakness_id": wid, "title": "t", "category": "methodology_flaw", "severity": "major",
            "target_claim_or_component": "c", "issue": "i", "evidence_quote": "alpha beta", "evidence_section": "s",
            "reasoning": "r"}
    base.update(over)
    return base


class ApiError(Exception):
    def __init__(self, status):
        super().__init__("boom " + SECRET)
        self.status_code = status


class FakeClient:
    """Scripted chat.completions.create; each script item is a dict (response) or Exception (raised)."""

    def __init__(self, script):
        self.script, self.calls = list(script), []
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        self.calls.append(kwargs)
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        content = item.get("content", json.dumps({"weaknesses": [weakness()]}))
        message = types.SimpleNamespace(content=content)
        usage = types.SimpleNamespace(model_dump=lambda: item.get("usage", {"prompt_tokens": 1000, "completion_tokens": 200}))
        return types.SimpleNamespace(id="req-1", model=item.get("model", "resp-model"), usage=usage,
                                     choices=[types.SimpleNamespace(message=message, finish_reason=item.get("finish", "stop"))])


CFG = {"provider": "x", "model": "m", "temperature": 0, "max_tokens": 100, "max_retries": 2,
       "response_format": {"type": "json_object"}, "extra_body": {"enable_thinking": False},
       "prices_cny_per_million": {"input_hit": 0.1, "input_miss": 1.0, "output": 2.0}}
MSGS = [{"role": "user", "content": "hi"}]


def test_prompt_loader_and_sha_stability():
    path = ROOT / "prompts/d1_oneshot_v2.1.txt"
    system, user, sha = load_prompt_template(path)
    assert sha == sha256_bytes(path.read_bytes())
    assert load_prompt_template(path)[2] == sha
    assert "evidence_quote" in system and "{manuscript_text}" in user
    rendered = render_user_prompt(user, "P1", "A {title} test", "text with {braces} {paper_id}")
    assert "A {title} test" in rendered and "{manuscript_text}" not in rendered


def test_prompt_v2_contains_neurips_verbatim_and_quote_rules():
    system, _, _ = load_prompt_template(ROOT / "prompts/d1_oneshot_v2.1.txt")
    for phrase in ("Is the submission technically sound?",
                   "Are claims well supported (e.g., by theoretical analysis or experimental results)?",
                   "Is the work a novel combination of well-known techniques? (This can be valuable!)",
                   "Does it advance the state of the art in a demonstrable way?",
                   "Be specific. Do not make vague statements in your review, as they are unfairly difficult for authors to address."):
        assert phrase in system
    assert "Is the submission clearly written?" not in system  # writing-quality sentence deliberately removed
    assert "ONE single contiguous passage" in system and "Never use ellipses" in system
    assert "Never rewrite LaTeX" in system


def test_config_points_to_v2_1_prompt():
    cfg = json.loads((ROOT / "detector/config.json").read_text(encoding="utf-8"))
    assert cfg["d1_prompt_path"] == "prompts/d1_oneshot_v2.1.txt"
    for old in ("d1_oneshot_v1.txt", "d1_oneshot_v2.txt"):
        assert (ROOT / "prompts" / old).exists()  # earlier versions preserved for traceability


def test_prompt_v2_1_adds_strict_enum_rule_only():
    v2, _, sha2 = load_prompt_template(ROOT / "prompts/d1_oneshot_v2.txt")
    v21, user21, sha21 = load_prompt_template(ROOT / "prompts/d1_oneshot_v2.1.txt")
    assert sha2 != sha21 and "Strict enum rule" in v21 and "Strict enum rule" not in v2
    assert 'NEVER use the NeurIPS guideline dimension names ("originality", "quality", "clarity"' in v21
    assert v21.startswith(v2[:2000])  # v2.1 keeps the verbatim guideline block unchanged
    assert "{manuscript_text}" in user21


def test_prompt_loader_rejects_bad_sections(tmp_path):
    bad = tmp_path / "p.txt"
    bad.write_text("=== USER ===\nx\n=== SYSTEM ===\ny", encoding="utf-8")
    with pytest.raises(ValueError):
        load_prompt_template(bad)


def test_schema_valid_and_errors():
    ok = validate_weaknesses_payload({"weaknesses": [weakness("W1"), weakness("W2", severity="minor")]})
    assert ok["schema_valid"] and ok["weakness_count"] == 2 and ok["severity_counts"] == {"major": 1, "minor": 1}
    assert validate_weaknesses_payload({"weaknesses": []})["schema_valid"]
    assert not validate_weaknesses_payload([])["schema_valid"]
    assert not validate_weaknesses_payload({"x": 1})["schema_valid"]
    assert not validate_weaknesses_payload({"weaknesses": [weakness(category="style")]})["schema_valid"]
    assert not validate_weaknesses_payload({"weaknesses": [weakness(severity="huge")]})["schema_valid"]
    assert not validate_weaknesses_payload({"weaknesses": [weakness(issue="")]})["schema_valid"]
    missing = weakness()
    del missing["reasoning"]
    assert not validate_weaknesses_payload({"weaknesses": [missing]})["schema_valid"]
    dup = validate_weaknesses_payload({"weaknesses": [weakness("W1"), weakness("W1")]})
    assert not dup["schema_valid"] and any("duplicate" in e for e in dup["errors"])


def test_parse_json_content_modes():
    assert parse_json_content('{"a": 1}') == ({"a": 1}, "strict_json")
    assert parse_json_content('```json\n{"a": 1}\n```') == ({"a": 1}, "fenced_json_recovered")
    assert parse_json_content("not json") == (None, "parse_failed")
    assert parse_json_content("") == (None, "parse_failed")
    assert parse_json_content(None) == (None, "parse_failed")


def test_evidence_quote_audit():
    text = "Alpha  beta gamma.\nDelta epsilon"
    items = [weakness("W1", evidence_quote="Alpha  beta"), weakness("W2", evidence_quote="Alpha beta gamma. Delta"),
             weakness("W3", evidence_quote="alpha BETA"), weakness("W4", evidence_quote="zeta"),
             weakness("W5", evidence_quote="")]
    audit = audit_evidence_quotes(items, text)
    assert [i["status"] for i in audit["items"]] == ["exact", "normalized_only", "case_insensitive_normalized_only",
                                                     "not_found", "missing_quote"]
    assert audit["exact_rate"] == 0.2 and audit["normalized_or_exact_rate"] == 0.4
    assert audit_evidence_quotes([], text)["exact_rate"] is None


def test_condition_order_deterministic_and_order_independent():
    ids = ["b", "a", "c"]
    first = randomize_paper_conditions(ids, 20261127)
    assert first == randomize_paper_conditions(list(reversed(ids)), 20261127)
    assert all(sorted(v) == ["O-D1", "O-D2", "S-D1", "S-D2"] for v in first.values())
    assert first != randomize_paper_conditions(ids, 1)


def test_config_pins_thinking_off_and_temperature_zero():
    cfg = json.loads((ROOT / "detector/config.json").read_text(encoding="utf-8"))
    assert cfg["providers"]["deepseek"]["extra_body"] == {"thinking": {"type": "disabled"}}
    assert cfg["providers"]["qwen"]["extra_body"] == {"enable_thinking": False}
    assert cfg["providers"]["qwen"]["base_url"] == "https://maas.qianwenaiapi.com/compatible-mode/v1"
    assert cfg["providers"]["qwen"]["model"] == "qwen3.8-flash" and cfg["providers"]["qwen"]["key_env"] == "QWEN_API_KEY"
    assert all(p["temperature"] == 0 for p in cfg["providers"].values())


def test_call_sends_pinned_parameters(tmp_path):
    client = FakeClient([{}])
    record = DetectorAPI(CFG, tmp_path, 10, client=client).call(MSGS)
    sent = client.calls[0]
    assert sent["temperature"] == 0 and sent["extra_body"] == {"enable_thinking": False}
    assert sent["response_format"] == {"type": "json_object"} and sent["model"] == "m"
    assert record["error"] is None and record["parse_mode"] == "strict_json" and record["response_model"] == "resp-model"
    assert record["estimated_cost_cny"] == pytest.approx((1000 * 1.0 + 200 * 2.0) / 1e6)


def test_transient_retry_then_success(tmp_path):
    client = FakeClient([ApiError(503), ApiError(429), {}])
    record = DetectorAPI(CFG, tmp_path, 10, client=client, sleep=lambda s: None).call(MSGS)
    assert record["error"] is None and record["attempt"] == 3 and len(client.calls) == 3


def test_retry_exhausted_keeps_error(tmp_path):
    client = FakeClient([ApiError(500)] * 3)
    record = DetectorAPI(CFG, tmp_path, 10, client=client, sleep=lambda s: None).call(MSGS)
    assert record["error"] == "ApiError" and record["http_status"] == 500 and record["payload"] is None


def test_fatal_401_stops_without_retry_and_no_secret_leak(tmp_path):
    client = FakeClient([ApiError(401), {}])
    api = DetectorAPI(CFG, tmp_path, 10, client=client, sleep=lambda s: None)
    with pytest.raises(FatalAPI) as exc:
        api.call(MSGS)
    assert len(client.calls) == 1 and SECRET not in str(exc.value)
    assert SECRET not in (tmp_path / "requests.jsonl").read_text(encoding="utf-8")


def test_invalid_json_preserved_not_retried(tmp_path):
    client = FakeClient([{"content": "not json at all"}])
    record = DetectorAPI(CFG, tmp_path, 10, client=client).call(MSGS)
    assert record["error"] == "invalid_json" and record["raw_content"] == "not json at all" and len(client.calls) == 1


def test_truncation_flagged(tmp_path):
    client = FakeClient([{"finish": "length", "content": '{"weaknesses": ['}])
    record = DetectorAPI(CFG, tmp_path, 10, client=client).call(MSGS)
    assert record["error"] == "non_stop_finish:length"


def test_budget_cap_blocks_before_call(tmp_path):
    client = FakeClient([{}])
    with pytest.raises(BudgetStop):
        DetectorAPI(CFG, tmp_path, 0.0000001, client=client).call(MSGS)
    assert client.calls == []


def test_usage_cost_cache_hits():
    prices = {"input_hit": 0.1, "input_miss": 1.0, "output": 2.0}
    assert usage_cost({"prompt_tokens": 100, "completion_tokens": 10, "prompt_cache_hit_tokens": 40}, prices) == \
        pytest.approx((40 * 0.1 + 60 * 1.0 + 10 * 2.0) / 1e6)
    assert usage_cost(None, prices) is None


def test_resolve_api_key_env_and_missing(monkeypatch):
    monkeypatch.setenv("DET_TEST_KEY", "abc")
    assert resolve_api_key("DET_TEST_KEY") == "abc"
    monkeypatch.delenv("DET_TEST_MISSING_KEY_XYZ", raising=False)
    with pytest.raises(ValueError) as exc:
        resolve_api_key("DET_TEST_MISSING_KEY_XYZ")
    assert "DET_TEST_MISSING_KEY_XYZ" in str(exc.value)


def make_project(tmp_path, text="Alpha beta gamma. Delta."):
    (tmp_path / "prompts").mkdir()
    (tmp_path / "prompts/d1.txt").write_text((ROOT / "prompts/d1_oneshot_v2.txt").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "data").mkdir()
    for name in ("o", "s"):
        (tmp_path / "data" / f"{name}.md").write_bytes(text.encode("utf-8"))
    sha = sha256_text(text)
    write_json(tmp_path / "manifest.json", {"papers": [{"paper_id": "P1", "title": "T", "original_path": "data/o.md",
        "original_sha256": sha, "simplified_path": "data/s.md", "simplified_sha256": sha}]})
    write_json(tmp_path / "config.json", {"manifest_path": "manifest.json", "d1_prompt_path": "prompts/d1.txt",
        "budget_cny": 5.0, "providers": {"qwen": dict(CFG, provider="qwen", model="qwen-x")}})
    return tmp_path


def test_run_d1_end_to_end_and_dry_run(tmp_path):
    root = make_project(tmp_path)
    dry = run_d1("P1", "original", "qwen", "t", config_path="config.json", project_root=root, dry_run=True)
    assert dry["dry_run"] and dry["input_file_sha256_verified"] and dry["input_chars"] > 0
    assert not (root / "outputs").exists()
    content = json.dumps({"weaknesses": [weakness(evidence_quote="Alpha beta gamma.")]})
    result = run_d1("P1", "simplified", "qwen", "t", config_path="config.json", project_root=root,
                    client=FakeClient([{"content": content}]))
    assert result["error"] is None and result["schema_audit"]["schema_valid"]
    assert result["quote_audit"]["counts"]["exact"] == 1
    out = root / "outputs/simplified/t/qwen/P1/d1_result.json"
    assert out.exists() and json.loads(out.read_text(encoding="utf-8"))["requested_model"] == "qwen-x"
    assert (root / "outputs/simplified/t/qwen/ledger/requests.jsonl").exists()


def test_run_d1_rejects_sha_mismatch(tmp_path):
    root = make_project(tmp_path)
    (root / "data/o.md").write_text("tampered", encoding="utf-8")
    client = FakeClient([{}])
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        run_d1("P1", "original", "qwen", "t", config_path="config.json", project_root=root, client=client)
    assert client.calls == []


class ConnectError(Exception):
    pass


class APIConnectionError(Exception):
    pass


class APITimeoutError(Exception):
    pass


class ReadError(Exception):
    pass


def conn_error(*causes):
    """Build APIConnectionError chained like openai -> httpx -> OS error."""
    exc = APIConnectionError("Connection error.")
    inner = None
    for cause in reversed(causes):
        cause.__cause__ = inner
        inner = cause
    exc.__cause__ = inner
    return exc


def blocked_error():
    os_err = PermissionError(13, "access denied")
    os_err.winerror = 10013
    return conn_error(ConnectError("all connection attempts failed"), os_err)


def test_pre_connect_error_retries_but_costs_nothing(tmp_path):
    client = FakeClient([conn_error(ConnectError("refused"))] * 3)
    api = DetectorAPI(CFG, tmp_path, 10, client=client, sleep=lambda s: None)
    record = api.call(MSGS)
    assert len(client.calls) == 3 and record["error"] == "APIConnectionError"
    assert record["error_detail"] == "pre_connect_failed" and record["estimated_cost_cny"] == 0.0
    assert api.committed_cny() == 0.0
    events = [json.loads(l) for l in (tmp_path / "requests.jsonl").read_text(encoding="utf-8").splitlines()]
    assert sum(e["event"] == "settle" for e in events) == 3  # every attempt still durably logged


def test_pre_connect_then_success_only_charges_success(tmp_path):
    client = FakeClient([conn_error(ConnectError("refused")), {}])
    api = DetectorAPI(CFG, tmp_path, 10, client=client, sleep=lambda s: None)
    record = api.call(MSGS)
    assert record["error"] is None and record["attempt"] == 2
    assert api.committed_cny() == pytest.approx((1000 * 1.0 + 200 * 2.0) / 1e6)


def test_local_socket_block_fails_fast(tmp_path):
    client = FakeClient([blocked_error(), {}, {}])
    api = DetectorAPI(CFG, tmp_path, 10, client=client, sleep=lambda s: None)
    record = api.call(MSGS)
    assert len(client.calls) == 1 and record["error_detail"] == "pre_connect_local_blocked"
    assert record["estimated_cost_cny"] == 0.0 and api.committed_cny() == 0.0


def test_post_send_timeout_keeps_reservation(tmp_path):
    client = FakeClient([APITimeoutError("timed out")] * 3)
    api = DetectorAPI(CFG, tmp_path, 10, client=client, sleep=lambda s: None)
    record = api.call(MSGS)
    assert len(client.calls) == 3 and record["error"] == "APITimeoutError" and record["error_detail"] is None
    assert record["estimated_cost_cny"] is None and api.committed_cny() > 0  # unknown usage is never free


def test_read_error_is_not_pre_connect(tmp_path):
    from detector.provider import classify_connection_error
    assert classify_connection_error(conn_error(ReadError("peer closed"))) == (False, False)
    assert classify_connection_error(ApiError(500)) == (False, False)
    assert classify_connection_error(blocked_error()) == (True, True)
    assert classify_connection_error(conn_error(ConnectError("x"))) == (True, False)


def test_ssl_import_guard_message(monkeypatch):
    import builtins
    from detector import provider
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "openai":
            raise ImportError("DLL load failed while importing _ssl")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    with pytest.raises(RuntimeError, match=r"base interpreter"):
        provider._import_openai()


# ---------------------------------------------------------------- D2
from detector.d2 import run_d2
from detector.schema import validate_stage1_payload, validate_stage2_payload, validate_stage3_payload

STAGE_PROMPTS = {s: f"prompts/structured/{n}" for s, n in
                 (("stage1", "stage1_extract_v1.1.txt"), ("stage2", "stage2_propose_v1.txt"), ("stage3", "stage3_verify_v1.txt"))}


def claim(cid="C1", **over):
    base = {"claim_id": cid, "claim_type": "empirical_claim", "claim_statement": "s", "section": "sec",
            "evidence_quote": "Alpha beta gamma.", "supporting_evidence_summary": "x", "evidence_gaps_or_assumptions": "none noted"}
    base.update(over)
    return base


def stage1_payload(**over):
    payload = {"claims": [claim()], "methodology_and_evaluation_summary": {
        "core_method_components": ["m"], "benchmarks_and_baselines": [], "stated_limitations": []}}
    payload.update(over)
    return payload


def verification(cid="W1", verdict="keep", **over):
    base = {"candidate_id": cid, "verdict": verdict, "already_addressed_in_paper": False, "premise_supported": True,
            "substantive_not_style": True, "duplicate_of": None, "verification_rationale": "ok"}
    base.update(over)
    return base


def test_d2_prompts_load_and_share_neurips_blocks():
    v21, _, _ = load_prompt_template(ROOT / "prompts/d1_oneshot_v2.1.txt")
    for stage, rel in STAGE_PROMPTS.items():
        system, user, sha = load_prompt_template(ROOT / rel)
        assert sha == sha256_bytes((ROOT / rel).read_bytes()) and "{manuscript_text}" in user
        assert "Strict enum rule" in system or stage == "stage1"
    for stage in ("stage2", "stage3"):
        system, user, _ = load_prompt_template(ROOT / STAGE_PROMPTS[stage])
        block = v21[v21.index("Review criteria (adapted"):v21.index("Output. Return ONLY")].rstrip()
        assert block in system  # byte-identical NeurIPS criteria + task rules as D1 v2.1
        enum_rule = v21[v21.index("Strict enum rule:"):].rstrip()
        assert enum_rule in system
    _, u2, _ = load_prompt_template(ROOT / STAGE_PROMPTS["stage2"])
    _, u3, _ = load_prompt_template(ROOT / STAGE_PROMPTS["stage3"])
    assert "{stage1_json}" in u2 and "{stage2_json}" in u3
    s1, _, _ = load_prompt_template(ROOT / STAGE_PROMPTS["stage1"])
    assert "Never use ellipses" in s1 and "ONE single contiguous passage" in s1


def test_render_user_prompt_single_pass_and_extra():
    out = render_user_prompt("{stage1_json}|{manuscript_text}|{paper_id}", "P", "T", "MANU {title} {stage1_json}",
                             extra={"stage1_json": "J {manuscript_text}"})
    assert out == "J {manuscript_text}|MANU {title} {stage1_json}|P"  # inserted values are never re-scanned


def test_validate_stage1():
    assert validate_stage1_payload(stage1_payload())["schema_valid"]
    assert not validate_stage1_payload({"claims": []})["schema_valid"]
    assert not validate_stage1_payload(stage1_payload(claims=[claim(claim_type="bogus")]))["schema_valid"]
    assert not validate_stage1_payload(stage1_payload(claims=[claim("C1"), claim("C1")]))["schema_valid"]
    bad = stage1_payload()
    bad["methodology_and_evaluation_summary"]["stated_limitations"] = "none"
    assert not validate_stage1_payload(bad)["schema_valid"]
    assert not validate_stage1_payload(None)["schema_valid"]


def test_validate_stage2_linked_claims():
    assert validate_stage2_payload({"weaknesses": [weakness(linked_claim_ids=["C1"])]})["schema_valid"]
    assert validate_stage2_payload({"weaknesses": [weakness()]})["schema_valid"]  # field optional
    assert not validate_stage2_payload({"weaknesses": [weakness(linked_claim_ids="C1")]})["schema_valid"]
    assert not validate_stage2_payload({"weaknesses": [weakness(category="clarity")]})["schema_valid"]


def test_validate_stage3():
    ok = {"verifications": [verification("W1", "keep"), verification("W2", "reject")], "weaknesses": [weakness("W1")]}
    audit = validate_stage3_payload(ok, expected_candidate_ids=["W1", "W2"])
    assert audit["schema_valid"] and audit["verdict_counts"] == {"keep": 1, "reject": 1}
    assert not validate_stage3_payload(ok, expected_candidate_ids=["W1", "W2", "W3"])["schema_valid"]  # missing coverage
    assert not validate_stage3_payload(ok, expected_candidate_ids=["W1"])["schema_valid"]  # unknown candidate
    mismatch = {"verifications": [verification("W1", "keep")], "weaknesses": []}
    assert any("keep+revise" in e for e in validate_stage3_payload(mismatch)["errors"])
    assert not validate_stage3_payload({"verifications": [verification("W1", "maybe")], "weaknesses": []})["schema_valid"]
    assert not validate_stage3_payload({"verifications": [verification("W1", premise_supported="yes")], "weaknesses": []})["schema_valid"]
    assert not validate_stage3_payload({"verifications": [verification("W1", "keep")],
                                        "weaknesses": [weakness(category="quality")]})["schema_valid"]
    all_rejected = {"verifications": [verification("W1", "reject")], "weaknesses": []}
    assert validate_stage3_payload(all_rejected, expected_candidate_ids=["W1"])["schema_valid"]


def make_d2_project(tmp_path, text="Alpha beta gamma. Delta."):
    root = make_project(tmp_path, text)
    (root / "prompts/structured").mkdir(parents=True)
    for rel in STAGE_PROMPTS.values():
        (root / rel).write_bytes((ROOT / rel).read_bytes())
    cfg = json.loads((root / "config.json").read_text(encoding="utf-8"))
    cfg["d2_prompt_paths"] = STAGE_PROMPTS
    write_json(root / "config.json", cfg)
    return root


def j(payload):
    return {"content": json.dumps(payload)}


def test_run_d2_dry_run_and_sha_guard(tmp_path):
    root = make_d2_project(tmp_path)
    dry = run_d2("P1", "original", "qwen", "t", config_path="config.json", project_root=root, dry_run=True)
    assert dry["dry_run"] and set(dry["prompt_sha256"]) == {"stage1", "stage2", "stage3"}
    assert dry["max_cost_upper_bound_cny_3_stages"] > 0 and not (root / "outputs").exists()
    (root / "data/o.md").write_text("tampered", encoding="utf-8")
    client = FakeClient([{}])
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        run_d2("P1", "original", "qwen", "t", config_path="config.json", project_root=root, client=client)
    assert client.calls == []


def test_run_d2_full_three_stage(tmp_path):
    root = make_d2_project(tmp_path)
    s2 = {"weaknesses": [weakness("W1", linked_claim_ids=["C1"], evidence_quote="Alpha beta gamma."), weakness("W2", evidence_quote="Delta."),
                         weakness("W3", evidence_quote="not in paper")]}
    s3 = {"verifications": [verification("W1", "keep"), verification("W2", "revise"),
                            verification("W3", "reject", premise_supported=False)],
          "weaknesses": [weakness("W1", source_candidate_id="W1", evidence_quote="Alpha beta gamma."),
                         weakness("W2", source_candidate_id="W2", evidence_quote="Delta.")]}
    client = FakeClient([j(stage1_payload()), j(s2), j(s3)])
    result = run_d2("P1", "original", "qwen", "t", config_path="config.json", project_root=root, client=client)
    assert len(client.calls) == 3 and result["error"] is None and result["failed_stage"] is None
    # each stage in an independent context: stage 1 prompt has no stage-1 JSON, stage 2 has it, stage 3 has stage-2 JSON
    assert "STAGE1" not in client.calls[0]["messages"][1]["content"]
    assert '"claim_id": "C1"' in client.calls[1]["messages"][1]["content"]
    assert '"weakness_id": "W3"' in client.calls[2]["messages"][1]["content"]
    summary = result["stage_summary"]
    assert summary["stage1_claim_count"] == 1 and summary["stage2_candidate_count"] == 3
    assert summary["stage3_verdict_counts"] == {"keep": 1, "revise": 1, "reject": 1}
    assert summary["stage3_final_weakness_count"] == 2 and summary["total_calls"] == 3
    assert summary["stage2_quote_exact_rate"] == pytest.approx(2 / 3) and summary["stage3_quote_exact_rate"] == 1.0
    assert summary["total_prompt_tokens"] == 3000 and summary["total_completion_tokens"] == 600
    assert result["schema_audit"]["schema_valid"] and result["quote_audit"]["counts"]["exact"] == 2
    assert len(result["weaknesses"]) == 2 and result["weaknesses"][0]["weakness_id"] == "W1"
    out = root / "outputs/original/t/qwen/P1"
    for name in ("stage1_extract.json", "stage2_propose.json", "stage3_verify.json", "d2_result.json"):
        assert (out / name).exists()
    assert json.loads((out / "stage2_propose.json").read_text(encoding="utf-8"))["payload"] == s2  # raw intermediate kept


def test_run_d2_stops_on_stage1_failure(tmp_path):
    root = make_d2_project(tmp_path)
    client = FakeClient([j({"claims": "nope"})])
    result = run_d2("P1", "original", "qwen", "t", config_path="config.json", project_root=root, client=client)
    assert len(client.calls) == 1 and result["failed_stage"] == "stage1" and result["weaknesses"] is None
    out = root / "outputs/original/t/qwen/P1"
    assert (out / "stage1_extract.json").exists() and not (out / "stage2_propose.json").exists()


def test_run_d2_stops_on_stage2_schema_failure(tmp_path):
    root = make_d2_project(tmp_path)
    client = FakeClient([j(stage1_payload()), j({"weaknesses": [weakness(category="clarity")]})])
    result = run_d2("P1", "original", "qwen", "t", config_path="config.json", project_root=root, client=client)
    assert len(client.calls) == 2 and result["failed_stage"] == "stage2" and result["weaknesses"] is None
    assert (root / "outputs/original/t/qwen/P1/stage2_propose.json").exists()  # invalid raw output retained


def test_run_d2_skips_stage3_without_candidates(tmp_path):
    root = make_d2_project(tmp_path)
    client = FakeClient([j(stage1_payload()), j({"weaknesses": []})])
    result = run_d2("P1", "original", "qwen", "t", config_path="config.json", project_root=root, client=client)
    assert len(client.calls) == 2 and result["error"] is None and result["weaknesses"] == []
    s3 = json.loads((root / "outputs/original/t/qwen/P1/stage3_verify.json").read_text(encoding="utf-8"))
    assert s3["skipped_reason"] == "no_stage2_candidates"
    assert result["stage_summary"]["total_calls"] == 2 and result["schema_audit"]["schema_valid"]


def test_run_d2_stops_on_stage3_failure(tmp_path):
    root = make_d2_project(tmp_path)
    bad_s3 = {"verifications": [verification("W1", "keep")], "weaknesses": []}  # keep without a weakness
    client = FakeClient([j(stage1_payload()), j({"weaknesses": [weakness("W1")]}), j(bad_s3)])
    result = run_d2("P1", "original", "qwen", "t", config_path="config.json", project_root=root, client=client)
    assert result["failed_stage"] == "stage3" and result["weaknesses"] is None and len(client.calls) == 3



def test_stage1_v1_1_only_adds_prose_preference():
    old = (ROOT / 'prompts/structured/stage1_extract_v1.txt').read_text(encoding='utf-8')
    new = (ROOT / 'prompts/structured/stage1_extract_v1.1.txt').read_text(encoding='utf-8')
    sentence = ' Prefer quoting a concise prose sentence (around 1–2 sentences) rather than a long or OCR-garbled LaTeX formula whenever a nearby prose sentence anchors the claim.'
    assert sentence in new and sentence not in old
    assert new.replace(sentence, '') == old  # v1.1 differs from v1 by exactly that sentence
    cfg = json.loads((ROOT / 'detector/config.json').read_text(encoding='utf-8'))
    assert cfg['d2_prompt_paths']['stage1'] == 'prompts/structured/stage1_extract_v1.1.txt'


# ---------------------------------------------------------------- batch runner
from detector.batch import resolve_paper_subset, run_batch


class RoutingClient:
    """Answers by prompt type; records the call order as (detector-stage) labels."""

    def __init__(self, break_stage1=False):
        self.labels, self.break_stage1 = [], break_stage1
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        system = kwargs["messages"][0]["content"]
        if "You are Stage 1" in system:
            label, payload = "stage1", stage1_payload()
        elif "You are Stage 2" in system:
            label, payload = "stage2", {"weaknesses": [weakness("W1", evidence_quote="Alpha beta gamma.")]}
        elif "You are Stage 3" in system:
            label, payload = "stage3", {"verifications": [verification("W1", "keep")],
                                        "weaknesses": [weakness("W1", source_candidate_id="W1", evidence_quote="Alpha beta gamma.")]}
        else:
            label, payload = "d1", {"weaknesses": [weakness("W1", evidence_quote="Alpha beta gamma.")]}
        self.labels.append(label)
        content = "not json" if (self.break_stage1 and label == "stage1") else json.dumps(payload)
        message = types.SimpleNamespace(content=content)
        usage = types.SimpleNamespace(model_dump=lambda: {"prompt_tokens": 1000, "completion_tokens": 200})
        return types.SimpleNamespace(id="r", model="m", usage=usage,
                                     choices=[types.SimpleNamespace(message=message, finish_reason="stop")])


def make_batch_project(tmp_path):
    root = make_d2_project(tmp_path)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    manifest["papers"][0].update(day8_pilot_3=True, cross_validation_5=False)
    write_json(root / "manifest.json", manifest)
    cfg = json.loads((root / "config.json").read_text(encoding="utf-8"))
    cfg["seed"] = 20261127
    write_json(root / "config.json", cfg)
    return root


def expected_labels(order):
    return [x for cond in order for x in (["d1"] if cond.endswith("D1") else ["stage1", "stage2", "stage3"])]


def test_resolve_subset():
    manifest = {"papers": [{"paper_id": "b", "day8_pilot_3": True}, {"paper_id": "a", "day8_pilot_3": False},
                           {"paper_id": "c", "day8_pilot_3": True, "cross_validation_5": True}]}
    assert resolve_paper_subset(manifest, "day8_pilot_3") == ["b", "c"]
    assert resolve_paper_subset(manifest, "cross_validation_5") == ["c"]
    assert resolve_paper_subset(manifest, "all_17") == ["a", "b", "c"]
    assert resolve_paper_subset(manifest, papers=["c", "a"]) == ["a", "c"]
    with pytest.raises(ValueError):
        resolve_paper_subset(manifest, papers=["zzz"])


def test_batch_dry_run_has_order_and_writes_nothing(tmp_path):
    root = make_batch_project(tmp_path)
    out = run_batch("qwen", "t", subset="day8_pilot_3", config_path="config.json", project_root=root, dry_run=True)
    assert out["dry_run"] and out["condition_orders"] == randomize_paper_conditions(["P1"], 20261127)
    assert [p["condition"] for p in out["plan"]] == out["condition_orders"]["P1"]
    assert out["total_max_cost_upper_bound_cny"] > 0 and not (root / "outputs").exists()


def test_batch_runs_in_randomized_order_shared_ledger_and_resumes(tmp_path):
    root = make_batch_project(tmp_path)
    order = randomize_paper_conditions(["P1"], 20261127)["P1"]
    client = RoutingClient()
    lines = []
    state = run_batch("qwen", "t", subset="day8_pilot_3", config_path="config.json", project_root=root, client=client,
                      progress=lines.append)
    assert client.labels == expected_labels(order)  # 8 calls in the recorded randomized order
    assert [r["condition"] for r in state["runs"]] == [r["condition"] for r in state["runs"]] and len(state["runs"]) == 4
    assert state["totals"]["succeeded"] == 4 and state["totals"]["failed"] == 0 and state["totals"]["total_calls"] == 8
    assert state["totals"]["total_prompt_tokens"] == 8000 and state["completed_at"]
    assert len(lines) == 4 and all("[" in l and "/4]" in l for l in lines)
    ledger = root / "outputs/batches/t/qwen/ledger/requests.jsonl"
    events = [json.loads(l) for l in ledger.read_text(encoding="utf-8").splitlines()]
    assert sum(e["event"] == "settle" for e in events) == 8  # one shared ledger for every condition
    assert not (root / "outputs/original/t/qwen/ledger").exists()
    saved = json.loads((root / "outputs/batches/t/qwen/batch_manifest.json").read_text(encoding="utf-8"))
    assert saved["condition_orders"]["P1"] == order and set(saved["prompt_sha256"]) == {"d1", "stage1", "stage2", "stage3"}
    again = RoutingClient()
    state2 = run_batch("qwen", "t", subset="day8_pilot_3", config_path="config.json", project_root=root, client=again)
    assert again.labels == [] and all(r["reused_existing_result"] for r in state2["runs"])  # resume: zero new calls


def test_batch_failure_is_isolated_kept_and_retryable(tmp_path):
    root = make_batch_project(tmp_path)
    broken = RoutingClient(break_stage1=True)
    state = run_batch("qwen", "t", subset="day8_pilot_3", config_path="config.json", project_root=root, client=broken,
                      progress=lambda s: None)
    failed = [r for r in state["runs"] if r["status"] != "ok"]
    assert {r["detector"] for r in failed} == {"D2"} and len(failed) == 2  # both D2 conditions fail at stage1
    assert all(r["failed_stage"] == "stage1" for r in failed)
    assert state["totals"]["succeeded"] == 2 and len(state["runs"]) == 4  # D1 conditions still ran
    # default resume keeps the failed results untouched (P1 #8) ...
    again = RoutingClient()
    run_batch("qwen", "t", subset="day8_pilot_3", config_path="config.json", project_root=root, client=again,
              progress=lambda s: None)
    assert again.labels == []
    # ... and --retry-failed re-runs only the failed D2 conditions
    fixed = RoutingClient()
    state3 = run_batch("qwen", "t", subset="day8_pilot_3", config_path="config.json", project_root=root, client=fixed,
                       retry_failed=True, progress=lambda s: None)
    assert fixed.labels == ["stage1", "stage2", "stage3"] * 2 and state3["totals"]["failed"] == 0
    # P1 #8: the failed attempts (result + stage files) are archived and recorded before being overwritten
    retried = [r for r in state3["runs"] if r["detector"] == "D2"]
    assert len(retried) == 2 and state3["totals"]["total_retried_runs"] == 2
    for r in retried:
        assert r["retry_count"] == 1 and r["retry_history"][0]["failed_stage"] == "stage1"
        archive = Path(r["retry_history"][0]["archived_dir"])
        assert (archive / "d2_result.json").exists() and (archive / "stage1_extract.json").exists()
        assert json.loads((archive / "d2_result.json").read_text(encoding="utf-8"))["failed_stage"] == "stage1"
    assert all(r["retry_count"] == 0 for r in state3["runs"] if r["detector"] == "D1")
    # a third resume (no retry flag) keeps the history intact
    state4 = run_batch("qwen", "t", subset="day8_pilot_3", config_path="config.json", project_root=root,
                       client=RoutingClient(), progress=lambda s: None)
    assert [r["retry_count"] for r in state4["runs"] if r["detector"] == "D2"] == [1, 1]


# ---------------------------------------------------------------- recorded deterministic recoveries (main-v1)
def test_parse_split_top_level_json_both_patterns():
    stray_brace = '{"claims":[{"a":1}]},"methodology_and_evaluation_summary":{"core_method_components":["m"]}}'
    payload, mode = parse_json_content(stray_brace)
    assert mode == "repaired_split_top_level_json"
    assert payload == {"claims": [{"a": 1}], "methodology_and_evaluation_summary": {"core_method_components": ["m"]}}
    second_object = '{"claims":[{"a":1}]}\n{"methodology_and_evaluation_summary":{"core_method_components":[]}}'
    payload2, mode2 = parse_json_content(second_object)
    assert mode2 == "repaired_split_top_level_json" and set(payload2) == {"claims", "methodology_and_evaluation_summary"}


def test_parse_split_top_level_json_does_not_over_repair():
    assert parse_json_content('{"claims":[]}\n{"claims":[1]}') == (None, "parse_failed")  # overlapping keys
    assert parse_json_content('{"claims":[]} trailing text') == (None, "parse_failed")
    assert parse_json_content('{"claims":[{"a":"unescaped "quote" here"}]}') == (None, "parse_failed")
    assert parse_json_content('{"claims":[]},"x":') == (None, "parse_failed")
    assert parse_json_content('{"a":1}') == ({"a": 1}, "strict_json")  # valid JSON is never touched


def test_stage1_missing_summary_is_non_fatal_warning_only():
    audit = validate_stage1_payload({"claims": [claim()]})
    assert audit["schema_valid"] and not audit["strict_schema_valid"] and len(audit["warnings"]) == 1
    assert validate_stage1_payload(stage1_payload())["strict_schema_valid"]
    assert not validate_stage1_payload({"claims": []})["schema_valid"]  # empty claims stays fatal
    assert not validate_stage1_payload({"claims": [claim()], "methodology_and_evaluation_summary": "none"})["schema_valid"]
    assert not validate_stage1_payload({"claims": [claim(claim_type="bogus")]})["schema_valid"]  # content errors stay fatal


def test_d1_and_stage2_validation_unchanged_by_stage1_leniency():
    item = weakness()
    del item["severity"]
    assert not validate_weaknesses_payload({"weaknesses": [item]})["schema_valid"]
    assert not validate_stage2_payload({"weaknesses": [weakness(category="methodological_flaw")]})["schema_valid"]


def test_run_d2_recovers_split_json_and_records_it(tmp_path):
    root = make_d2_project(tmp_path)
    client = FakeClient([{"content": '{"claims": ' + json.dumps(stage1_payload()["claims"]) + '},"methodology_and_evaluation_summary":'
                          + json.dumps(stage1_payload()["methodology_and_evaluation_summary"]) + "}"},
                         j({"weaknesses": [weakness("W1", evidence_quote="Alpha beta gamma.")]}),
                         j({"verifications": [verification("W1", "keep")],
                            "weaknesses": [weakness("W1", source_candidate_id="W1", evidence_quote="Alpha beta gamma.")]})])
    result = run_d2("P1", "original", "qwen", "t", config_path="config.json", project_root=root, client=client)
    assert result["error"] is None and len(client.calls) == 3
    s1 = json.loads((root / "outputs/original/t/qwen/P1/stage1_extract.json").read_text(encoding="utf-8"))
    assert s1["parse_mode"] == "repaired_split_top_level_json" and s1["schema_audit"]["strict_schema_valid"]
