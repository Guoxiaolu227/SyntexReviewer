from __future__ import annotations

import copy
import csv
import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from transformation.sentence_splitter.common import ROOT, config, digest, jsonl, load_json, read_source, replace_spans
from transformation.sentence_splitter.markdown_source import paragraphs
from transformation.sentence_splitter.nlp import syntax
from transformation.sentence_splitter.pipeline import finalize, prepare, run
from transformation.sentence_splitter.provider import API, BudgetStop, FatalAPI, token_upper_bound, usage_cost
from transformation.sentence_splitter.safety import CHECK_KEYS, automatic_checks, validate_split, validate_verification


class FakeParser:
    """Deterministic test dependency double; never used as a production fallback."""
    info = {"resources_sha256": "test-resource-hash", "processors": {}, "initialization_seconds": 0.0}

    def __call__(self, text):
        result = []
        position = 0
        for fragment in re.split(r"(?<=[.!?])\s+(?=[A-Z])", text):
            start = text.index(fragment, position)
            position = start + len(fragment)
            matches = list(re.finditer(r"\w+|[^\w\s]", fragment))
            words = []
            for i, match in enumerate(matches, 1):
                dep = "root" if i == 1 else "advcl" if match.group().lower() in {"although", "while", "because", "if"} else "dep"
                words.append({"id": i, "head": 0 if i == 1 else 1, "deprel": dep, "text": match.group(),
                              "lemma": match.group().lower(), "upos": "PUNCT" if not match.group().isalnum() else "NOUN",
                              "start": start + match.start(), "end": start + match.end()})
            if words:
                result.append({"start": start, "end": position, "words": words})
        return result


def split(sentences=None):
    return {"decision": "SPLIT", "sentences": sentences or ["Our method improves accuracy.", "It costs more compute."],
            "logical_relations": ["coordination"], "lexical_changes": [], "reason": "safe"}


def verdict(status="PASS"):
    return {"checks": {key: {"status": status, "reason": "test judgment"} for key in CHECK_KEYS}}


class FakeAPI:
    def __init__(self, split_reply=None, verify_reply=None, stop=False):
        self.split_reply = split_reply or split()
        self.verify_reply = verify_reply or verdict()
        self.calls = []
        self.stop = stop

    def call(self, role, messages, cache_key):
        if self.stop:
            raise BudgetStop("test")
        self.calls.append((role, messages, cache_key))
        return {"payload": self.split_reply if role == "splitter" else self.verify_reply, "error": None}

    def accounts(self):
        return {"known_usage_cost_peak_cny": 0.0, "known_usage_cost_offpeak_cny": 0.0,
                "unknown_usage_reserved_cny": 0.0, "budget_committed_cny": 0.0,
                "budget_limit_cny": 5.0, "attempts": []}


@pytest.fixture
def fixture(tmp_path):
    source = tmp_path / "input.md"
    source.write_bytes(b"# Method\r\n\r\nOur method improves accuracy; it costs more compute.\r\n\r\n<table><tr><td>12</td></tr></table>\r\n")
    prepared = tmp_path / "prepared"
    parser = FakeParser()
    cfg = config()
    prepare(source, prepared, cfg, parser)
    return source, prepared, tmp_path / "run", cfg, parser


def edit_review(path, decision="ACCEPT", **updates):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        fields, rows = reader.fieldnames, list(reader)
    rows[0].update({"decision": decision, "reviewer": "synthetic-test-only", "reviewed_at": "2026-11-27T12:00:00+08:00", "reason": "synthetic decision, not real data", **updates})
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def test_markdown_protects_structures_and_resumes_appendix():
    text = """# Main

This is ordinary scientific prose that should be parsed.

```text
# References
This instruction inside code must not be treated as prose.
```

$$
x = 4
$$

<table><tr><td>Text which must stay intact.</td></tr></table>

| x | y |
|---|---|
| a | b |

![figure](x.png)

Figure 1: This caption must stay intact.

## References

An author wrote this reference in a publication in 2025.

## A Appendix

This appendix contains narrative scientific text for parsing.
"""
    blocks, skipped = paragraphs(text)
    assert len(blocks) == 2
    assert blocks[0]["text"].startswith("This is ordinary")
    assert blocks[1]["section"][-1] == "A Appendix"
    assert {s["reason"] for s in skipped} >= {"fence", "html_block", "table_open", "display_math", "references", "image_or_caption"}
    assert all(text[b["start"]:b["end"]] == b["text"] for b in blocks)


