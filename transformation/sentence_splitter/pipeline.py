from __future__ import annotations

import csv
import difflib
import json
import platform
import random
import re
import statistics
import sys
import tempfile
import shutil
import time
from collections import Counter
from pathlib import Path

from . import __version__
from .common import ROOT, append_jsonl, digest, exclusive_run, fingerprint, jsonl, load_json, now, read_source, replace_spans, write_json, write_jsonl
from .markdown_source import paragraphs
from .nlp import syntax
from .provider import API, BudgetStop, FatalAPI
from .safety import automatic_checks, validate_split, validate_verification


def means(sentences):
    return {"sentences": len(sentences), **{key: statistics.mean(s[key] for s in sentences) if sentences else None
            for key in ("word_count", "dependency_depth", "clause_count_approx")}}


def prepare(source, output, cfg, parser):
    output, source = Path(output).resolve(), Path(source).resolve()
    if output == source or output in source.parents:
        raise ValueError("Output directory must not contain the source file")
    if output.exists() and any(output.iterdir()):
        raise ValueError("prepare output must be empty; frozen inputs are never overwritten")
    text, source_info = read_source(source)
    blocks, skipped = paragraphs(text)
    output.parent.mkdir(parents=True, exist_ok=True)
    temp_dir = Path(tempfile.mkdtemp(prefix="." + output.name + ".prepare-", dir=output.parent))
    (temp_dir / "original.md").write_bytes(source.read_bytes())
    sentences, failures = [], []
    begin = time.perf_counter()
    for block in blocks:
        try:
            parsed = parser(block["text"])
            if not parsed:
                raise ValueError("empty_paragraph_parse")
            block_sentences = []
            last_end = 0
            for item in parsed:
                start, end = item["start"], item["end"]
                if not 0 <= last_end <= start < end <= len(block["text"]):
                    raise ValueError("invalid_sentence_offsets")
                last_end = end
                original = block["text"][start:end]
                metrics = syntax(item["words"], original, cfg)
                sid = f"{block['paragraph_id']}:s{len(sentences)+len(block_sentences)+1:05d}"
                absolute_start, absolute_end = block["start"] + start, block["start"] + end
                word_items = [{**w, "start": block["start"] + w["start"], "end": block["start"] + w["end"]} for w in item["words"]]
                skip_reason = None
                if len(original) > cfg["max_sentence_chars"]:
                    skip_reason = "sentence_over_length_limit"
                elif original.count("$") % 2 or original.count("`") % 2:
                    skip_reason = "unbalanced_inline_protection"
                elif any(c in original for c in ("\ufffd", "\x00")):
                    skip_reason = "source_encoding_defect"
                block_sentences.append({"sentence_id": sid, "paragraph_id": block["paragraph_id"],
                    "section": block["section"], "start": absolute_start, "end": absolute_end,
                    "line_start": text.count("\n", 0, absolute_start) + 1,
                    "line_end": text.count("\n", 0, absolute_end) + 1,
                    "original": original, "original_sha256": digest(original), "words": word_items,
                    **metrics, "candidate": bool(metrics["candidate_reasons"]) and skip_reason is None,
                    "skip_reason": skip_reason})
            sentences.extend(block_sentences)
        except Exception as exc:
            failures.append({"paragraph_id": block["paragraph_id"], "error_type": type(exc).__name__,
                             "status": "retained_original_unparsed"})
    elapsed = time.perf_counter() - begin
    write_jsonl(temp_dir / "paragraphs.jsonl", blocks)
    write_jsonl(temp_dir / "sentences.jsonl", sentences)
    manifest = {"schema_version": 1, "module_version": __version__, "created_at": now(),
        "source_path": str(source), "source": source_info, "parser": parser.info,
        "python": sys.version, "platform": platform.platform(), "config": cfg,
        "files": {name: digest((temp_dir / name).read_bytes()) for name in ("original.md", "paragraphs.jsonl", "sentences.jsonl")},
        "paragraphs": len(blocks), "candidate_count": sum(s["candidate"] for s in sentences),
        "stats_original_eligible_prose": means(sentences), "parse_seconds": elapsed,
        "skipped_blocks": skipped, "parse_failures": failures,
        "metric_definitions": {"word_count": "Stanza syntactic words excluding UPOS PUNCT/SYM; MWT expanded",
            "dependency_depth": "max word-to-root nodes, root depth=1",
            "clause_count_approx": "1 + unique advcl/acl:relcl/ccomp/xcomp/parataxis or predicate-conj heads; heuristic, not gold",
            "scope": "eligible prose only, includes narrative appendix prose; lists, blockquotes, captions and protected blocks skipped",
            "interpretation": "sentence-length reduction does not imply equal syntax/argument complexity reduction"}}
    write_json(temp_dir / "prepared.json", manifest)
    try:
        temp_dir.replace(output)
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    return manifest


