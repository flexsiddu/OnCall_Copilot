"""Tool package for OnCall Copilot.

Exports the default :class:`ToolRegistry` with every tool from the tools table
registered to its single permitted agent. ``execute_action`` is registered
with no agent so it cannot be called through the registry by anyone.
"""

from __future__ import annotations

from . import (
    actions,
    monitoring,
    paging,
    reports,
    roster,
    runbooks,
    tickets,
)
from .audit import AuditLogger
from .registry import ToolRegistry
from ..tracing import get_tracer

__all__ = [
    "AuditLogger",
    "ToolRegistry",
    "actions",
    "build_default_registry",
    "monitoring",
    "paging",
    "reports",
    "roster",
    "runbooks",
    "tickets",
]


# Agent names matching AGENTS.md.
DIAGNOSIS_AGENT = "Diagnosis Agent"
TICKET_CREATOR = "Ticket Creator"
REPORT_GENERATOR = "Report Generator"
APPROVAL_GATE = "Approval Gate"


def build_default_registry(
    audit_logger: AuditLogger | None = None,
    tracer: Any | None = None,
) -> ToolRegistry:
    """Build the default tool registry with all tools registered.

    Each tool is registered with the single agent allowed to call it
    (per the tools table in AGENTS.md). ``execute_action`` is registered
    with ``agent=None`` so no agent can call it through the registry --
    only the Approval Gate calls it directly.
    """
    if audit_logger is None:
        audit_logger = AuditLogger("audit.jsonl")

    registry = ToolRegistry(audit_logger, tracer=tracer or get_tracer())

    # Diagnosis Agent -- read-only monitoring tools.
    registry.register("get_logs", monitoring.get_logs, agent=DIAGNOSIS_AGENT, access="read")
    registry.register("get_metrics", monitoring.get_metrics, agent=DIAGNOSIS_AGENT, access="read")
    registry.register(
        "get_recent_deploys", monitoring.get_recent_deploys, agent=DIAGNOSIS_AGENT, access="read"
    )
    registry.register("search_runbooks", runbooks.search_runbooks, agent=DIAGNOSIS_AGENT, access="read")

    # Diagnosis Agent -- proposal only (write, held at Approval Gate).
    registry.register("propose_action", actions.propose_action, agent=DIAGNOSIS_AGENT, access="write")

    # Ticket Creator -- read-only roster.
    registry.register("get_oncall_roster", roster.get_oncall_roster, agent=TICKET_CREATOR, access="read")

    # Ticket Creator -- write tools.
    registry.register("create_ticket", tickets.create_ticket, agent=TICKET_CREATOR, access="write")
    registry.register("page_oncall", paging.page_oncall, agent=TICKET_CREATOR, access="write")

    # Report Generator -- read-only tools.
    registry.register("get_ticket", tickets.get_ticket, agent=REPORT_GENERATOR, access="read")
    registry.register("get_trace", reports.get_trace, agent=REPORT_GENERATOR, access="read")

    # Report Generator -- write tool.
    registry.register("send_report", reports.send_report, agent=REPORT_GENERATOR, access="write")

    # execute_action: no agent may call it through the registry. Only the
    # Approval Gate calls actions.execute_action directly.
    registry.register("execute_action", actions.execute_action, agent=None, access="write")

    return registry