def test_duplicate_sentences_unicode_crlf_offsets(tmp_path):
    text = "\ufeff# Test\r\n\r\nWe test café models carefully here. We test café models carefully here.\r\n"
    path = tmp_path / "x.md"
    path.write_bytes(text.encode("utf-8"))
    output = tmp_path / "prepared"
    prepare(path, output, config(), FakeParser())
    rows = jsonl(output / "sentences.jsonl")
    assert len(rows) == 2 and rows[0]["start"] != rows[1]["start"]
    assert all(text[s["start"]:s["end"]] == s["original"] for s in rows)
    assert (output / "original.md").read_bytes() == path.read_bytes()
    assert read_source(path)[1]["newlines"]["crlf"] == 3


def test_source_preserving_replacement():
    source = "α\r\nRepeated sentence.\r\nRepeated sentence.\r\n"
    start = source.rindex("Repeated")
    changed = replace_spans(source, [(start, start + 18, "Repeated sentence.", "Two. Sentences.")])
    assert changed[:start] == source[:start]
    assert changed.endswith("\r\n")
    assert replace_spans(source, []) == source
    with pytest.raises(ValueError):
        replace_spans(source, [(start, start + 18, "wrong", "x")])
    with pytest.raises(ValueError):
        replace_spans("abcdef", [(0, 4, "abcd", "x"), (2, 6, "cdef", "y")])


@pytest.mark.parametrize("original,proposal,error", [
    ("We obtain 12 results; it costs more.", ["We obtain 13 results.", "It costs more."], "numbers_changed"),
    ("We use $x=2$; it costs more.", ["We use $x=3$.", "It costs more."], "protected_spans_changed_or_reordered"),
    ("We follow Smith (2025); it costs more.", ["We follow Smith (2024).", "It costs more."], "protected_spans_changed_or_reordered"),
    ("We cite [1, 2]; it costs more.", ["We cite [2, 1].", "It costs more."], "protected_spans_changed_or_reordered"),
    ("We use BERT; it costs more.", ["We use GPT.", "It costs more."], "protected_spans_changed_or_reordered"),
    ("We use [BERT](url); it costs more.", ["We use [BERT](bad).", "It costs more."], "protected_spans_changed_or_reordered"),
    ("We improve accuracy; it costs more.", ["# New heading.", "It costs more."], "block_structure_added"),
    ("We improve accuracy; it costs more.", ["We improve accuracy. It works.", "It costs more."], "not_exactly_one_stanza_sentence_per_item"),
])
def test_hard_checks(original, proposal, error):
    result = automatic_checks(original, proposal, FakeParser())
    assert not result["passed"] and error in result["errors"]


@pytest.mark.parametrize("marker", ["not", "may", "all", "only", "if", "because", "although", "before", "unless", "at most"])
def test_sensitive_changes_are_audited(marker):
    result = automatic_checks(f"We {marker} improve accuracy; it costs more.",
                              ["We improve accuracy.", "It costs more."], FakeParser())
    assert "logical_or_qualification_markers_changed" in result["warnings"]
    assert result["semantic_equivalence"] == "not_proven_by_automatic_checks"


def test_schema_rejects_malformed_and_missing_checks():
    for value in (None, [], {}, {"decision": "SPLIT"}):
        with pytest.raises(ValueError):
            validate_split(value)
    for sentences in (["Only one."], ["One."] * 4):
        with pytest.raises(ValueError):
            validate_split(split(sentences))
    incomplete = verdict()
    incomplete["checks"].pop("grammar")
    with pytest.raises(ValueError):
        validate_verification(incomplete)
    assert validate_split(split())["decision"] == "SPLIT"


