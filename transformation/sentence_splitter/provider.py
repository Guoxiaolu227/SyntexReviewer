"""Bounded serial API calls with durable, pessimistic cost reservations."""
from __future__ import annotations

import json
import os
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from .common import append_jsonl, fingerprint, jsonl, now


class BudgetStop(RuntimeError):
    pass


class FatalAPI(RuntimeError):
    pass


def token_upper_bound(messages):
    # Each UTF-8 byte is a conservative upper bound on BPE tokens; reserve framing overhead too.
    return len(json.dumps(messages, ensure_ascii=False).encode("utf-8")) + 1024


def usage_cost(usage, prices):
    if not isinstance(usage, dict):
        return None
    prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if not isinstance(prompt, int) or not isinstance(completion, int) or min(prompt, completion) < 0:
        return None
    hits = usage.get("prompt_cache_hit_tokens")
    if hits is None:
        hits = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
    if not isinstance(hits, int) or not 0 <= hits <= prompt:
        return None
    return (hits * prices["input_hit"] + (prompt - hits) * prices["input_miss"] + completion * prices["output"]) / 1_000_000


class API:
    def __init__(self, cfg, directory, client=None):
        self.cfg, self.directory = cfg, Path(directory)
        self.ledger_path = self.directory / "requests.jsonl"
        self.response_dir = self.directory / "responses"
        if client is None:
            from openai import OpenAI
            key = os.environ.get(cfg["key_env"])
            if not key:
                raise ValueError(f"Missing credential environment variable: {cfg['key_env']}")
            client = OpenAI(api_key=key, base_url=cfg["base_url"], timeout=cfg["timeout_seconds"], max_retries=0)
        self.client = client

    def accounts(self):
        with self.ledger_lock():
            return self._accounts()

    def _accounts(self):
        # An interrupted request remains reserved. Unknown usage is never treated as free.
        reservations, settlements = {}, {}
        for item in jsonl(self.ledger_path):
            if item["event"] == "reserve":
                reservations[item["attempt_id"]] = item
            elif item["event"] == "settle":
                settlements[item["attempt_id"]] = item
        known, unknown, attempts = 0.0, 0.0, []
        for aid, reservation in reservations.items():
            settlement = settlements.get(aid)
            if settlement is not None and settlement.get("computed_peak_cny") is not None:
                known += settlement["computed_peak_cny"]
            else:
                unknown += reservation["reserved_cny"]
            attempts.append({"reservation": reservation, "settlement": settlement})
        return {"known_usage_cost_peak_cny": known, "known_usage_cost_offpeak_cny": known / 2,
                "unknown_usage_reserved_cny": unknown, "budget_committed_cny": known + unknown,
                "budget_limit_cny": self.cfg["budget_cny"], "attempts": attempts}

    @contextmanager
    def ledger_lock(self):
        lock = self.directory / ".budget.lock"
        self.directory.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + 10
        while True:
            try:
                stream = lock.open("x", encoding="utf-8")
                break
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise BudgetStop("Shared budget ledger locked; verify process exited before removing lock") from None
                time.sleep(.02)
        try:
            with stream:
                stream.write(str(os.getpid()))
            yield
        finally:
            lock.unlink()

    def call(self, role, messages, cache_key):
        self.response_dir.mkdir(parents=True, exist_ok=True)
        model = self.cfg[role + "_model"]
        prices = self.cfg["prices_cny_per_million"][model]
        cached_path = self.response_dir / (cache_key + ".json")
        if cached_path.exists():
            from .common import load_json
            return load_json(cached_path)
        input_bound = token_upper_bound(messages)
        reserve = (input_bound * prices["input_miss"] + self.cfg["max_tokens"] * prices["output"]) / 1_000_000
        last_result = None
        for attempt in range(self.cfg["max_retries"] + 1):
            aid = uuid.uuid4().hex
            with self.ledger_lock():
                if self._accounts()["budget_committed_cny"] + reserve > self.cfg["budget_cny"]:
                    raise BudgetStop("Insufficient budget for next conservative reservation")
                append_jsonl(self.ledger_path, {"event": "reserve", "attempt_id": aid, "at": now(), "role": role,
                    "model": model, "attempt": attempt + 1, "cache_key": cache_key,
                    "request_fingerprint": fingerprint(messages), "input_token_upper_bound": input_bound,
                    "reserved_cny": reserve, "prices_cny_per_million": prices})
            started = time.perf_counter()
            usage, request_id, error, status, payload, retryable = None, None, None, None, None, False
            finish_reason, response_model = None, None
            try:
                response = self.client.chat.completions.create(
                    model=model, messages=messages, temperature=self.cfg["temperature"],
                    max_tokens=self.cfg["max_tokens"], response_format={"type": "json_object"},
                    extra_body={"thinking": {"type": "disabled"}})
                request_id = getattr(response, "_request_id", None) or getattr(response, "id", None)
                response_model = getattr(response, "model", None)
                usage = response.usage.model_dump() if response.usage else None
                finish_reason = response.choices[0].finish_reason if response.choices else None
                content = response.choices[0].message.content if response.choices else None
                if finish_reason != "stop":
                    error = "non_stop_finish"
                elif not content or not content.strip():
                    error, retryable = "empty_json", True
                else:
                    try:
                        payload = json.loads(content)
                    except (ValueError, TypeError):
                        error = "invalid_json"
                # Save raw final content (not reasoning traces) for audit, including malformed output.
                raw_content = content
            except Exception as exc:
                # Never log repr(exc), response headers, request bodies, or credentials.
                error = type(exc).__name__
                status = getattr(exc, "status_code", None)
                request_id = getattr(exc, "request_id", None)
                retryable = status in {408, 429, 500, 502, 503, 504} or error in {"APITimeoutError", "APIConnectionError"}
                raw_content = None
            cost = usage_cost(usage, prices)
            settlement = {"event": "settle", "attempt_id": aid, "at": now(), "role": role,
                "model": model, "response_model": response_model, "request_id": request_id, "seconds": time.perf_counter() - started,
                "usage": usage, "computed_peak_cny": cost, "computed_offpeak_cny": None if cost is None else cost / 2,
                "error": error, "http_status": status, "finish_reason": finish_reason,
                "billing_note": "computed_from_usage; not an actual account debit"}
            with self.ledger_lock():
                append_jsonl(self.ledger_path, settlement)
            result = {"payload": payload, "error": error, "request_id": request_id, "attempt_id": aid,
                      "raw_content": raw_content, "model": model, "finish_reason": finish_reason}
            from .common import write_json
            write_json(self.response_dir / (aid + ".attempt.json"), result)
            last_result = result
            if status in {401, 402, 403}:
                raise FatalAPI(f"API stopped: HTTP {status}; credential value not logged")
            if error and retryable and attempt < self.cfg["max_retries"]:
                time.sleep(1)
                continue
            write_json(cached_path, result)
            return result
        return last_result
