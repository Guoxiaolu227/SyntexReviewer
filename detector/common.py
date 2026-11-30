from __future__ import annotations

import hashlib
import json
import os
import random
import re
from datetime import datetime, timezone
from pathlib import Path

CONDITIONS = ("O-D1", "S-D1", "O-D2", "S-D2")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path) -> str:
    return sha256_bytes(Path(path).read_bytes())


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def append_jsonl(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(value, ensure_ascii=False) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def load_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


_SECTION = re.compile(r"^=== (SYSTEM|USER) ===\s*$", re.M)


def load_prompt_template(path):
    """Return (system_prompt, user_template, prompt_sha256) from a frozen prompt file.

    The SHA-256 covers the full file bytes so any prompt edit changes the recorded version.
    """
    raw = Path(path).read_bytes()
    text = raw.decode("utf-8")
    marks = list(_SECTION.finditer(text))
    names = [m.group(1) for m in marks]
    if names != ["SYSTEM", "USER"]:
        raise ValueError("Prompt file must contain exactly '=== SYSTEM ===' then '=== USER ===' sections")
    system = text[marks[0].end():marks[1].start()].strip()
    user = text[marks[1].end():].strip()
    return system, user, sha256_bytes(raw)


def render_user_prompt(template, paper_id, title, manuscript_text, extra=None):
    # Single-pass placeholder substitution: inserted values (manuscript, stage JSON) are never re-scanned,
    # and braces elsewhere in the template or manuscript are never interpreted.
    values = {"paper_id": paper_id, "title": title, "manuscript_text": manuscript_text, **(extra or {})}
    pattern = re.compile(r"\{(" + "|".join(re.escape(k) for k in values) + r")\}")
    return pattern.sub(lambda m: values[m.group(1)], template)


def randomize_paper_conditions(paper_ids, seed):
    """Deterministic per-paper permutation of the four conditions, independent of input order."""
    result = {}
    for paper_id in sorted(paper_ids):
        rng = random.Random(f"{seed}:{paper_id}")
        order = list(CONDITIONS)
        rng.shuffle(order)
        result[paper_id] = order
    return result