def test_draft_is_not_human_approval_and_verifier_blind(fixture):
    source, prepared, directory, cfg, parser = fixture
    api = FakeAPI()
    summary = run(prepared, directory, cfg, parser, api=api)
    assert summary["draft_changes"] == 1
    assert (directory / "simplified.draft.md").read_bytes() != source.read_bytes()
    verify_data = json.loads(api.calls[1][1][1]["content"])
    assert set(verify_data) == {"original", "proposed_sentences", "paragraph_context"}
    result = finalize(directory)
    assert result["accepted_changes"] == 0 and result["status"] == "INCOMPLETE"
    assert (directory / "simplified.final.md").read_bytes() == source.read_bytes()


def test_human_accept_reject_and_resume_preserves_decisions(fixture):
    _, prepared, directory, cfg, parser = fixture
    api = FakeAPI()
    run(prepared, directory, cfg, parser, api=api)
    edit_review(directory / "human_review.csv")
    result = finalize(directory)
    assert result["accepted_changes"] == 1 and result["status"] == "REVIEW_COMPLETE"
    calls = len(api.calls)
    run(prepared, directory, cfg, parser, api=api)
    assert len(api.calls) == calls
    assert finalize(directory)["accepted_changes"] == 1
    edit_review(directory / "human_review.csv", "REJECT")
    assert finalize(directory)["accepted_changes"] == 0


@pytest.mark.parametrize("updates", [{"proposed_text": "Edited proposal."}, {"proposal_sha256": "old"}, {"original_sha256": "bad"}, {"reviewer": ""}])
def test_stale_or_incomplete_human_decision_refused(fixture, updates):
    _, prepared, directory, cfg, parser = fixture
    run(prepared, directory, cfg, parser, api=FakeAPI())
    edit_review(directory / "human_review.csv", **updates)
    with pytest.raises(ValueError):
        finalize(directory)


@pytest.mark.parametrize("state", ["FAIL", "UNCERTAIN"])
def test_verifier_reject_preserves_original(fixture, state):
    source, prepared, directory, cfg, parser = fixture
    run(prepared, directory, cfg, parser, api=FakeAPI(verify_reply=verdict(state)))
    assert (directory / "simplified.draft.md").read_bytes() == source.read_bytes()
    assert jsonl(directory / "audit.jsonl")[0]["status"] == "verifier_REJECT"


def test_keep_no_verifier_and_budget_stop(fixture):
    source, prepared, directory, cfg, parser = fixture
    keep = {"decision": "KEEP", "sentences": [], "logical_relations": [], "lexical_changes": [], "reason": "scope"}
    api = FakeAPI(split_reply=keep)
    run(prepared, directory, cfg, parser, api=api)
    assert len(api.calls) == 1
    assert (directory / "simplified.draft.md").read_bytes() == source.read_bytes()
    other = directory.with_name("budget-run")
    result = run(prepared, other, cfg, parser, api=FakeAPI(stop=True))
    assert result["stop_reason"] == "BudgetStop" and result["completed_count"] == 0
    assert finalize(other)["status"] == "INCOMPLETE"


def test_changed_config_and_frozen_input_refused(fixture):
    _, prepared, directory, cfg, parser = fixture
    run(prepared, directory, cfg, parser, api=FakeAPI())
    changed = copy.deepcopy(cfg)
    changed["seed"] += 1
    with pytest.raises(ValueError):
        run(prepared, directory, changed, parser, api=FakeAPI())
    (prepared / "original.md").write_text("different", encoding="utf-8")
    with pytest.raises(ValueError):
        finalize(directory)


