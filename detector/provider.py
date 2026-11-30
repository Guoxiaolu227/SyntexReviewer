"""Bounded, auditable chat-completion client for D1/D2 (multi-provider, OpenAI-compatible)."""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .common import append_jsonl, load_jsonl, sha256_text, utc_now
from .schema import parse_json_content

RETRYABLE_STATUS = {408, 429, 500, 502, 503, 504}


class BudgetStop(RuntimeError):
    pass


class FatalAPI(RuntimeError):
    pass


def resolve_api_key(key_env):
    """Read the credential from the process environment, falling back to the Windows user environment.

    The value is returned to the caller only; it is never printed, logged or persisted.
    """
    value = os.environ.get(key_env)
    if not value and os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
                value = winreg.QueryValueEx(key, key_env)[0]
        except OSError:
            value = None
    if not value:
        raise ValueError(f"Missing credential environment variable: {key_env}")
    return value


def token_upper_bound(messages):
    # UTF-8 bytes upper-bound BPE tokens; add framing overhead.
    return len(json.dumps(messages, ensure_ascii=False).encode("utf-8")) + 1024


def usage_cost(usage, prices):
    if not isinstance(usage, dict):
        return None
    prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if not isinstance(prompt, int) or not isinstance(completion, int) or min(prompt, completion) < 0:
        return None
    hits = usage.get("prompt_cache_hit_tokens")
    if hits is None:
        hits = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0
    if not isinstance(hits, int) or not 0 <= hits <= prompt:
        hits = 0
    return (hits * prices["input_hit"] + (prompt - hits) * prices["input_miss"] + completion * prices["output"]) / 1_000_000


PRE_CONNECT_NAMES = {"ConnectError", "ConnectTimeout", "gaierror", "ConnectionRefusedError", "PermissionError"}
PRE_CONNECT_WINERRORS = {10013, 10051, 10061, 10065, 11001}


def _import_openai():
    """Import openai with a clear diagnostic for the Anaconda-venv Windows `_ssl` DLL failure."""
    if os.name == "nt" and sys.prefix != sys.base_prefix:
        dll_dir = Path(sys.base_prefix) / "Library" / "bin"
        if dll_dir.is_dir():
            try:
                os.add_dll_directory(str(dll_dir))
            except OSError:
                pass
    try:
        from openai import OpenAI
    except ImportError as exc:
        text = str(exc)
        if "_ssl" in text or "DLL load failed" in text:
            raise RuntimeError(
                "Windows OpenSSL DLLs failed to load in this Anaconda-derived venv (_ssl DLL load failed). "
                "Run the detector with the base interpreter instead, e.g. "
                "`D:\\anaconda3\\python.exe -m detector ...` (native OpenSSL and openai installed).") from exc
        raise
    return OpenAI


def classify_connection_error(exc):
    """Return (pre_connect, local_blocked). pre_connect means the failure happened before any request
    could have reached the server, so no server-side billing is possible. Read/protocol errors,
    timeouts after sending, and HTTP errors are never classified as pre-connect."""
    if type(exc).__name__ != "APIConnectionError":
        return False, False
    seen, stack, pre, blocked = set(), [(exc, 0)], False, False
    while stack:
        err, depth = stack.pop()
        if err is None or id(err) in seen or depth > 6:
            continue
        seen.add(id(err))
        name, winerror = type(err).__name__, getattr(err, "winerror", None)
        if name in PRE_CONNECT_NAMES or winerror in PRE_CONNECT_WINERRORS:
            pre = True
        if isinstance(err, PermissionError) or winerror == 10013:
            blocked = True
        stack.extend([(err.__cause__, depth + 1), (err.__context__, depth + 1)])
    return pre, pre and blocked