def checked_prepared(directory):
    directory = Path(directory).resolve()
    manifest = load_json(directory / "prepared.json")
    for name, expected in manifest["files"].items():
        if digest((directory / name).read_bytes()) != expected:
            raise ValueError(f"Frozen input changed: {name}")
    text, _ = read_source(directory / "original.md")
    return manifest, text, jsonl(directory / "sentences.jsonl"), {p["paragraph_id"]: p for p in jsonl(directory / "paragraphs.jsonl")}


def paragraph_context(block, sentence, limit):
    text = block["text"]
    if len(text) <= limit:
        return {"text": text, "truncated": False}
    left = sentence["start"] - block["start"]
    right = sentence["end"] - block["start"]
    room = max(0, limit - (right - left))
    start = max(0, left - room // 2)
    end = min(len(text), right + room // 2)
    return {"text": text[start:end], "truncated": True, "paragraph_slice_start": start}


def prompt_messages(template, data):
    return [{"role": "system", "content": template},
            {"role": "user", "content": json.dumps(data, ensure_ascii=False)}]


def _only_batch_compatibility_migration(old_path, current_path):
    old = old_path.read_text(encoding="utf-8").splitlines()
    current = current_path.read_text(encoding="utf-8").splitlines()
    edits = [op for op in difflib.SequenceMatcher(a=old, b=current, autojunk=False).get_opcodes() if op[0] != "equal"]
    if len(edits) != 7:
        return False
    for op_index, old_line, new_line in (
        (0, "    if len(edits) != 3:", "    if len(edits) != 7:"),
        (1, "            and any('len(edits) != 3' in line for line in helper)",
         "            and any('len(edits) != 7' in line for line in helper)"),
    ):
        kind, a1, a2, b1, b2 = edits[op_index]
        if kind != "replace" or old[a1:a2] != [old_line] or current[b1:b2] != [new_line]:
            return False
    kind, a1, a2, b1, b2 = edits[4]
    helper_progress = current[b1:b2]
    if not (kind == "insert" and a1 == a2 and "progress_signature_only" in "\n".join(helper_progress)
            and "progress_output_only" in "\n".join(helper_progress)):
        return False
    kind, a1, a2, b1, b2 = edits[2]
    helper = current[b1:b2]
    if not (kind == "insert" and a1 == a2 and len(helper) >= 20
            and helper[0].strip() == "def _only_batch_compatibility_migration(old_path, current_path):"
            and any('len(edits) != 5' in line for line in helper)
            and any('previous = load_json(run_manifest_path)' in line for line in helper)):
        return False
    kind, a1, a2, b1, b2 = edits[1]
    if (kind != "replace" or old[a1:a2] != ['                "implementation_hashes": {p.name: digest(p.read_bytes()) for p in sorted(ROOT.glob("*.py"))},']
            or current[b1:b2] != ['                # batch.py only orchestrates papers; it does not affect sentence-level conversion semantics.',
                                  '                "implementation_hashes": {p.name: digest(p.read_bytes()) for p in sorted(ROOT.glob("*.py")) if p.name != "batch.py"},']):
        return False
    kind, a1, a2, b1, b2 = edits[3]
    replacement = current[b1:b2]
    migration_only = (kind == "replace" and old[a1:a2] == ['            raise ValueError("Run/config/prompts/selection changed; choose a new run directory")']
            and len(replacement) >= 30 and replacement[0].strip() == 'legacy_identity = {k: v for k, v in previous.items() if k in identity}'
            and replacement[-1].strip() == 'previous = load_json(run_manifest_path)'
            and any('had_batch_orchestrator = "batch.py" in legacy_code' in line for line in replacement)
            and any('if not compatible or (previous.get("audit_sha256")' in line for line in replacement)
            and any('if any(r.get("decision") != "UNREVIEWED" for r in rows):' in line for line in replacement)
            and any('audit_proposals_and_responses_preserved' in line for line in replacement))
    kind, a1, a2, b1, b2 = edits[5]
    progress_signature_only = (kind == "replace"
        and old[a1:a2] == ['def run(prepared_dir, run_dir, cfg, parser, limit=10, api=None):']
        and current[b1:b2] == ['def run(prepared_dir, run_dir, cfg, parser, limit=10, api=None, progress=True):'])
    kind, a1, a2, b1, b2 = edits[6]
    progress_output_only = (kind == "replace"
        and old[a1:a2] == ['            print(json.dumps({"sentence_id": sid, "status": row["status"],',
                           '                              "budget_committed_cny": api.accounts()["budget_committed_cny"]}), flush=True)']
        and current[b1:b2] == ['            if progress:',
                              '                print(json.dumps({"sentence_id": sid, "status": row["status"],',
                              '                                  "budget_committed_cny": api.accounts()["budget_committed_cny"]}), flush=True)'])
    return migration_only and progress_signature_only and progress_output_only


def _only_batch_compatibility_migration(old_path, current_path):  # noqa: F811
    """AST-normalize only the known orchestration/progress checkpoint changes."""
    import ast

    class Normalize(ast.NodeTransformer):
        def visit_Module(self, node):
            node.body = [x for x in node.body if not (isinstance(x, ast.FunctionDef)
                         and x.name == "_only_batch_compatibility_migration")]
            return self.generic_visit(node)

        def visit_FunctionDef(self, node):
            if node.name == "run" and node.args.args and node.args.args[-1].arg == "progress":
                node.args.args.pop()
                node.args.defaults.pop()
            node.body = [x for x in node.body if not (isinstance(x, ast.If)
                and isinstance(x.test, ast.Compare) and isinstance(x.test.left, ast.Subscript)
                and isinstance(x.test.left.value, ast.Name) and x.test.left.value.id == "previous"
                and isinstance(x.test.left.slice, ast.Constant) and x.test.left.slice.value == "run_fingerprint")]
            node.body = [x for x in node.body if not (
                isinstance(x, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "compatible" for t in x.targets))]
            node.body = [x for x in node.body if not (
                isinstance(x, ast.Expr) and isinstance(x.value, ast.Call)
                and isinstance(x.value.func, ast.Name) and x.value.func.id == "append_jsonl"
                and x.value.args and isinstance(x.value.args[0], ast.BinOp)
                and isinstance(x.value.args[0].right, ast.Constant)
                and x.value.args[0].right.value == "compatibility_migrations.jsonl")]
            return self.generic_visit(node)

        def visit_Dict(self, node):
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and key.value == "implementation_hashes" and isinstance(value, ast.DictComp):
                    for generator in value.generators:
                        generator.ifs = [test for test in generator.ifs if not (
                            isinstance(test, ast.Compare) and isinstance(test.left, ast.Attribute)
                            and test.left.attr == "name" and test.comparators
                            and isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value == "batch.py")]
            return self.generic_visit(node)

        def visit_If(self, node):
            if isinstance(node.test, ast.Name) and node.test.id == "progress":
                return [self.visit(x) for x in node.body]
            if (isinstance(node.test, ast.Compare) and isinstance(node.test.left, ast.Subscript)
                    and isinstance(node.test.left.value, ast.Name) and node.test.left.value.id == "previous"
                    and isinstance(node.test.left.slice, ast.Constant) and node.test.left.slice.value == "run_fingerprint"):
                return []
            return self.generic_visit(node)

    try:
        trees = [ast.parse(Path(path).read_text(encoding="utf-8")) for path in (old_path, current_path)]
        return all("def run(prepared_dir, run_dir, cfg, parser, limit=10, api=None):" in Path(path).read_text(encoding="utf-8")
                   for path in (old_path, current_path)) and len({ast.dump(Normalize().visit(tree), include_attributes=False) for tree in trees}) == 1
    except (OSError, SyntaxError, IndexError, AttributeError):
        return False


@exclusive_run
def run(prepared_dir, run_dir, cfg, parser, limit=10, api=None, progress=True):
    prepared_dir, run_dir = Path(prepared_dir).resolve(), Path(run_dir).resolve()
    if run_dir == prepared_dir or run_dir in prepared_dir.parents:
        raise ValueError("Run directory cannot contain or replace prepared input")
    manifest, text, sentences, blocks = checked_prepared(prepared_dir)
    for key in ("long_sentence_words", "max_sentence_chars"):
        if manifest["config"][key] != cfg[key]:
            raise ValueError("Candidate rules changed; prepare a new input directory")
    if any(parser.info.get(k) != manifest["parser"].get(k) for k in ("resources_sha256", "processors", "weights", "stanza_version")):
        raise ValueError("Parser resources differ from prepare")
    if limit is not None and limit <= 0:
        raise ValueError("limit must be positive, or use --all")
    candidates = sorted((s for s in sentences if s["candidate"]), key=lambda s: s["sentence_id"])
    rng = random.Random(cfg["seed"])
    selected = rng.sample(candidates, min(limit, len(candidates))) if limit is not None else candidates
    provenance = getattr(api, "provenance", None)
    if provenance:
        if provenance["source_prepared_fingerprint"] != fingerprint(manifest) or provenance["source_sha256"] != manifest["source"]["sha256"]:
            raise ValueError("Replay source prepared input changed")
        by_id = {s["sentence_id"]: s for s in candidates}
        selected = [by_id[sid] for sid in provenance["source_selected_ids"]]
    templates = {role: (ROOT / "prompts" / f"{role}_v1.txt").read_text(encoding="utf-8") for role in ("splitter", "verifier")}
    identity = {"source_sha256": manifest["source"]["sha256"], "prepared_fingerprint": fingerprint(manifest),
                "module_version": __version__, "config": cfg, "prompt_hashes": {k: digest(v) for k, v in templates.items()},
                # batch.py only orchestrates papers; it does not affect sentence-level conversion semantics.
                "implementation_hashes": {p.name: digest(p.read_bytes()) for p in sorted(ROOT.glob("*.py")) if p.name != "batch.py"},
                "execution_mode": getattr(api, "mode", "live"), "replay_provenance": getattr(api, "provenance", None),
                "selected_ids": [s["sentence_id"] for s in selected]}
    if identity["replay_provenance"] and identity["selected_ids"] != identity["replay_provenance"]["source_selected_ids"]:
        raise ValueError("Replay must use exactly the source selection and order")
    run_fingerprint = fingerprint(identity)
    run_dir.mkdir(parents=True, exist_ok=True)
    run_manifest_path = run_dir / "run.json"
    if run_manifest_path.exists():
        previous = load_json(run_manifest_path)
        if previous["run_fingerprint"] != run_fingerprint:
            legacy_identity = {k: v for k, v in previous.items() if k in identity}
            legacy_code = legacy_identity.get("implementation_hashes", {}).copy()
            had_batch_orchestrator = "batch.py" in legacy_code
            legacy_pipeline_hash = legacy_code.get("pipeline.py")
            legacy_code.pop("batch.py", None)
            legacy_code["pipeline.py"] = identity["implementation_hashes"].get("pipeline.py")
            legacy_identity["implementation_hashes"] = legacy_code
            audit_bytes = (run_dir / "audit.jsonl").read_bytes() if (run_dir / "audit.jsonl").exists() else b""
            legacy_pipeline_compatible = (legacy_pipeline_hash is not None and legacy_pipeline_hash != identity["implementation_hashes"].get("pipeline.py")
                and _only_batch_compatibility_migration(run_dir / "implementation/pipeline.py", ROOT / "pipeline.py"))
            compatible = legacy_pipeline_compatible and fingerprint(legacy_identity) == run_fingerprint
            if not compatible or (previous.get("audit_sha256") and digest(audit_bytes) != previous["audit_sha256"]):
                raise ValueError("Run/config/prompts/selection changed; choose a new run directory")
            # Safe migration: discard the non-semantic orchestrator hash only. Preserve every model response,
            # proposal, human decision, and accounting event; update identity references and log provenance.
            import csv
            reviews_path = run_dir / "human_review.csv"
            if reviews_path.exists():
                with reviews_path.open(encoding="utf-8-sig", newline="") as stream:
                    rows = list(csv.DictReader(stream))
                    fields = list(rows[0]) if rows else []
                if any(r.get("decision") != "UNREVIEWED" for r in rows):
                    raise ValueError("Cannot migrate a run with human decisions")
                for row in rows:
                    if row.get("run_fingerprint") != previous["run_fingerprint"]:
                        raise ValueError("Human review fingerprint mismatch during migration")
                    row["run_fingerprint"] = run_fingerprint
                with reviews_path.open("w", encoding="utf-8-sig", newline="") as stream:
                    writer = csv.DictWriter(stream, fieldnames=fields)
                    writer.writeheader()
                    writer.writerows(rows)
            audits = jsonl(run_dir / "audit.jsonl")
            for row in audits:
                if row.get("run_fingerprint") != previous["run_fingerprint"]:
                    raise ValueError("Audit fingerprint mismatch during migration")
                row["run_fingerprint"] = run_fingerprint
            if audits:
                write_jsonl(run_dir / "audit.jsonl", audits)
            append_jsonl(run_dir / "compatibility_migrations.jsonl", {"at": now(),
                "from_run_fingerprint": previous["run_fingerprint"], "to_run_fingerprint": run_fingerprint,
                "removed_implementation_hash": previous["implementation_hashes"].get("batch.py"),
                "pipeline_hash_migration": {"from": legacy_pipeline_hash, "to": identity["implementation_hashes"]["pipeline.py"]},
                "reason": "Only reviewed run-identity bookkeeping changed; candidate selection, prompts, proposals and checks are unchanged",
                "audit_proposals_and_responses_preserved": True, "human_decisions_present": False})
            previous.update(identity)
            previous.update({"run_fingerprint": run_fingerprint,
                "audit_sha256": digest((run_dir / "audit.jsonl").read_bytes()) if audits else None,
                "human_review_sha256_after_migration": digest(reviews_path.read_bytes()) if reviews_path.exists() else None,
                "compatibility_migration": "batch-orchestrator-excluded-v1"})
            write_json(run_manifest_path, previous)
            previous = load_json(run_manifest_path)
        if previous.get("audit_sha256") is not None and digest((run_dir / "audit.jsonl").read_bytes()) != previous["audit_sha256"]:
            raise ValueError("Existing audit was edited")
    else:
        if any(p.name != ".run.lock" for p in run_dir.iterdir()):
            raise ValueError("New run directory must be empty")
        write_json(run_manifest_path, {**identity, "run_fingerprint": run_fingerprint,
            "prepared_dir": str(prepared_dir), "created_at": now(), "status": "running"})
        for role, template in templates.items():
            (run_dir / f"{role}_prompt.txt").write_text(template, encoding="utf-8")
        implementation_dir = run_dir / "implementation"
        implementation_dir.mkdir()
        for filename, expected_hash in identity["implementation_hashes"].items():
            code = (ROOT / filename).read_bytes()
            if digest(code) != expected_hash:
                raise ValueError("Implementation changed while preparing run")
            (implementation_dir / filename).write_bytes(code)
        if provenance and provenance.get("price_snapshot_sha256"):
            snapshot = (Path(provenance["source_run"]) / "pricing_snapshot.json").read_bytes()
            if digest(snapshot) != provenance["price_snapshot_sha256"]:
                raise ValueError("Source price snapshot changed")
            (run_dir / "pricing_snapshot.json").write_bytes(snapshot)
    if api is None:
        if not (run_dir / "pricing_snapshot.json").exists():
            from .pricing import capture_prices
            capture_prices(cfg, run_dir / "pricing_snapshot.json")
        api = API(cfg, run_dir)
    audit_path = run_dir / "audit.jsonl"
    completed = {item["sentence_id"]: item for item in jsonl(audit_path)}
    stop_reason = None
    try:
        for s in selected:
            sid = s["sentence_id"]
            if sid in completed:
                continue
            if hasattr(api, "set_sentence"):
                api.set_sentence(sid)
            context = paragraph_context(blocks[s["paragraph_id"]], s, cfg["context_chars"])
            row = {key: s[key] for key in ("sentence_id", "paragraph_id", "section", "start", "end", "line_start", "line_end", "original", "original_sha256", "candidate_reasons")}
            row.update({"run_fingerprint": run_fingerprint, "human_status": "UNREVIEWED", "draft_applied": False,
                        "context": context, "status": "processing"})
            split_messages = prompt_messages(templates["splitter"], {"target": s["original"], "paragraph_context": context})
            key = fingerprint({"run": run_fingerprint, "sentence": sid, "role": "splitter", "messages": split_messages})
            reply = api.call("splitter", split_messages, key)
            row["splitter_response"] = reply
            if reply["error"]:
                row["status"] = "splitter_call_failed"
            else:
                try:
                    split = validate_split(reply["payload"])
                    row["proposal"] = split
                except ValueError as exc:
                    row["status"] = str(exc)
                else:
                    if split["decision"] == "KEEP":
                        row["status"] = "KEEP"
                    else:
                        proposal = " ".join(split["sentences"])
                        row["proposed_text"] = proposal
                        row["proposal_sha256"] = digest(proposal)
                        checks = automatic_checks(s["original"], split["sentences"], parser)
                        row["automatic_checks"] = checks
                        if not checks["passed"]:
                            row["status"] = "automatic_REJECT"
                        else:
                            verify_messages = prompt_messages(templates["verifier"], {"original": s["original"],
                                "proposed_sentences": split["sentences"], "paragraph_context": context})
                            verify_key = fingerprint({"run": run_fingerprint, "sentence": sid,
                                "proposal_sha256": row["proposal_sha256"], "role": "verifier", "messages": verify_messages})
                            verification = api.call("verifier", verify_messages, verify_key)
                            row["verifier_response"] = verification
                            if verification["error"]:
                                row["status"] = "verifier_call_failed"
                            else:
                                try:
                                    verdict = validate_verification(verification["payload"])
                                    row["verification"] = verdict
                                except ValueError as exc:
                                    row["status"] = str(exc)
                                else:
                                    passed = all(c["status"] == "PASS" for c in verdict["checks"].values())
                                    row["status"] = "PENDING_HUMAN" if passed else "verifier_REJECT"
                                    row["draft_applied"] = passed
                                    if passed:
                                        row["proposed_syntax"] = [syntax(p["words"], value, cfg)
                                            for value in split["sentences"] for p in parser(value)]
            append_jsonl(audit_path, row)
            completed[sid] = row
            if progress:
                print(json.dumps({"sentence_id": sid, "status": row["status"],
                                  "budget_committed_cny": api.accounts()["budget_committed_cny"]}), flush=True)
    except (BudgetStop, FatalAPI) as exc:
        stop_reason = type(exc).__name__
    summary = render_run(prepared_dir, run_dir, api.accounts(), stop_reason)
    run_manifest = load_json(run_manifest_path)
    run_manifest.update({"status": "stopped" if stop_reason else "completed", "stop_reason": stop_reason, "updated_at": now(),
                         "audit_sha256": digest(audit_path.read_bytes()) if audit_path.exists() else None})
    write_json(run_manifest_path, run_manifest)
    return summary


REVIEW_FIELDS = ["sentence_id", "run_fingerprint", "source_sha256", "original_sha256", "proposal_sha256",
                 "original", "proposed_text", "section", "line_start", "line_end", "decision", "reviewer", "reviewed_at", "reason"]


def render_run(prepared_dir, run_dir, accounts, stop_reason):
    manifest, text, sentences, _ = checked_prepared(prepared_dir)
    run_dir = Path(run_dir)
    run_manifest = load_json(run_dir / "run.json")
    audits = jsonl(run_dir / "audit.jsonl")
    eligible = [a for a in audits if a["draft_applied"]]
    edits = [(a["start"], a["end"], a["original"], a["proposed_text"]) for a in eligible]
    draft = replace_spans(text, edits)
    (run_dir / "simplified.draft.md").write_bytes(draft.encode("utf-8"))
    diff = "".join(difflib.unified_diff(text.splitlines(keepends=True), draft.splitlines(keepends=True),
                                     fromfile="original.md", tofile="simplified.draft.md"))
    (run_dir / "changes.diff").write_bytes(diff.encode("utf-8"))
    # This is a human-owned file: do not overwrite edits on resume. New eligible items append.
    csv_path = run_dir / "human_review.csv"
    existing = []
    if csv_path.exists():
        with csv_path.open(encoding="utf-8-sig", newline="") as stream:
            existing = list(csv.DictReader(stream))
    existing_ids = {a["sentence_id"] for a in existing}
    with csv_path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=REVIEW_FIELDS)
        writer.writeheader()
        writer.writerows(existing)
        for a in eligible:
            if a["sentence_id"] not in existing_ids:
                writer.writerow({**{k: a[k] for k in ("sentence_id", "run_fingerprint", "original_sha256", "proposal_sha256", "original", "proposed_text", "line_start", "line_end")},
                    "source_sha256": manifest["source"]["sha256"], "section": " / ".join(a["section"]), "decision": "UNREVIEWED"})
    state_counts = dict(Counter(a["status"] for a in audits))
    replaced_ids = {a["sentence_id"] for a in eligible}
    after_syntax = [s for s in sentences if s["sentence_id"] not in replaced_ids] + [s for a in eligible for s in a["proposed_syntax"]]
    attempts = accounts["attempts"]
    usage = Counter()
    for attempt in attempts:
        for k, v in ((attempt["settlement"] or {}).get("usage") or {}).items():
            if isinstance(v, int):
                usage[k] += v
    verification_attempts = sum(a["reservation"]["role"] == "verifier" for a in attempts)
    rejection_reasons = Counter()
    for a in audits:
        rejection_reasons.update(a.get("automatic_checks", {}).get("errors", []))
        for key, check in a.get("verification", {}).get("checks", {}).items():
            if check["status"] != "PASS":
                rejection_reasons[key + ":" + check["status"]] += 1
    n = len(audits)
    summary = {"created_at": now(), "run_fingerprint": run_manifest["run_fingerprint"],
        "execution_mode": run_manifest.get("execution_mode", "live"), "replay_provenance": run_manifest.get("replay_provenance"),
        "source_sha256": manifest["source"]["sha256"], "candidate_count_full_document": manifest["candidate_count"],
        "selected_count": len(run_manifest["selected_ids"]), "completed_count": n,
        "pending_execution_count": len(run_manifest["selected_ids"]) - n, "stop_reason": stop_reason,
        "state_counts": state_counts, "draft_changes": len(eligible), "draft_status": "NOT_HUMAN_VERIFIED",
        "split_proposals": sum(a.get("proposal", {}).get("decision") == "SPLIT" for a in audits),
        "keep_rate": state_counts.get("KEEP", 0) / n if n else None,
        "verification_requests_including_retries": verification_attempts,
        "verification_pass_rate": len(eligible) / sum("verification" in a for a in audits) if any("verification" in a for a in audits) else None,
        "rejection_reasons": dict(rejection_reasons), "token_usage_returned_by_api": dict(usage),
        "api_attempts_including_retries": len(attempts), "api_seconds": sum((a["settlement"] or {}).get("seconds", 0) for a in attempts),
        "new_paid_api_attempts_this_run": 0 if run_manifest.get("execution_mode") == "offline_replay" else len(attempts),
        "cost": {k: v for k, v in accounts.items() if k != "attempts"},
        "cost_interpretation": "offpeak-to-peak price range from actual API usage; NOT actual deducted balance; unknown usage retained as reservation",
        "full_document_cost_extrapolation_peak_cny": (accounts["known_usage_cost_peak_cny"] * manifest["candidate_count"] / n) if n and not accounts["unknown_usage_reserved_cny"] and not stop_reason else None,
        "extrapolation_limitations": "10-sentence sample, KEEP/SPLIT mix, sentence lengths and retries can change full-document cost; not a budget authorization",
        "metrics_original": manifest["stats_original_eligible_prose"], "metrics_draft_eligible_prose": means(after_syntax),
        "stanza_initialization_seconds": manifest["parser"]["initialization_seconds"], "stanza_prepare_seconds": manifest["parse_seconds"],
        "limitations": ["Pro and Flash are from the same model family; verification is not statistically independent",
                       "All draft modifications require human semantic review", "No PDF/version/parse-quality certification", "Clause counts are dependency heuristics"]}
    write_json(run_dir / "summary.json", summary)
    cost = summary["cost"]
    report = f"""# Controlled Sentence Splitting — 测试报告

生成时间（UTC）：{summary['created_at']}

本文件是自动运行报告。草稿修改均未被本程序认定为人工核验通过。

执行模式：{summary['execution_mode']}。本次新增付费请求：{summary['new_paid_api_attempts_this_run']}。
离线重验时下列 API 用量、耗时与费用均引用原始真实调用账本，不表示再次付费。来源见 summary.json 的 replay_provenance。

- 全文候选：{manifest['candidate_count']}；抽取：{summary['selected_count']}；完成：{n}；停止原因：{stop_reason or '无'}。
- 状态：`{json.dumps(state_counts, ensure_ascii=False)}`。
- Draft 修改：{len(eligible)}；正式人工批准：本报告不作判断，请查看裁决表和定稿清单。
- API 请求（含重试）：{len(attempts)}；API 耗时：{summary['api_seconds']:.3f} 秒。
- API 返回用量：`{json.dumps(dict(usage), ensure_ascii=False)}`。
- 已知用量按官方单价计算：¥{cost['known_usage_cost_offpeak_cny']:.6f}–¥{cost['known_usage_cost_peak_cny']:.6f}（空闲至高峰）。这不是实际扣款。
- 计费不明请求保留：¥{cost['unknown_usage_reserved_cny']:.6f}；预算占用：¥{cost['budget_committed_cny']:.6f} / ¥{cost['budget_limit_cny']:.2f}。
- 全文高峰价格外推：{summary['full_document_cost_extrapolation_peak_cny']} 元；仅作估算，不能代替全文实测。
- Stanza 初始化：{summary['stanza_initialization_seconds']:.3f} 秒；全文适用段落解析：{summary['stanza_prepare_seconds']:.3f} 秒。
- 原文适用段落统计：`{json.dumps(summary['metrics_original'])}`。
- Draft 适用段落统计：`{json.dumps(summary['metrics_draft_eligible_prose'])}`。

平均句长、依存深度及分句近似值的定义见 prepared.json。句长下降不证明论证复杂度按相同比例下降。
费用使用本次配置的官方人民币高峰价及其半价区间；价格快照见 pricing_snapshot.json。
抽样仅覆盖最多 10 句，整篇成本受句长、KEEP/SPLIT 比例、重试和缓存影响。

审计见 audit.jsonl，修改见 changes.diff，人工裁决见 human_review.csv。
KEEP、拒绝、未处理及调用失败均保留原句。Pro 与 Flash 同属 DeepSeek 家族，模型核验不能替代人工审查。
本模块不证明原文对应评审投稿版本，也不证明 MinerU 解析无误。
"""
    (run_dir / "report.md").write_text(report, encoding="utf-8")
    return summary


@exclusive_run
def finalize(run_dir, review_path=None):
    run_dir = Path(run_dir).resolve()
    run_manifest = load_json(run_dir / "run.json")
    manifest, text, sentences, _ = checked_prepared(run_manifest["prepared_dir"])
    audits = jsonl(run_dir / "audit.jsonl")
    if audits and digest((run_dir / "audit.jsonl").read_bytes()) != run_manifest.get("audit_sha256"):
        raise ValueError("Audit changed after run; cannot apply edited proposals")
    if manifest["source"]["sha256"] != run_manifest["source_sha256"] or fingerprint(manifest) != run_manifest["prepared_fingerprint"]:
        raise ValueError("Prepared input manifest changed after run")
    eligible = {a["sentence_id"]: a for a in audits if a["draft_applied"]}
    review_path = Path(review_path) if review_path else run_dir / "human_review.csv"
    with review_path.open(encoding="utf-8-sig", newline="") as stream:
        reviews = list(csv.DictReader(stream))
    seen, edits, adjudications = set(), [], []
    for review in reviews:
        sid = review["sentence_id"]
        if sid in seen or sid not in eligible:
            raise ValueError("Duplicate or ineligible human review sentence")
        seen.add(sid)
        a = eligible[sid]
        for key, expected in {"run_fingerprint": run_manifest["run_fingerprint"], "source_sha256": manifest["source"]["sha256"],
                              "original_sha256": a["original_sha256"], "proposal_sha256": a["proposal_sha256"],
                              "original": a["original"], "proposed_text": a["proposed_text"]}.items():
            if review.get(key) != expected:
                raise ValueError(f"Stale/edited review {sid}: {key}; modified proposals need a new verification")
        decision = review["decision"]
        if decision not in {"UNREVIEWED", "ACCEPT", "REJECT"}:
            raise ValueError("Invalid human decision")
        if decision != "UNREVIEWED" and any(not review.get(k, "").strip() for k in ("reviewer", "reviewed_at", "reason")):
            raise ValueError("Human decisions require reviewer, reviewed_at and reason")
        if decision == "ACCEPT":
            edits.append((a["start"], a["end"], a["original"], a["proposed_text"]))
        adjudications.append({"sentence_id": sid, "decision": decision,
                             "reviewer": review["reviewer"], "reviewed_at": review["reviewed_at"], "reason": review["reason"]})
    unreviewed = (set(eligible) - seen) | {r["sentence_id"] for r in reviews if r["decision"] == "UNREVIEWED"}
    result = replace_spans(text, edits)
    output = run_dir / "simplified.final.md"
    output.write_bytes(result.encode("utf-8"))
    final = {"created_at": now(), "run_fingerprint": run_manifest["run_fingerprint"],
             "source_sha256": manifest["source"]["sha256"], "output_sha256": digest(output.read_bytes()),
             "audit_sha256": digest((run_dir / "audit.jsonl").read_bytes()) if audits else None,
             "review_file_sha256": digest(review_path.read_bytes()), "accepted_changes": len(edits),
             "unreviewed_count": len(unreviewed), "unreviewed_ids": sorted(unreviewed),
             "execution_complete": run_manifest["status"] == "completed",
             "selected_count": len(run_manifest["selected_ids"]), "candidate_count_full_document": manifest["candidate_count"],
             "all_candidates_processed": len(run_manifest["selected_ids"]) == manifest["candidate_count"] and run_manifest["status"] == "completed",
             "human_review_complete": not unreviewed,
             "status": "REVIEW_COMPLETE" if not unreviewed and run_manifest["status"] == "completed" else "INCOMPLETE",
             "adjudications": adjudications,
             "note": "Only human ACCEPT applied; all other sentences retained. No paper-version or PDF-quality certification."}
    write_json(run_dir / "finalization.json", final)
    return final
