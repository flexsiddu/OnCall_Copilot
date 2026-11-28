"""Nvidia NIM LLM client with native tool calling.

Reads model IDs from ``config.yaml`` (never hard-coded). Uses Tenacity
exponential backoff for rate limits and timeouts. After the primary model's
retries are exhausted, switches to the fallback model; after that raises an
escalation so a human can take over. Tracks tokens per incident
(``trace_id``) and enforces the per-incident token budget.

Fault injection: the env var ``FAULT_INJECT_LLM_429=N`` makes the first *N*
model calls return HTTP 429 so the retry/fallback path (EVAL-005) is testable
without a real Nvidia NIM key.

The actual completion is performed by ``_raw_complete`` which wraps the
OpenAI-compatible Nvidia NIM client. Unit tests can replace it (or pass a
stub callable) so no network is required.

Global rate limiting: approximately 30 model calls per minute with burst
allowance.
"""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx
import yaml
from openai import APIStatusError, APITimeoutError, OpenAI
from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

DEFAULT_CONFIG_PATH = "config.yaml"

# Total attempts per model (initial call + retries). After the primary model
# exhausts these attempts we switch to the fallback model.
MAX_PRIMARY_ATTEMPTS = 2
MAX_FALLBACK_ATTEMPTS = 2

# Status codes that Tenacity retries with exponential backoff.
RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}

# Global rate limiting
DEFAULT_MAX_CALLS_PER_MINUTE = 30
DEFAULT_BURST_ALLOWANCE = 5