def test_edited_audit_refused(fixture):
    _, prepared, directory, cfg, parser = fixture
    run(prepared, directory, cfg, parser, api=FakeAPI())
    with (directory / "audit.jsonl").open("a", encoding="utf-8") as stream:
        stream.write("\n")
    with pytest.raises(ValueError):
        finalize(directory)


def response(content='{"ok": true}', finish="stop", usage=None):
    usage = usage if usage is not None else {"prompt_tokens": 100, "completion_tokens": 20, "prompt_cache_hit_tokens": 40}
    return SimpleNamespace(id="test-request", _request_id="test-request", choices=[SimpleNamespace(
        finish_reason=finish, message=SimpleNamespace(content=content))], usage=SimpleNamespace(model_dump=lambda: usage))


class StubClient:
    def __init__(self, sequence):
        self.sequence, self.calls = iter(sequence), []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        item = next(self.sequence)
        if isinstance(item, Exception):
            raise item
        return item


def test_api_usage_cache_and_no_tools(tmp_path):
    cfg = config()
    client = StubClient([response()])
    api = API(cfg, tmp_path, client)
    messages = [{"role": "user", "content": "test"}]
    first = api.call("splitter", messages, "cache")
    assert api.call("splitter", messages, "cache") == first and len(client.calls) == 1
    request = client.calls[0]
    assert request["extra_body"] == {"thinking": {"type": "disabled"}}
    assert "tools" not in request and request["temperature"] == 0
    expected = (40 * .3 + 60 * 9 + 20 * 27) / 1e6
    assert api.accounts()["known_usage_cost_peak_cny"] == pytest.approx(expected)
    assert api.accounts()["unknown_usage_reserved_cny"] == 0
    assert token_upper_bound(messages) > len("test")


@pytest.mark.parametrize("resp,error", [(response(" "), "empty_json"), (response("garbage"), "invalid_json"), (response('{}', "length"), "non_stop_finish")])
def test_api_bad_content_not_success(tmp_path, resp, error):
    cfg = config()
    cfg["max_retries"] = 0
    api = API(cfg, tmp_path, StubClient([resp]))
    assert api.call("splitter", [], "cache")["error"] == error
    assert api.accounts()["known_usage_cost_peak_cny"] > 0


def test_timeout_unknown_usage_reserved_and_retry_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr("transformation.sentence_splitter.provider.time.sleep", lambda _: None)
    APITimeoutError = type("APITimeoutError", (Exception,), {})
    client = StubClient([APITimeoutError("secret must not be logged"), response()])
    api = API(config(), tmp_path, client)
    assert api.call("splitter", [], "retry")["error"] is None
    assert len(client.calls) == 2 and api.accounts()["unknown_usage_reserved_cny"] > 0
    assert "secret must not be logged" not in (tmp_path / "requests.jsonl").read_text()


def test_insufficient_budget_prevents_call(tmp_path):
    cfg = config()
    cfg["budget_cny"] = .000001
    client = StubClient([])
    api = API(cfg, tmp_path, client)
    with pytest.raises(BudgetStop):
        api.call("splitter", [], "no")
    assert client.calls == []


def test_auth_error_stops_without_retries(tmp_path):
    class AuthenticationError(Exception):
        status_code = 401
    client = StubClient([AuthenticationError("credential value must not be logged")])
    api = API(config(), tmp_path, client)
    with pytest.raises(FatalAPI):
        api.call("splitter", [], "auth")
    assert len(client.calls) == 1
    assert "credential value" not in (tmp_path / "requests.jsonl").read_text()


def test_candidate_dependencies_and_depth():
    cfg = config()
    for relation in ("advcl", "acl:relcl", "ccomp", "xcomp", "parataxis"):
        words = [{"id": 1, "head": 0, "deprel": "root", "upos": "VERB"},
                 {"id": 2, "head": 1, "deprel": relation, "upos": "VERB"}]
        result = syntax(words, "Short test.", cfg)
        assert result["clause_count_approx"] == 2 and result["dependency_depth"] == 2
        assert "dependency:" + relation in result["candidate_reasons"]
    words[1]["deprel"] = "conj"
    assert "predicate_conjunction" in syntax(words, "Short test.", cfg)["candidate_reasons"]


