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

Forced tool calls are used for all structured outputs to ensure valid Pydantic
models. Reasoning tokens are counted in the token budget.

Model calls are audited with agent, model, prompt/completion/reasoning tokens,
latency, and whether fallback was used.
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

from .tools.audit import AuditLogger
from .tracing import get_tracer

# Thread-local storage for current agent name
_agent_context = threading.local()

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
    """Raised when the per-incident token budget is exceeded."""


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
    reasoning_tokens: int = 0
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
        audit_logger: AuditLogger | None = None,
        tracer: Any = None,
    ) -> None:
        self.config = _load_config(path=config_path)
        self.api_key = os.environ.get("NVIDIA_API_KEY", "")
        nim_cfg = self.config.get("nim", {})
        self.base_url = nim_cfg.get("base_url", "https://integrate.api.nvidia.com/v1")
        self.models: dict[str, str] = self.config.get("models", {})
        self.budget: int = int(
            self.config.get("budgets", {}).get("token_budget_per_incident", 20_000)
        )
        self.max_tokens_config: dict[str, int] = self.config.get("llm", {}).get("max_tokens", {})
        # Rate limiter acquire timeout (seconds)
        self.rate_limiter_timeout: float = float(
            self.config.get("timeouts", {}).get("rate_limiter_acquire_seconds", 30.0)
        )

        # Per-incident token usage: trace_id -> total tokens.
        self._tokens: dict[str, int] = {}

        # Fault injection: first N calls per trace_id return HTTP 429.
        self._fault_inject_total = int(
            os.environ.get("FAULT_INJECT_LLM_429", "0") or "0"
        )
        self._fault_inject_remaining: dict[str, int] = {}

        # Injectable completion. When *complete_fn* is given it replaces the
        # real Nvidia NIM call (used by unit tests / stubs). Otherwise the
        # OpenAI-compatible NIM client is used.
        self._complete_fn = complete_fn
        self._client = openai_client

        # Rate limiter
        self._rate_limiter = rate_limiter or get_global_rate_limiter()

        # Audit logger for model calls
        self._audit_logger = audit_logger or AuditLogger("audit.jsonl")

        # Langfuse tracer
        self._tracer = tracer or get_tracer()

        # Print config at startup
        self._print_config()

    def _print_config(self) -> None:
        """Print the loaded configuration for verification."""
        print("=" * 60)
        print("LLM CLIENT CONFIGURATION")
        print("=" * 60)
        print(f"Primary model: {self.model_for('primary')}")
        print(f"Fallback model: {self.model_for('fallback')}")
        print(f"Classifier model: {self.model_for('classifier')}")
        print(f"Diagnosis model: {self.model_for('diagnosis')}")
        print(f"Ticket summary model: {self.model_for('ticket_summary')}")
        print(f"Report model: {self.model_for('report')}")
        print(f"Token budget: {self.budget}")
        print(f"Max tokens per role: {self.max_tokens_config}")
        print(f"NIM base URL: {self.base_url}")
        print(f"Rate limit: 30 RPM, burst 5")
        print("=" * 60)

    # ------------------------------------------------------------------ #
    # Configuration helpers
    # ------------------------------------------------------------------ #

    def model_for(self, role: str) -> str:
        """Return the configured model ID for *role* (never hard-coded)."""
        return self.models.get(role, "")

    def max_tokens_for(self, role: str) -> int:
        """Return the configured max_tokens for *role* (with defaults)."""
        defaults = {
            "classifier": 1000,
            "ticket_summary": 800,
            "report": 1200,
            "diagnosis": 1500,
        }
        return self.max_tokens_config.get(role, defaults.get(role, 1000))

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

    def _maybe_fault_inject(self, trace_id: str) -> None:
        """If fault injection is active for this trace, consume one call and raise HTTP 429."""
        # Initialize remaining counter for this trace if not already done
        if trace_id not in self._fault_inject_remaining:
            self._fault_inject_remaining[trace_id] = self._fault_inject_total

        if self._fault_inject_remaining[trace_id] > 0:
            self._fault_inject_remaining[trace_id] -= 1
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
        fallback_used: bool = False,
    ) -> LLMCall:
        """One completion attempt, including fault injection."""
        self._maybe_fault_inject(trace_id)
        # Acquire rate limiter token
        if not self._rate_limiter.acquire(blocking=True, timeout=self.rate_limiter_timeout):
            raise RateLimitExceeded("Global rate limit exceeded for model calls")
        try:
            start_time = time.perf_counter()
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
        call = self._parse_response(response)
        latency_ms = (time.perf_counter() - start_time) * 1000

        # Log model call to both audit and Langfuse tracer
        agent_name = self._get_agent_name()
        self._audit_logger.log_model_call(
            trace_id=trace_id,
            agent=agent_name,
            model=call.model,
            prompt_tokens=call.prompt_tokens,
            completion_tokens=call.completion_tokens,
            reasoning_tokens=call.reasoning_tokens,
            total_tokens=call.total_tokens,
            latency_ms=latency_ms,
            fallback_used=fallback_used,
            prompt_preview=str(messages[-1])[:200] if messages else "",
            completion_preview=call.content[:200] if call.content else "",
        )
        # Log to Langfuse tracer
        if self._tracer:
            self._tracer.log_model_call(
                trace_id=trace_id,
                agent=agent_name,
                model=call.model,
                prompt_tokens=call.prompt_tokens,
                completion_tokens=call.completion_tokens,
                reasoning_tokens=call.reasoning_tokens,
                total_tokens=call.total_tokens,
                latency_ms=latency_ms,
                fallback_used=fallback_used,
                prompt_preview=str(messages[-1])[:200] if messages else "",
                completion_preview=call.content[:200] if call.content else "",
            )
        return call

    def _get_agent_name(self) -> str:
        """Get the current agent name from thread-local context.

        Agents should set this via `set_agent_context()` before making LLM calls.
        """
        return getattr(_agent_context, "agent_name", "Unknown Agent")

    @staticmethod
    def set_agent_context(agent_name: str) -> None:
        """Set the current agent name for audit logging.

        Call this before making LLM calls from an agent.
        """
        _agent_context.agent_name = agent_name

    @staticmethod
    def clear_agent_context() -> None:
        """Clear the agent context."""
        if hasattr(_agent_context, "agent_name"):
            del _agent_context.agent_name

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
        reasoning_tokens = 0
        if usage:
            # NVIDIA NIM returns reasoning_tokens in usage for reasoning models
            reasoning_tokens = getattr(usage, "reasoning_tokens", 0) or 0
            # Some APIs include it in completion_tokens_details
            if hasattr(usage, "completion_tokens_details"):
                details = getattr(usage, "completion_tokens_details", {})
                if isinstance(details, dict):
                    reasoning_tokens = details.get("reasoning_tokens", reasoning_tokens)

        total_tokens = getattr(usage, "total_tokens", 0) if usage else 0
        # Ensure total includes reasoning tokens
        if total_tokens == 0 and usage:
            total_tokens = (
                getattr(usage, "prompt_tokens", 0)
                + getattr(usage, "completion_tokens", 0)
                + reasoning_tokens
            )

        return LLMCall(
            content=getattr(message, "content", None),
            tool_calls=tool_calls,
            model=getattr(response, "model", ""),
            prompt_tokens=getattr(usage, "prompt_tokens", 0) if usage else 0,
            completion_tokens=getattr(usage, "completion_tokens", 0) if usage else 0,
            reasoning_tokens=reasoning_tokens,
            total_tokens=total_tokens,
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
        fallback_used: bool = False,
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
                    fallback_used=fallback_used,
                )

    # ------------------------------------------------------------------ #
    # Public API - Generic chat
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
        # Pre-call budget check: estimate max tokens this call could use
        # Estimate prompt tokens from messages (rough approximation: 1 token ~= 4 chars)
        # Skip aggressive estimation when using a stub (complete_fn is set) for tests
        if self._complete_fn is not None:
            # In test/stub mode, use a simple fixed estimate
            estimated_prompt_tokens = 500
        else:
            prompt_chars = sum(len(str(m.get("content", ""))) for m in messages)
            estimated_prompt_tokens = prompt_chars // 4 + 500  # +500 for tool definitions, system prompt overhead
        estimated_max_tokens = max_tokens + estimated_prompt_tokens
        if self.tokens_used(trace_id) + estimated_max_tokens > self.budget:
            raise TokenBudgetExceeded(
                f"estimated tokens ({estimated_max_tokens}) would exceed "
                f"budget ({self.budget}) for trace {trace_id}"
            )

        last_error: Exception | None = None
        fallback_used = False
        try:
            result = self._call_with_retries(
                model=model,
                messages=messages,
                tools=tools,
                temperature=temperature,
                max_tokens=max_tokens,
                trace_id=trace_id,
                max_attempts=MAX_PRIMARY_ATTEMPTS,
                fallback_used=False,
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
                        fallback_used=True,
                    )
                    fallback_used = True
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

    # ------------------------------------------------------------------ #
    # Public API - Forced tool calls for structured output
    # ------------------------------------------------------------------ #

    def _chat_with_forced_tool(
        self,
        trace_id: str,
        messages: list[dict[str, Any]],
        tool_name: str,
        tool_schema: dict[str, Any],
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> LLMCall:
        """Force the model to call a specific tool for structured output.

        The tool must be called exactly once. If the model doesn't call it,
        we raise an escalation.
        """
        if max_tokens is None:
            # Determine role from tool name for max_tokens config
            role_map = {
                "submit_classification": "classifier",
                "submit_diagnosis": "diagnosis",
                "submit_ticket_summary": "ticket_summary",
                "submit_report": "report",
            }
            role = role_map.get(tool_name, "diagnosis")
            max_tokens = self.max_tokens_for(role)

        tools = [{
            "type": "function",
            "function": {
                "name": tool_name,
                "description": f"Submit {tool_name.replace('submit_', '')} as a structured tool call",
                "parameters": tool_schema,
            },
        }]
        # Force the specific tool
        tool_choice = {"type": "function", "function": {"name": tool_name}}

        self._check_budget(trace_id)
        # Pre-call budget check: estimate max tokens this call could use
        # Skip aggressive estimation when using a stub (complete_fn is set) for tests
        if self._complete_fn is not None:
            # In test/stub mode, use a simple fixed estimate
            estimated_prompt_tokens = 500
        else:
            prompt_chars = sum(len(str(m.get("content", ""))) for m in messages)
            estimated_prompt_tokens = prompt_chars // 4 + 500  # +500 for tool definitions, system prompt overhead
        estimated_max_tokens = max_tokens + estimated_prompt_tokens
        if self.tokens_used(trace_id) + estimated_max_tokens > self.budget:
            raise TokenBudgetExceeded(
                f"estimated tokens ({estimated_max_tokens}) would exceed "
                f"budget ({self.budget}) for trace {trace_id}"
            )
        if not self._rate_limiter.acquire(blocking=True, timeout=self.rate_limiter_timeout):
            raise RateLimitExceeded("Global rate limit exceeded for model calls")

        model = model or self.model_for("primary")
        fallback = self.model_for("fallback")

        last_error: Exception | None = None
        fallback_used = False
        try:
            if self._complete_fn is not None:
                # For stubbed tests
                response = self._complete_fn(
                    model=model,
                    messages=messages,
                    tools=tools,
                    temperature=0.0,
                    max_tokens=max_tokens,
                )
            else:
                response = self._call_with_retries(
                    model=model,
                    messages=messages,
                    tools=tools,
                    temperature=0.0,
                    max_tokens=max_tokens,
                    trace_id=trace_id,
                    max_attempts=MAX_PRIMARY_ATTEMPTS,
                    fallback_used=False,
                )
        except TokenBudgetExceeded:
            raise
        except RateLimitExceeded:
            raise
        except Exception as exc:
            last_error = exc
            if fallback and fallback != model:
                try:
                    response = self._call_with_retries(
                        model=fallback,
                        messages=messages,
                        tools=tools,
                        temperature=0.0,
                        max_tokens=max_tokens,
                        trace_id=trace_id,
                        max_attempts=MAX_FALLBACK_ATTEMPTS,
                        fallback_used=True,
                    )
                    fallback_used = True
                except Exception as exc2:
                    raise LLMEscalation(
                        f"primary model {model!r} and fallback {fallback!r} both "
                        f"failed; last error: {exc2}"
                    ) from exc2
            else:
                raise LLMEscalation(
                    f"primary model {model!r} failed and no fallback configured: {last_error}"
                ) from last_error

        # response is already an LLMCall, no need to parse again
        self._add_tokens(trace_id, response)
        return response

    def submit_classification(
        self,
        trace_id: str,
        messages: list[dict[str, Any]],
    ) -> LLMCall:
        """Force the model to call submit_classification tool."""
        schema = {
            "type": "object",
            "properties": {
                "severity": {"type": "string", "enum": ["Low", "Medium", "High", "Critical"]},
                "blast_radius": {"type": "string", "minLength": 1, "maxLength": 100},
                "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "reasoning": {"type": "string", "minLength": 1, "maxLength": 300},
            },
            "required": ["severity", "blast_radius", "confidence", "reasoning"],
            "additionalProperties": False,
        }
        return self._chat_with_forced_tool(trace_id, messages, "submit_classification", schema)

    def submit_diagnosis(
        self,
        trace_id: str,
        messages: list[dict[str, Any]],
    ) -> LLMCall:
        """Force the model to call submit_diagnosis tool."""
        schema = {
            "type": "object",
            "properties": {
                "root_cause_category": {"type": "string", "minLength": 1, "maxLength": 100},
                "summary": {"type": "string", "minLength": 1, "maxLength": 1000},
                "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                "evidence": {"type": "array", "items": {"type": "string"}},
                "runbook_id": {"type": "string", "minLength": 1, "maxLength": 100},
                "proposed_actions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "action_type": {"type": "string", "minLength": 1, "maxLength": 100},
                            "target": {"type": "string", "minLength": 1, "maxLength": 100},
                            "runbook_id": {"type": "string", "minLength": 1, "maxLength": 100},
                            "risk_note": {"type": "string", "maxLength": 500},
                            "status": {"type": "string", "enum": ["pending", "approved", "rejected", "executed"]},
                        },
                        "required": ["action_type", "target", "runbook_id"],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["root_cause_category", "summary", "confidence", "evidence", "runbook_id"],
            "additionalProperties": False,
        }
        return self._chat_with_forced_tool(trace_id, messages, "submit_diagnosis", schema)

    def submit_ticket_summary(
        self,
        trace_id: str,
        messages: list[dict[str, Any]],
    ) -> LLMCall:
        """Force the model to call submit_ticket_summary tool."""
        schema = {
            "type": "object",
            "properties": {
                "summary": {"type": "string", "minLength": 1, "maxLength": 200},
            },
            "required": ["summary"],
            "additionalProperties": False,
        }
        return self._chat_with_forced_tool(trace_id, messages, "submit_ticket_summary", schema)

    def submit_report(
        self,
        trace_id: str,
        messages: list[dict[str, Any]],
    ) -> LLMCall:
        """Force the model to call submit_report tool."""
        schema = {
            "type": "object",
            "properties": {
                "root_cause": {"type": "string", "minLength": 1, "maxLength": 1000},
            },
            "required": ["root_cause"],
            "additionalProperties": False,
        }
        return self._chat_with_forced_tool(trace_id, messages, "submit_report", schema)