class DetectorAPI:
    def __init__(self, provider_cfg, ledger_dir, budget_cny, client=None, sleep=time.sleep):
        self.cfg, self.directory, self.budget = provider_cfg, Path(ledger_dir), float(budget_cny)
        self.ledger_path = self.directory / "requests.jsonl"
        self.sleep = sleep
        if client is None:
            OpenAI = _import_openai()
            client = OpenAI(api_key=resolve_api_key(provider_cfg["key_env"]), base_url=provider_cfg["base_url"],
                            timeout=provider_cfg["timeout_seconds"], max_retries=0)
        self.client = client

    @contextmanager
    def _lock(self):
        lock = self.directory / ".budget.lock"
        self.directory.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + 10
        while True:
            try:
                stream = lock.open("x", encoding="utf-8")
                break
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise BudgetStop("Budget ledger locked; verify no process is running before removing the lock") from None
                time.sleep(.02)
        try:
            with stream:
                stream.write(str(os.getpid()))
            yield
        finally:
            lock.unlink()

    def committed_cny(self):
        reserved, settled = {}, {}
        for item in load_jsonl(self.ledger_path):
            (reserved if item["event"] == "reserve" else settled)[item["attempt_id"]] = item
        total = 0.0
        for aid, reservation in reserved.items():
            settlement = settled.get(aid)
            cost = settlement.get("estimated_cost_cny") if settlement else None
            total += cost if cost is not None else reservation["reserved_cny"]  # unknown usage is never free
        return total

    def call(self, messages, meta=None):
        """One independent-context request with retries. Returns an attempt-record dict (never raises on
        ordinary API/parse failure; raises FatalAPI for 401/402/403 and BudgetStop when over budget)."""
        prices = self.cfg["prices_cny_per_million"]
        input_bound = token_upper_bound(messages)
        reserve = (input_bound * prices["input_miss"] + self.cfg["max_tokens"] * prices["output"]) / 1_000_000
        input_sha = sha256_text(json.dumps(messages, ensure_ascii=False, sort_keys=True))
        record = None
        for attempt in range(self.cfg["max_retries"] + 1):
            aid = uuid.uuid4().hex
            with self._lock():
                if self.committed_cny() + reserve > self.budget:
                    raise BudgetStop("Insufficient budget for the next conservative reservation")
                append_jsonl(self.ledger_path, {"event": "reserve", "attempt_id": aid, "at": utc_now(),
                    "provider": self.cfg["provider"], "model": self.cfg["model"], "attempt": attempt + 1,
                    "input_sha256": input_sha, "input_token_upper_bound": input_bound, "reserved_cny": reserve,
                    "meta": meta})
            started = time.perf_counter()
            usage = request_id = error = status = raw = finish_reason = response_model = None
            pre_connect = local_blocked = False
            try:
                kwargs = dict(model=self.cfg["model"], messages=messages, temperature=self.cfg["temperature"],
                              max_tokens=self.cfg["max_tokens"])
                if self.cfg.get("response_format"):
                    kwargs["response_format"] = self.cfg["response_format"]
                if self.cfg.get("extra_body"):
                    kwargs["extra_body"] = self.cfg["extra_body"]
                response = self.client.chat.completions.create(**kwargs)
                request_id = getattr(response, "_request_id", None) or getattr(response, "id", None)
                response_model = getattr(response, "model", None)
                usage = response.usage.model_dump() if getattr(response, "usage", None) else None
                choice = response.choices[0] if response.choices else None
                finish_reason = choice.finish_reason if choice else None
                raw = choice.message.content if choice else None
                if not raw or not str(raw).strip():
                    error = "empty_content"
                elif finish_reason != "stop":
                    error = f"non_stop_finish:{finish_reason}"
            except Exception as exc:  # never log repr(exc)/headers/bodies: they may echo credentials
                error = type(exc).__name__
                status = getattr(exc, "status_code", None)
                request_id = getattr(exc, "request_id", None)
                pre_connect, local_blocked = classify_connection_error(exc)
            payload, parse_mode = parse_json_content(raw) if raw else (None, "parse_failed")
            if error is None and payload is None:
                error = "invalid_json"
            cost = usage_cost(usage, prices)
            error_detail = None
            billing_note = "computed from usage and configured prices; not an actual account debit"
            if pre_connect:
                # No connection was established, so the server cannot have billed. Still logged (P1 #8).
                cost = 0.0
                error_detail = "pre_connect_local_blocked" if local_blocked else "pre_connect_failed"
                billing_note = "no connection established before failure; zero server billing"
            seconds = time.perf_counter() - started
            append_jsonl(self.ledger_path, {"event": "settle", "attempt_id": aid, "at": utc_now(),
                "provider": self.cfg["provider"], "requested_model": self.cfg["model"], "response_model": response_model,
                "request_id": request_id, "seconds": seconds, "usage": usage, "estimated_cost_cny": cost,
                "finish_reason": finish_reason, "error": error, "error_detail": error_detail, "http_status": status,
                "parse_mode": parse_mode, "temperature": self.cfg["temperature"],
                "extra_body": self.cfg.get("extra_body"), "billing_note": billing_note})
            retryable = status in RETRYABLE_STATUS or error in {"APITimeoutError", "APIConnectionError", "empty_content"}
            if local_blocked:
                retryable = False  # a locally blocked socket will not recover on retry
            record = {"attempt_id": aid, "attempt": attempt + 1, "provider": self.cfg["provider"],
                      "requested_model": self.cfg["model"], "response_model": response_model, "request_id": request_id,
                      "input_sha256": input_sha, "temperature": self.cfg["temperature"],
                      "extra_body": self.cfg.get("extra_body"), "usage": usage, "estimated_cost_cny": cost,
                      "seconds": seconds, "finish_reason": finish_reason, "error": error, "error_detail": error_detail,
                      "http_status": status, "parse_mode": parse_mode, "raw_content": raw, "payload": payload}
            if status in {401, 402, 403}:
                raise FatalAPI(f"API stopped with HTTP {status}; credential value not logged")
            if error and retryable and attempt < self.cfg["max_retries"]:
                self.sleep(2 ** attempt)
                continue
            return record
        return record
