from __future__ import annotations

import hashlib
import json
import os
import functools
import inspect
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SCHEMA_VERSION = 1


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    if isinstance(value, str):
        value = value.encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def fingerprint(value):
    return digest(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")))


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def append_jsonl(path, value):
    with Path(path).open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(value, ensure_ascii=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def write_jsonl(path, values):
    path = Path(path)
    temp = path.with_name(path.name + ".tmp")
    with temp.open("w", encoding="utf-8", newline="\n") as stream:
        for value in values:
            stream.write(json.dumps(value, ensure_ascii=False) + "\n")
    os.replace(temp, path)


def config(path=None):
    value = load_json(path or ROOT / "config.json")
    expected = set(load_json(ROOT / "config.json"))
    if set(value) != expected or value["schema_version"] != SCHEMA_VERSION:
        raise ValueError("Configuration keys/schema do not match v1")
    if value["base_url"] != "https://api.deepseek.com":
        raise ValueError("v1 only sends this credential to the approved official DeepSeek endpoint")
    if value["temperature"] != 0 or value["max_retries"] not in (0, 1):
        raise ValueError("v1 requires temperature=0 and at most one retry")
    for name in ("max_tokens", "context_chars", "timeout_seconds", "long_sentence_words", "max_sentence_chars"):
        if not isinstance(value[name], int) or value[name] <= 0:
            raise ValueError(f"Invalid {name}")
    if not 0 < value["budget_cny"] <= 50:
        raise ValueError("Authorized budget must be in (0, 50] CNY")
    for role in ("splitter_model", "verifier_model"):
        prices = value["prices_cny_per_million"][value[role]]
        if set(prices) != {"input_hit", "input_miss", "output"} or any(p < 0 for p in prices.values()):
            raise ValueError("Invalid model price table")
    return value


def read_source(path):
    raw = Path(path).read_bytes()
    # Decode without universal-newline conversion and retain a UTF-8 BOM as a character.
    text = raw.decode("utf-8")
    return text, {"sha256": digest(raw), "bytes": len(raw), "chars": len(text),
                  "encoding": "utf-8", "bom": raw.startswith(b"\xef\xbb\xbf"),
                  "newlines": {"crlf": text.count("\r\n"), "lf": text.count("\n") - text.count("\r\n")}}


def replace_spans(text, edits):
    previous_start = len(text)
    for start, end, original, replacement in sorted(edits, reverse=True):
        if not 0 <= start < end <= previous_start or text[start:end] != original:
            raise ValueError("Overlapping, stale, or invalid source offsets")
        text = text[:start] + replacement + text[end:]
        previous_start = start
    return text


def exclusive_run(function):
    """Prevent overlapping paid runs/finalization in a single run directory."""
    @functools.wraps(function)
    def guarded(*args, **kwargs):
        directory = Path(inspect.signature(function).bind(*args, **kwargs).arguments["run_dir"]).resolve()
        directory.mkdir(parents=True, exist_ok=True)
        lock = directory / ".run.lock"
        try:
            stream = lock.open("x", encoding="utf-8")
        except FileExistsError:
            raise ValueError("Run directory locked; if a process crashed, verify it exited before removing .run.lock") from None
        try:
            with stream:
                stream.write(str(os.getpid()))
            return function(*args, **kwargs)
        finally:
            lock.unlink()
    return guarded