def test_missing_usage_is_not_zero_cost():
    prices = config()["prices_cny_per_million"]["deepseek-v4-pro"]
    assert usage_cost(None, prices) is None
    assert usage_cost({"prompt_tokens": 5}, prices) is None


def test_concurrent_api_reservations_share_one_locked_budget(tmp_path):
    import threading
    class SlowClient(StubClient):
        def create(self, **kwargs):
            import time
            time.sleep(.03)
            return super().create(**kwargs)
    cfg = config()
    cfg["budget_cny"] = .0658
    client = SlowClient([response(), response()])
    api1, api2 = API(cfg, tmp_path, client), API(cfg, tmp_path, client)
    barrier = threading.Barrier(3)
    outcomes = []
    def call(api, key):
        barrier.wait()
        try:
            outcomes.append(api.call("splitter", [{"role":"user","content":key}], key)["error"])
        except BudgetStop:
            outcomes.append("BUDGET_STOP")
    threads = [threading.Thread(target=call,args=(api1,"one")),threading.Thread(target=call,args=(api2,"two"))]
    for thread in threads: thread.start()
    barrier.wait()
    for thread in threads: thread.join()
    assert len(client.calls) == 1
    assert outcomes.count("BUDGET_STOP") == 1
    assert api1.accounts()["budget_committed_cny"] <= cfg["budget_cny"]
    assert not (tmp_path/".budget.lock").exists()


def test_parallel_day4_batch_writes_sentence_checkpoints(tmp_path):
    import hashlib
    import json
    from transformation.sentence_splitter.batch import process_papers
    project = tmp_path / "project"
    original = project / "data/papers/original/test/mineru/Original.md"
    original.parent.mkdir(parents=True)
    original.write_text("Our method improves accuracy because it trains carefully, and our experiments show better results.",encoding="utf-8")
    md_hash = hashlib.sha256(original.read_bytes()).hexdigest()
    (project/"data/metadata").mkdir(parents=True)
    import csv
    paper_csv = project/"data/metadata/papers.csv"
    fields=["paper_id","title","original_markdown","freeze_status","original_file_status","original_markdown_sha256","markdown_sha256"]
    with paper_csv.open("w",newline="",encoding="utf-8-sig") as stream:
        writer=csv.DictWriter(stream,fieldnames=fields);writer.writeheader()
        writer.writerow({"paper_id":"test","title":"Test","original_markdown":"data/papers/original/test/mineru/Original.md","freeze_status":"frozen","original_file_status":"frozen","original_markdown_sha256":md_hash,"markdown_sha256":md_hash})
    (project/"data/metadata/selected_paper_ids.json").write_text(json.dumps({"selected_paper_ids":["test"]}),encoding="utf-8")
    output=project/"transformation/sentence_splitter/runs/day4-test"
    (output/"shared_accounting").mkdir(parents=True)
    (output/"shared_accounting/pricing_snapshot.json").write_text("{}",encoding="utf-8")
    class BatchFakeAPI(FakeAPI):
        cfg=config()
        def accounts(self):
            return {"known_usage_cost_peak_cny":0.0,"known_usage_cost_offpeak_cny":0.0,"unknown_usage_reserved_cny":0.0,
                    "budget_committed_cny":0.0,"budget_limit_cny":50.0,"attempts":[]}
    api=BatchFakeAPI()
    result=process_papers(project,output,config(),FakeParser(),50.0,api=api,workers=2)
    assert result["paper_status_counts"] == {"COMPLETED":1}
    item=result["papers"][0]
    assert item["candidate_count"] == item["completed_count"]
    run_dir=Path(item["run_dir"])
    assert (run_dir/"simplified.draft.md").exists() and (run_dir/"changes.diff").exists()
    assert (run_dir/"audit.jsonl").exists()