def _load_config(path: str = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    """Load *config.yaml*, resolving relative paths against the repo root."""
    config_path = Path(path)
    if not config_path.is_absolute():
        config_path = Path(__file__).resolve().parent.parent / path
    with open(config_path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _retryable(exc: BaseException) -> bool:
    """True if *exc* is a rate-limit or transient timeout worth retrying."""
    if isinstance(exc, APITimeoutError):
        return True
    if isinstance(exc, APIStatusError):
        return exc.status_code in RETRYABLE_STATUS_CODES
    return False


# --------------------------------------------------------------------------- #
# Exceptions
# --------------------------------------------------------------------------- #


class LLMEscalation(Exception):
    """Raised when the LLM layer cannot produce a usable answer and a human
    must take over (create an escalated ticket)."""


class TokenBudgetExceeded(LLMEscalation):
    """Raised when the per-incident token budget is exhausted."""


class RateLimitExceeded(LLMEscalation):
    """Raised when the global rate limit is exceeded."""


# --------------------------------------------------------------------------- #
# Call result
# --------------------------------------------------------------------------- #


@dataclass
class LLMCall:
    """The parsed result of a single model call."""

    content: str | None = None
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0


# --------------------------------------------------------------------------- #
# Rate limiter
# --------------------------------------------------------------------------- #


class RateLimiter:
    """Token bucket rate limiter for global model call rate limiting."""

    def __init__(
        self,
        max_calls_per_minute: int = DEFAULT_MAX_CALLS_PER_MINUTE,
        burst_allowance: int = DEFAULT_BURST_ALLOWANCE,
    ) -> None:
        self.max_calls_per_minute = max_calls_per_minute
        self.burst_allowance = burst_allowance
        self._tokens = float(burst_allowance)
        self._last_refill = time.monotonic()
        self._lock = threading.Lock()

    def _refill(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last_refill
        # Refill at rate of max_calls_per_minute / 60 per second
        refill_rate = self.max_calls_per_minute / 60.0
        self._tokens = min(self.burst_allowance, self._tokens + elapsed * refill_rate)
        self._last_refill = now

    def acquire(self, blocking: bool = True, timeout: float | None = None) -> bool:
        """Acquire a token for a model call.

        Returns True if acquired, False if not acquired and not blocking.
        """
        deadline = time.monotonic() + timeout if timeout is not None else None
        while True:
            with self._lock:
                self._refill()
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return True
                if not blocking:
                    return False
            # Wait a bit before retrying
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                time.sleep(min(0.1, remaining))
            else:
                time.sleep(0.1)

    def release(self) -> None:
        """Release a token (not used in current implementation)."""
        with self._lock:
            self._tokens = min(self.burst_allowance, self._tokens + 1.0)


# Global rate limiter instance
_global_rate_limiter: RateLimiter | None = None


def get_global_rate_limiter() -> RateLimiter:
    """Get or create the global rate limiter."""
    global _global_rate_limiter
    if _global_rate_limiter is None:
        _global_rate_limiter = RateLimiter()
    return _global_rate_limiter


# --------------------------------------------------------------------------- #
# LLM client
# --------------------------------------------------------------------------- #


class LLMClient:
    """Nvidia NIM chat client with retries, fallback, token budgeting, and global rate limiting."""

    def __init__(
        self,
        config_path: str = DEFAULT_CONFIG_PATH,
        openai_client: OpenAI | None = None,
        complete_fn: Callable[..., Any] | None = None,
        rate_limiter: RateLimiter | None = None,
    ) -> None:
        self.config = _load_config(path=config_path)
        self.api_key = os.environ.get("NVIDIA_API_KEY", "")
        nim_cfg = self.config.get("nim", {})
        self.base_url = nim_cfg.get("base_url", "https://integrate.api.nvidia.com/v1")
        self.models: dict[str, str] = self.config.get("models", {})
        self.budget: int = int(
            self.config.get("budgets", {}).get("token_budget_per_incident", 20_000)
        )

        # Per-incident token usage: trace_id -> total tokens.
        self._tokens: dict[str, int] = {}

        # Fault injection: first N calls return HTTP 429.
        self._fault_inject_remaining = int(
            os.environ.get("FAULT_INJECT_LLM_429", "0") or "0"
        )

        # Injectable completion. When *complete_fn* is given it replaces the
        # real Nvidia NIM call (used by unit tests / stubs). Otherwise the
        # OpenAI-compatible NIM client is used.
        self._complete_fn = complete_fn
        self._client = openai_client

        # Rate limiter
        self._rate_limiter = rate_limiter or get_global_rate_limiter()

    # ------------------------------------------------------------------ #
    # Configuration helpers
    # ------------------------------------------------------------------ #

    def model_for(self, role: str) -> str:
        """Return the configured model ID for *role* (never hard-coded)."""
        return self.models.get(role, "")

    # ------------------------------------------------------------------ #
    # Token budget
    # ------------------------------------------------------------------ #

    def tokens_used(self, trace_id: str) -> int:
        return self._tokens.get(trace_id, 0)

    def _check_budget(self, trace_id: str) -> None:
        if self.tokens_used(trace_id) >= self.budget:
            raise TokenBudgetExceeded(
                f"token budget ({self.budget}) exhausted for trace {trace_id}"
            )

    def _add_tokens(self, trace_id: str, call: LLMCall) -> None:
        self._tokens[trace_id] = self.tokens_used(trace_id) + call.total_tokens
        if self.tokens_used(trace_id) > self.budget:
            raise TokenBudgetExceeded(
                f"token budget ({self.budget}) exceeded for trace {trace_id} "
                f"after {call.total_tokens} tokens (total {self.tokens_used(trace_id)})"
            )

    # ------------------------------------------------------------------ #
    # Fault injection
    # ------------------------------------------------------------------ #

    def _maybe_fault_inject(self) -> None:
        """If fault injection is active, consume one call and raise HTTP 429."""
        if self._fault_inject_remaining > 0:
            self._fault_inject_remaining -= 1
            response = httpx.Response(
                429,
                request=httpx.Request("POST", "https://api.nvidia.com/v1/chat/completions"),
            )
            raise APIStatusError(
                "rate limited (fault injection)",
                response=response,
                body=None,
            )

    # ------------------------------------------------------------------ #
    # Completion
    # ------------------------------------------------------------------ #

    def _raw_complete(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        temperature: float,
        max_tokens: int,
    ) -> Any:
        """Perform a single chat completion (real NIM client or injected stub)."""
        if self._complete_fn is not None:
            return self._complete_fn(
                model=model,
                messages=messages,
                tools=tools,
                temperature=temperature,
                max_tokens=max_tokens,
            )

        if self._client is None:
            self._client = OpenAI(base_url=self.base_url, api_key=self.api_key)

        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"
        return self._client.chat.completions.create(**kwargs)

    def _single_call(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        temperature: float,
        max_tokens: int,
        trace_id: str,
    ) -> LLMCall:
        """One completion attempt, including fault injection."""
        self._maybe_fault_inject()
        # Acquire rate limiter token
        if not self._rate_limiter.acquire(blocking=True, timeout=30.0):
            raise RateLimitExceeded("Global rate limit exceeded for model calls")
        try:
            response = self._raw_complete(
                model=model,
                messages=messages,
                tools=tools,
                temperature=temperature,
                max_tokens=max_tokens,
            )
        finally:
            # Rate limiter token is consumed on acquire, not released
            pass
        return self._parse_response(response)

    @staticmethod
    def _parse_response(response: Any) -> LLMCall:
        choice = response.choices[0]
        message = choice.message

        tool_calls: list[dict[str, Any]] = []
        if message.tool_calls:
            for tc in message.tool_calls:
                tool_calls.append(
                    {
                        "id": getattr(tc, "id", None),
                        "name": tc.function.name,
                        "arguments": tc.function.arguments,
                    }
                )

        usage = getattr(response, "usage", None)
        return LLMCall(
            content=getattr(message, "content", None),
            tool_calls=tool_calls,
            model=getattr(response, "model", ""),
            prompt_tokens=getattr(usage, "prompt_tokens", 0) if usage else 0,
            completion_tokens=getattr(usage, "completion_tokens", 0) if usage else 0,
            total_tokens=getattr(usage, "total_tokens", 0) if usage else 0,
        )

    def _call_with_retries(
        self,
        model: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None,
        temperature: float,
        max_tokens: int,
        trace_id: str,
        max_attempts: int,
    ) -> LLMCall:
        """Call *model* with Tenacity exponential backoff (rate limits/timeouts)."""
        retryer = Retrying(
            stop=stop_after_attempt(max_attempts),
            wait=wait_exponential(multiplier=1, min=1, max=15),
            retry=retry_if_exception(_retryable),
        )
        for attempt in retryer:
            with attempt:
                return self._single_call(
                    model,
                    messages,
                    tools,
                    temperature,
                    max_tokens,
                    trace_id,
                )

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def chat(
        self,
        trace_id: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int = 1000,
    ) -> LLMCall:
        """Complete a chat with retry, fallback, budget and fault injection.

        Tries the primary model first (with retries). On total failure it
        switches to the fallback model (with retries). If that also fails it
        raises :class:`LLMEscalation`. Tokens are accumulated per
        ``trace_id`` and the budget is enforced.

        Global rate limiting is applied per call.
        """
        model = model or self.model_for("primary")
        fallback = self.model_for("fallback")

        self._check_budget(trace_id)

        last_error: Exception | None = None
        try:
            result = self._call_with_retries(
                model=model,
                messages=messages,
                tools=tools,
                temperature=temperature,
                max_tokens=max_tokens,
                trace_id=trace_id,
                max_attempts=MAX_PRIMARY_ATTEMPTS,
            )
        except TokenBudgetExceeded:
            raise  # budget exhaustion is terminal: no retry, no fallback
        except RateLimitExceeded:
            raise  # rate limit is terminal
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            if fallback and fallback != model:
                try:
                    result = self._call_with_retries(
                        model=fallback,
                        messages=messages,
                        tools=tools,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        trace_id=trace_id,
                        max_attempts=MAX_FALLBACK_ATTEMPTS,
                    )
                except Exception as exc2:  # noqa: BLE001
                    raise LLMEscalation(
                        f"primary model {model!r} and fallback {fallback!r} both "
                        f"failed; last error: {exc2}"
                    ) from exc2
            else:
                raise LLMEscalation(
                    f"primary model {model!r} failed and no fallback configured: {last_error}"
                ) from last_error

        self._add_tokens(trace_id, result)
        return result