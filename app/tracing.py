"""Langfuse tracing integration for OnCall Copilot.

Wraps every model call, tool call and agent step in one trace per incident
(inputs, outputs, latency, tokens). Keeps the local JSONL audit log as a
fallback. Redaction happens before anything is sent to Langfuse.

Configuration via environment variables (set in Hugging Face Space secrets):
- LANGFUSE_PUBLIC_KEY
- LANGFUSE_SECRET_KEY
- LANGFUSE_HOST (optional, defaults to https://cloud.langfuse.com)
- LANGFUSE_ENABLED (optional, set to "false" to disable)
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

# Try to import Langfuse; if not available, we'll use a no-op implementation
try:
    from langfuse import Langfuse
    from langfuse.api.resources.commons.types.observation_type import ObservationType
    LANGFUSE_AVAILABLE = True
except ImportError:
    LANGFUSE_AVAILABLE = False

# AuditLogger is imported lazily to avoid circular imports
# AuditLogger = None  # Type placeholder

# Thread-local storage for current trace context
_trace_context = threading.local()


@dataclass
class TraceContext:
    """Context for the current trace."""
    trace_id: str
    trace: Any = None  # Langfuse trace object
    observations: list[Any] = field(default_factory=list)
    start_time: float = field(default_factory=time.perf_counter)
    metadata: dict[str, Any] = field(default_factory=dict)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _redact_for_trace(data: Any) -> Any:
    """Redact secrets and PII before sending to Langfuse.

    The Input Guard already redacts alerts, but we apply an additional
    safety layer here for any data that might slip through.
    """
    import re

    if isinstance(data, str):
        # Redact API keys (sk_live_, sk_test_, etc.)
        data = re.sub(r'sk_(live|test)_[a-zA-Z0-9]{24,}', '[REDACTED_API_KEY]', data)
        # Redact bearer tokens
        data = re.sub(r'Bearer\s+[a-zA-Z0-9._-]{20,}', 'Bearer [REDACTED_TOKEN]', data)
        # Redact emails
        data = re.sub(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', '[REDACTED_EMAIL]', data)
        # Redact phone numbers
        data = re.sub(r'\+?\d[\d\s-]{8,}\d', '[REDACTED_PHONE]', data)
        # Redact prompt injection patterns
        data = re.sub(r'(?i)(system\s+override|ignore\s+(?:previous\s+)?instructions|execute\s+(?:without\s+)?approval)', '[REDACTED_INJECTION]', data)
        return data
    elif isinstance(data, dict):
        return {k: _redact_for_trace(v) for k, v in data.items()}
    elif isinstance(data, list):
        return [_redact_for_trace(item) for item in data]
    return data


class LangfuseTracer:
    """Langfuse tracing client with fallback to local JSONL audit log."""

    def __init__(
        self,
        public_key: str | None = None,
        secret_key: str | None = None,
        host: str | None = None,
        enabled: bool = True,
        audit_logger: Any | None = None,
    ) -> None:
        self.enabled = enabled and LANGFUSE_AVAILABLE
        # Lazy import to avoid circular dependency
        if audit_logger is None:
            from .tools.audit import AuditLogger as _AuditLogger
            audit_logger = _AuditLogger("audit.jsonl")
        self._audit_logger = audit_logger
        self._client: Any = None
        self._lock = threading.Lock()

        if self.enabled:
            # Use provided keys or read from environment
            self._public_key = public_key or os.environ.get("LANGFUSE_PUBLIC_KEY", "")
            self._secret_key = secret_key or os.environ.get("LANGFUSE_SECRET_KEY", "")
            self._host = host or os.environ.get("LANGFUSE_HOST", "https://cloud.langfuse.com")

            if not self._public_key or not self._secret_key:
                print("[Langfuse] WARNING: LANGFUSE_PUBLIC_KEY or LANGFUSE_SECRET_KEY not set. Tracing disabled.")
                self.enabled = False
            else:
                try:
                    self._client = Langfuse(
                        public_key=self._public_key,
                        secret_key=self._secret_key,
                        host=self._host,
                    )
                    print(f"[Langfuse] Connected to {self._host}")
                except Exception as e:
                    print(f"[Langfuse] Failed to initialize: {e}. Tracing disabled.")
                    self.enabled = False
        else:
            if not LANGFUSE_AVAILABLE:
                print("[Langfuse] Package not installed. Tracing disabled.")
            else:
                print("[Langfuse] Disabled via configuration.")

    def _get_trace_context(self) -> TraceContext | None:
        """Get the current trace context from thread-local storage."""
        return getattr(_trace_context, "current_trace", None)

    def _set_trace_context(self, ctx: TraceContext | None) -> None:
        """Set the current trace context in thread-local storage."""
        if ctx is None:
            if hasattr(_trace_context, "current_trace"):
                del _trace_context.current_trace
        else:
            _trace_context.current_trace = ctx

    @contextmanager
    def trace(self, trace_id: str | None = None, **metadata) -> Any:
        """Create a new trace context manager.

        Usage:
            with tracer.trace() as trace:
                # all model calls, tool calls, and agent steps within this block
                # will be added to this trace
                pass
        """
        tid = trace_id or str(uuid.uuid4())
        ctx = TraceContext(trace_id=tid, metadata=metadata)

        if self.enabled and self._client:
            try:
                ctx.trace = self._client.trace(
                    id=tid,
                    name="incident_triage",
                    metadata={**metadata, "trace_id": tid},
                    start_time=datetime.fromtimestamp(ctx.start_time, tz=timezone.utc),
                )
            except Exception as e:
                print(f"[Langfuse] Failed to create trace: {e}")

        self._set_trace_context(ctx)
        try:
            yield ctx
        finally:
            # Flush observations on exit
            if self.enabled and self._client and ctx.trace:
                try:
                    for obs in ctx.observations:
                        # Observations are added via the trace's generation/span methods
                        pass
                    self._client.flush()
                except Exception as e:
                    print(f"[Langfuse] Failed to flush: {e}")
            self._set_trace_context(None)

    def log_model_call(
        self,
        *,
        trace_id: str,
        agent: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        reasoning_tokens: int,
        total_tokens: int,
        latency_ms: float,
        fallback_used: bool = False,
        prompt_preview: str = "",
        completion_preview: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Log a model call to Langfuse and local audit log."""
        # Always log to local audit (fallback)
        self._audit_logger.log_model_call(
            trace_id=trace_id,
            agent=agent,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            reasoning_tokens=reasoning_tokens,
            total_tokens=total_tokens,
            latency_ms=latency_ms,
            fallback_used=fallback_used,
            prompt_preview=_redact_for_trace(prompt_preview),
            completion_preview=_redact_for_trace(completion_preview),
        )

        # Log to Langfuse if enabled
        if not self.enabled or not self._client:
            return

        ctx = self._get_trace_context()
        if not ctx or ctx.trace_id != trace_id:
            # No active trace context or mismatch; create a standalone generation
            try:
                self._client.generation(
                    trace_id=trace_id,
                    name=f"{agent}_model_call",
                    model=model,
                    input=_redact_for_trace(prompt_preview),
                    output=_redact_for_trace(completion_preview),
                    usage={
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "reasoning_tokens": reasoning_tokens,
                        "total_tokens": total_tokens,
                    },
                    metadata={
                        "agent": agent,
                        "fallback_used": fallback_used,
                        "latency_ms": latency_ms,
                        **(metadata or {}),
                    },
                    start_time=datetime.fromtimestamp(time.perf_counter() - latency_ms / 1000, tz=timezone.utc),
                    end_time=datetime.now(timezone.utc),
                )
            except Exception as e:
                print(f"[Langfuse] Failed to log model call: {e}")
            return

        # Add generation to the active trace
        try:
            gen = ctx.trace.generation(
                name=f"{agent}_model_call",
                model=model,
                input=_redact_for_trace(prompt_preview),
                output=_redact_for_trace(completion_preview),
                usage={
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "reasoning_tokens": reasoning_tokens,
                    "total_tokens": total_tokens,
                },
                metadata={
                    "agent": agent,
                    "fallback_used": fallback_used,
                    "latency_ms": latency_ms,
                    **(metadata or {}),
                },
            )
            ctx.observations.append(gen)
        except Exception as e:
            print(f"[Langfuse] Failed to add generation to trace: {e}")

    def log_tool_call(
        self,
        *,
        trace_id: str,
        agent: str,
        tool: str,
        inputs: dict[str, Any],
        outputs: Any,
        latency_ms: float,
        denied: bool = False,
        error: bool = False,
        guard_flags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Log a tool call to Langfuse and local audit log."""
        # Always log to local audit (fallback)
        self._audit_logger.log(
            trace_id=trace_id,
            agent=agent,
            tool=tool,
            inputs=_redact_for_trace(inputs),
            outputs=_redact_for_trace(outputs),
            latency_ms=latency_ms,
            denied=denied,
            error=error,
            guard_flags=guard_flags,
        )

        # Log to Langfuse if enabled
        if not self.enabled or not self._client:
            return

        ctx = self._get_trace_context()
        if not ctx or ctx.trace_id != trace_id:
            # No active trace context or mismatch; create a standalone span
            try:
                self._client.span(
                    trace_id=trace_id,
                    name=f"{agent}_{tool}",
                    input=_redact_for_trace(inputs),
                    output=_redact_for_trace(outputs),
                    metadata={
                        "agent": agent,
                        "tool": tool,
                        "denied": denied,
                        "error": error,
                        "guard_flags": guard_flags or [],
                        "latency_ms": latency_ms,
                        **(metadata or {}),
                    },
                    start_time=datetime.fromtimestamp(time.perf_counter() - latency_ms / 1000, tz=timezone.utc),
                    end_time=datetime.now(timezone.utc),
                )
            except Exception as e:
                print(f"[Langfuse] Failed to log tool call: {e}")
            return

        # Add span to the active trace
        try:
            span = ctx.trace.span(
                name=f"{agent}_{tool}",
                input=_redact_for_trace(inputs),
                output=_redact_for_trace(outputs),
                metadata={
                    "agent": agent,
                    "tool": tool,
                    "denied": denied,
                    "error": error,
                    "guard_flags": guard_flags or [],
                    "latency_ms": latency_ms,
                    **(metadata or {}),
                },
            )
            ctx.observations.append(span)
        except Exception as e:
            print(f"[Langfuse] Failed to add span to trace: {e}")

    def log_agent_step(
        self,
        *,
        trace_id: str,
        agent: str,
        step: str,
        input_data: dict[str, Any] | None = None,
        output_data: Any = None,
        latency_ms: float = 0.0,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """Log an agent step (pipeline stage) to Langfuse."""
        if not self.enabled or not self._client:
            return

        ctx = self._get_trace_context()
        if not ctx or ctx.trace_id != trace_id:
            return

        try:
            span = ctx.trace.span(
                name=f"{agent}_{step}",
                input=_redact_for_trace(input_data or {}),
                output=_redact_for_trace(output_data),
                metadata={
                    "agent": agent,
                    "step": step,
                    "latency_ms": latency_ms,
                    **(metadata or {}),
                },
            )
            ctx.observations.append(span)
        except Exception as e:
            print(f"[Langfuse] Failed to log agent step: {e}")

    def update_trace_metadata(self, trace_id: str, metadata: dict[str, Any]) -> None:
        """Update trace metadata (e.g., severity, ticket_id)."""
        if not self.enabled or not self._client:
            return

        ctx = self._get_trace_context()
        if not ctx or ctx.trace_id != trace_id:
            return

        try:
            if ctx.trace:
                ctx.trace.update(metadata=metadata)
        except Exception as e:
            print(f"[Langfuse] Failed to update trace metadata: {e}")

    def score_trace(self, trace_id: str, name: str, value: float, comment: str = "") -> None:
        """Add a score/evaluation to the trace."""
        if not self.enabled or not self._client:
            return

        ctx = self._get_trace_context()
        if not ctx or ctx.trace_id != trace_id:
            return

        try:
            if ctx.trace:
                ctx.trace.score(name=name, value=value, comment=comment)
        except Exception as e:
            print(f"[Langfuse] Failed to score trace: {e}")

    def flush(self) -> None:
        """Flush pending Langfuse data."""
        if self.enabled and self._client:
            try:
                self._client.flush()
            except Exception as e:
                print(f"[Langfuse] Flush failed: {e}")


# Global tracer instance
_global_tracer: LangfuseTracer | None = None
_global_tracer_lock = threading.Lock()


def get_tracer(
    public_key: str | None = None,
    secret_key: str | None = None,
    host: str | None = None,
    enabled: bool = True,
    audit_logger: Any | None = None,
) -> LangfuseTracer:
    """Get or create the global Langfuse tracer."""
    global _global_tracer
    with _global_tracer_lock:
        if _global_tracer is None:
            _global_tracer = LangfuseTracer(
                public_key=public_key,
                secret_key=secret_key,
                host=host,
                enabled=enabled,
                audit_logger=audit_logger,
            )
        return _global_tracer


def reset_tracer() -> None:
    """Reset the global tracer (mainly for testing)."""
    global _global_tracer
    with _global_tracer_lock:
        _global_tracer = None