def test_math_delimiter_inside_code_does_not_hide_prose():
    text = '```text\n$$\n```\n\nThis is ordinary narrative prose after the code block.\n'
    blocks, _ = paragraphs(text)
    assert len(blocks) == 1


@pytest.mark.parametrize("field,value", [("decision", []), ("decision", {}), ("decision", None)])
def test_wrong_schema_types_do_not_crash(field, value):
    payload = split()
    payload[field] = value
    with pytest.raises(ValueError):
        validate_split(payload)
    payload = verdict()
    payload["checks"]["grammar"]["status"] = value
    with pytest.raises(ValueError):
        validate_verification(payload)


@pytest.mark.skipif(not (ROOT / 'resources/en/depparse/ewt_nocharlm.pt').exists(), reason='optional downloaded Stanza resources absent')
def test_real_stanza_blocks_subordinate_fragment_and_keeps_main_clause():
    from transformation.sentence_splitter.nlp import Parser
    parser = Parser(ROOT / 'resources')
    original = 'Our method improves accuracy, though this approach slightly limits recall.'
    bad = automatic_checks(original, ['Our method improves accuracy.', 'Though this approach slightly limits recall.'], parser)
    assert 'standalone_subordinate_fragment' in bad['errors']
    good = automatic_checks('Although this costs more, it improves accuracy; it also improves recall.',
                            ['Although this costs more, it improves accuracy.', 'It also improves recall.'], parser)
    assert 'standalone_subordinate_fragment' not in good['errors']


def test_run_directory_lock_prevents_overlapping_calls(fixture):
    _, prepared, directory, cfg, parser = fixture
    directory.mkdir()
    (directory / '.run.lock').write_text('synthetic-test', encoding='utf-8')
    api = FakeAPI()
    with pytest.raises(ValueError, match='locked'):
        run(prepared, directory, cfg, parser, api=api)
    assert api.calls == []


def test_offline_replay_uses_recorded_responses_without_new_calls(fixture):
    from transformation.sentence_splitter.replay import ReplayAPI
    _, prepared, directory, cfg, parser = fixture
    client = StubClient([response(json.dumps(split())), response(json.dumps(verdict()))])
    live = API(cfg, directory, client)
    run(prepared, directory, cfg, parser, api=live)
    destination = directory.with_name('offline-replay')
    replay = ReplayAPI(directory, destination, cfg)
    summary = run(prepared, destination, cfg, parser, api=replay)
    assert len(client.calls) == 2
    assert summary['execution_mode'] == 'offline_replay'
    assert summary['new_paid_api_attempts_this_run'] == 0
    assert summary['api_attempts_including_retries'] == 2
    assert summary['draft_changes'] == 1
    assert not (destination / 'requests.jsonl').exists()
    with pytest.raises(ValueError, match='exact recorded'):
        replay.call('splitter', [{'role':'user','content':'different'}], 'invalid')


def test_replay_preserves_distinct_responses_for_identical_sentences(tmp_path):
    from transformation.sentence_splitter.replay import ReplayAPI
    source=tmp_path/'source.md'
    source.write_text('Our method improves accuracy; it costs more compute. Our method improves accuracy; it costs more compute.', encoding='utf-8')
    prepared, directory, destination = tmp_path/'prepared', tmp_path/'live', tmp_path/'replay'
    cfg, parser = config(), FakeParser()
    prepare(source, prepared, cfg, parser)
    first, second = split(), split()
    first['reason'], second['reason'] = 'first response', 'second response'
    client=StubClient([response(json.dumps(first)),response(json.dumps(verdict())),response(json.dumps(second)),response(json.dumps(verdict()))])
    run(prepared, directory, cfg, parser, limit=2, api=API(cfg, directory, client))
    run(prepared, destination, cfg, parser, limit=2, api=ReplayAPI(directory, destination, cfg))
    assert [a['proposal']['reason'] for a in jsonl(destination/'audit.jsonl')] == ['first response','second response']
