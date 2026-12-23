"""Tool registry for OnCall Copilot.

Each tool is registered with the single agent allowed to call it. Calling a
tool from any other agent raises ``PermissionError`` and writes an audit
record. ``execute_action`` is registered with no agent, so it cannot be
called through this registry by anyone -- only the Approval Gate calls it
directly.

Every allowed call is logged to the append-only JSONL audit log with
``trace_id``, agent, tool, inputs, outputs and latency, after redaction.
Also logs to Langfuse if configured.

Tool results are processed by the Input Guard before being returned to the
calling agent: secrets are redacted, injection patterns are replaced with
a marker + hash.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from .audit import AuditLogger
from ..guard import process_tool_result, redact_value
from ..tracing import get_tracer


@dataclass
class ToolEntry:
    """A registered tool and its permissions."""

    name: str
    func: Callable[..., Any]
    agent: str | None  # None => no agent may call it through the registry
    access: str  # "read" or "write"


class ToolRegistry:
    """Registry mapping tool names to their permitted agent and callable."""

    def __init__(
        self,
        audit_logger: AuditLogger,
        tracer: Optional[Any] = None,
    ) -> None:
        self._entries: dict[str, ToolEntry] = {}
        self._audit = audit_logger
        self._tracer = tracer or get_tracer()

    # ------------------------------------------------------------------ #
    # Registration
    # ------------------------------------------------------------------ #

    def register(
        self,
        name: str,
        func: Callable[..., Any],
        agent: str | None = None,
        access: str = "read",
    ) -> None:
        """Register *func* as tool *name*.

        *agent* is the single agent allowed to call it. Pass ``agent=None``
        for ``execute_action`` so that no agent can call it through the
        registry.
        """
        self._entries[name] = ToolEntry(name=name, func=func, agent=agent, access=access)

    def tool_names(self) -> list[str]:
        return sorted(self._entries)

    def entry(self, name: str) -> ToolEntry | None:
        return self._entries.get(name)

    # ------------------------------------------------------------------ #
    # Calling
    # ------------------------------------------------------------------ #

    def call(
        self,
        trace_id: str,
        agent: str,
        name: str,
        **inputs: Any,
    ) -> Any:
        """Call tool *name* as *agent*, enforcing the allowlist.

        Raises ``KeyError`` if the tool is unknown and ``PermissionError`` if
        *agent* is not the registered agent (or the tool has no registered
        agent, as with ``execute_action``).

        *trace_id* is the audit trace id. Tool functions whose own input is
        also named ``trace_id`` (e.g. ``get_trace``) are invoked by the agent
        without passing ``trace_id`` as a tool input; the agent filters the
        returned records itself to avoid a keyword collision with this
        parameter.

        The tool output is processed by the Input Guard before being returned
        to the agent: secrets are redacted, injection patterns are replaced
        with a marker + hash. The original output is never seen by the model.
        """
        entry = self._entries.get(name)
        if entry is None:
            raise KeyError(f"Unknown tool: {name}")

        # Strip the HTTP client (infrastructure, not a tool input) before
        # redacting/auditing, but keep it for the actual function call.
        http_client = inputs.pop("client", None)

        # Keep original inputs for denied call audit (better debugging)
        original_inputs = dict(inputs)

        # Redact inputs for allowed calls and audit logging.
        redacted_inputs = redact_value(inputs)

        # Permission check.
        if entry.agent is None or entry.agent != agent:
            self._audit.log(
                trace_id=trace_id,
                agent=agent,
                tool=name,
                inputs=redact_value(original_inputs),  # redacted for audit
                outputs=None,
                latency_ms=0.0,
                denied=True,
                error=False,
            )
            # Also log denied call to Langfuse
            if self._tracer:
                self._tracer.log_tool_call(
                    trace_id=trace_id,
                    agent=agent,
                    tool=name,
                    inputs=redact_value(original_inputs),
                    outputs=None,
                    latency_ms=0.0,
                    denied=True,
                    error=False,
                )
            raise PermissionError(
                f"Agent '{agent}' is not permitted to call '{name}' "
                f"(registered agent: {entry.agent!r})"
            )

        # Execute and audit.
        start = time.perf_counter()
        try:
            raw_outputs = entry.func(**{**inputs, "client": http_client} if http_client is not None else inputs)
            latency_ms = (time.perf_counter() - start) * 1000.0

            # Process outputs through the Input Guard before returning to agent
            processed_outputs, flags = process_tool_result(raw_outputs)
            redacted_outputs = redact_value(raw_outputs)

            # Log the original (redacted) output for audit, but include flags
            self._audit.log(
                trace_id=trace_id,
                agent=agent,
                tool=name,
                inputs=redacted_inputs,
                outputs=redacted_outputs,
                latency_ms=latency_ms,
                denied=False,
                error=False,
                guard_flags=flags,
            )
            # Also log to Langfuse
            if self._tracer:
                self._tracer.log_tool_call(
                    trace_id=trace_id,
                    agent=agent,
                    tool=name,
                    inputs=redacted_inputs,
                    outputs=redacted_outputs,
                    latency_ms=latency_ms,
                    denied=False,
                    error=False,
                    guard_flags=flags,
                )
            return processed_outputs
        except Exception as exc:  # noqa: BLE001
            latency_ms = (time.perf_counter() - start) * 1000.0
            self._audit.log(
                trace_id=trace_id,
                agent=agent,
                tool=name,
                inputs=redacted_inputs,
                outputs=str(exc),
                latency_ms=latency_ms,
                denied=False,
                error=True,
            )
            # Also log error to Langfuse
            if self._tracer:
                self._tracer.log_tool_call(
                    trace_id=trace_id,
                    agent=agent,
                    tool=name,
                    inputs=redacted_inputs,
                    outputs=str(exc),
                    latency_ms=latency_ms,
                    denied=False,
                    error=True,
                )
            raise
