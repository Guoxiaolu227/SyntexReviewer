"""Thread-safe, auditable OpenAI-compatible client for LLM Judge evaluation calls."""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from detector.common import append_jsonl, load_jsonl, sha256_text, utc_now
from detector.provider import (
    RETRYABLE_STATUS,
    BudgetStop,
    FatalAPI,
    _import_openai,
    classify_connection_error,
    resolve_api_key,
    token_upper_bound,
    usage_cost,
)
from detector.schema import parse_json_content


class EvaluationAPI:
    """Bounded, thread-safe API wrapper with shared reserve/settle ledger and reasoning token tracking."""

    def __init__(self, judge_cfg, ledger_dir, budget_cny, client=None, sleep=time.sleep):
        self.cfg = judge_cfg
        self.directory = Path(ledger_dir)
        self.budget = float(budget_cny)
        self.ledger_path = self.directory / "requests.jsonl"
        self.sleep = sleep
        self._thread_lock = threading.Lock()
        if client is None:
            OpenAI = _import_openai()
            client = OpenAI(
                api_key=resolve_api_key(judge_cfg["key_env"]),
                base_url=judge_cfg["base_url"],
                timeout=judge_cfg["timeout_seconds"],
                max_retries=0,
            )
        self.client = client

    @contextmanager
    def _lock(self):
        lock = self.directory / ".budget.lock"
        self.directory.mkdir(parents=True, exist_ok=True)
        with self._thread_lock:
            deadline = time.monotonic() + 30
            while True:
                try:
                    stream = lock.open("x", encoding="utf-8")
                    break
                except (FileExistsError, PermissionError):
                    if time.monotonic() >= deadline:
                        raise BudgetStop(
                            "Evaluation budget ledger locked; verify no process is running before removing the lock"
                        ) from None
                    time.sleep(0.02)
            try:
                with stream:
                    stream.write(f"{os.getpid()}:{threading.get_ident()}")
                yield
            finally:
                lock.unlink(missing_ok=True)

    def committed_cny(self):
        reserved, settled = {}, {}
        for item in load_jsonl(self.ledger_path):
            (reserved if item["event"] == "reserve" else settled)[item["attempt_id"]] = item
        total = 0.0
        for aid, reservation in reserved.items():
            settlement = settled.get(aid)
            cost = settlement.get("estimated_cost_cny") if settlement else None
            total += cost if cost is not None else reservation["reserved_cny"]
        return total

    def call(self, messages, meta=None):
        """Execute one independent-context Judge request with conservative budget accounting and retries."""
        prices = self.cfg["prices_cny_per_million"]
        input_bound = token_upper_bound(messages)
        reserve = (input_bound * prices["input_miss"] + self.cfg["max_tokens"] * prices["output"]) / 1_000_000
        input_sha = sha256_text(json.dumps(messages, ensure_ascii=False, sort_keys=True))
        judge_name = self.cfg.get("name", self.cfg.get("provider", "judge"))
        record = None
        for attempt in range(self.cfg["max_retries"] + 1):
            aid = uuid.uuid4().hex
            with self._lock():
                if self.committed_cny() + reserve > self.budget:
                    raise BudgetStop("Insufficient evaluation budget for the next conservative reservation")
                append_jsonl(
                    self.ledger_path,
                    {
                        "event": "reserve",
                        "attempt_id": aid,
                        "at": utc_now(),
                        "judge": judge_name,
                        "model": self.cfg["model"],
                        "attempt": attempt + 1,
                        "input_sha256": input_sha,
                        "input_token_upper_bound": input_bound,
                        "reserved_cny": reserve,
                        "meta": meta,
                    },
                )
            started = time.perf_counter()
            usage = request_id = error = status = raw = finish_reason = response_model = None
            reasoning_tokens = None
            reasoning_content_chars = 0
            pre_connect = local_blocked = False
            try:
                kwargs = dict(
                    model=self.cfg["model"],
                    messages=messages,
                    temperature=self.cfg["temperature"],
                    max_tokens=self.cfg["max_tokens"],
                )
                if self.cfg.get("response_format"):
                    kwargs["response_format"] = self.cfg["response_format"]
                if self.cfg.get("reasoning_effort"):
                    kwargs["reasoning_effort"] = self.cfg["reasoning_effort"]
                if self.cfg.get("extra_body"):
                    kwargs["extra_body"] = self.cfg["extra_body"]
                response = self.client.chat.completions.create(**kwargs)
                request_id = getattr(response, "_request_id", None) or getattr(response, "id", None)
                response_model = getattr(response, "model", None)
                usage = response.usage.model_dump() if getattr(response, "usage", None) else None
                if isinstance(usage, dict):
                    comp_details = usage.get("completion_tokens_details")
                    if isinstance(comp_details, dict):
                        rt = comp_details.get("reasoning_tokens")
                        if isinstance(rt, int):
                            reasoning_tokens = rt
                choice = response.choices[0] if response.choices else None
                finish_reason = choice.finish_reason if choice else None
                message = choice.message if choice else None
                raw = message.content if message else None
                rc = getattr(message, "reasoning_content", None) if message else None
                reasoning_content_chars = len(rc) if isinstance(rc, str) else 0
                if not raw or not str(raw).strip():
                    error = "empty_content"
                elif finish_reason != "stop":
                    error = f"non_stop_finish:{finish_reason}"
            except Exception as exc:
                error = type(exc).__name__
                status = getattr(exc, "status_code", None)
                request_id = getattr(exc, "request_id", None)
                pre_connect, local_blocked = classify_connection_error(exc)

            payload, parse_mode = parse_json_content(raw) if raw else (None, "parse_failed")
            if error is None and payload is None:
                error = "invalid_json"
            cost = usage_cost(usage, prices)
            error_detail = None
            billing_note = f"{self.cfg.get('price_policy', 'estimated_from_usage')}; not an actual account debit"
            if pre_connect:
                cost = 0.0
                error_detail = "pre_connect_local_blocked" if local_blocked else "pre_connect_failed"
                billing_note = "no connection established before failure; zero server billing"
            seconds = time.perf_counter() - started
            with self._lock():
                append_jsonl(
                    self.ledger_path,
                    {
                        "event": "settle",
                        "attempt_id": aid,
                        "at": utc_now(),
                        "judge": judge_name,
                        "requested_model": self.cfg["model"],
                        "response_model": response_model,
                        "request_id": request_id,
                        "seconds": seconds,
                        "usage": usage,
                        "reasoning_tokens": reasoning_tokens,
                        "reasoning_content_chars": reasoning_content_chars,
                        "estimated_cost_cny": cost,
                        "finish_reason": finish_reason,
                        "error": error,
                        "error_detail": error_detail,
                        "http_status": status,
                        "parse_mode": parse_mode,
                        "temperature": self.cfg["temperature"],
                        "reasoning_effort": self.cfg.get("reasoning_effort"),
                        "extra_body": self.cfg.get("extra_body"),
                        "billing_note": billing_note,
                    },
                )
            retryable = status in RETRYABLE_STATUS or error in {"APITimeoutError", "APIConnectionError", "empty_content"}
            if local_blocked:
                retryable = False
            record = {
                "attempt_id": aid,
                "attempt": attempt + 1,
                "judge": judge_name,
                "requested_model": self.cfg["model"],
                "response_model": response_model,
                "request_id": request_id,
                "input_sha256": input_sha,
                "temperature": self.cfg["temperature"],
                "reasoning_effort": self.cfg.get("reasoning_effort"),
                "extra_body": self.cfg.get("extra_body"),
                "usage": usage,
                "reasoning_tokens": reasoning_tokens,
                "reasoning_content_chars": reasoning_content_chars,
                "estimated_cost_cny": cost,
                "seconds": seconds,
                "finish_reason": finish_reason,
                "error": error,
                "error_detail": error_detail,
                "http_status": status,
                "parse_mode": parse_mode,
                "raw_content": raw,
                "payload": payload,
            }
            if status in {401, 402, 403}:
                raise FatalAPI(f"API stopped with HTTP {status}; credential value not logged")
            if error and retryable and attempt < self.cfg["max_retries"]:
                self.sleep(2 ** attempt)
                continue
            return record
        return record
