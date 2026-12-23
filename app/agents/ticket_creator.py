"""Ticket Creator agent.

Rule-based ticket creation:
- assigns from the on-call roster by skill and availability,
- falls back to the default on-call lead when nobody is available,
- pages the on-call lead for Critical tickets and escalations,
- uses the small model only for the ticket summary.
"""

from __future__ import annotations

import json
import re
from typing import Any

from ..llm import LLMClient
from ..schemas import Diagnosis, Severity, Ticket, TicketStatus
from ..tools import DIAGNOSIS_AGENT, TICKET_CREATOR, build_default_registry
from ..tools.audit import AuditLogger


def _extract_skill(runbook_content: str) -> str | None:
    """Extract the on-call skill from a runbook's 'Escalate to:' line.

    Example: "Escalate to: Database on-call engineer; ..." -> "database".
    """
    match = re.search(r"escalate to:\s*([^;.\n]+?)\s+on-call", runbook_content, re.I)
    if match:
        return match.group(1).strip().lower()
    return None


class TicketCreatorAgent:
    """Creates and assigns a ticket from a diagnosis."""

    name = "Ticket Creator"

    def __init__(
        self,
        llm: LLMClient,
        registry=None,
        default_lead: str | None = None,
    ) -> None:
        self.llm = llm
        self.registry = registry or build_default_registry(AuditLogger("audit.jsonl"))
        self.default_lead = default_lead

    # ------------------------------------------------------------------ #
    # Roster assignment
    # ------------------------------------------------------------------ #

    def _select_assignee(
        self,
        trace_id: str,
        scenario_id: str | None,
        required_skill: str | None,
        roster: dict[str, Any],
    ) -> str:
        """Return an assignee: skilled + available member, else default lead."""
        members = roster.get("members", [])
        # Preferred: available members with the required skill.
        if required_skill:
            for m in members:
                skills = [s.lower() for s in m.get("skills", [])]
                if m.get("available") and required_skill in skills:
                    return m["name"]
        # Fallback: any available member.
        for m in members:
            if m.get("available"):
                return m["name"]
        # Last resort: default on-call lead.
        lead = self.default_lead or roster.get("default_on_call_lead")
        return lead or "on-call lead"

    def _required_skill(self, trace_id: str, runbook_id: str, alert: dict[str, Any]) -> str | None:
        """Best-effort skill from the runbook's escalation target."""
        if not runbook_id:
            return None
        try:
            results = self.registry.call(
                trace_id,
                DIAGNOSIS_AGENT,
                "search_runbooks",
                query=runbook_id,
            )
            for r in results:
                if r.get("runbook_id") == runbook_id:
                    return _extract_skill(r.get("content", ""))
        except Exception:
            pass
        return None

    # ------------------------------------------------------------------ #
    # Summary (small model only) - FORCED TOOL CALL
    # ------------------------------------------------------------------ #

    def _generate_summary(
        self, trace_id: str, diagnosis: Diagnosis, severity: str
    ) -> str:
        messages = [
            {
                "role": "system",
                "content": (
                    "You are the Ticket Creator. Write a one-line ticket summary "
                    "(max 200 chars) for this incident. You MUST call the "
                    "submit_ticket_summary tool with the summary."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Severity: {severity}\n"
                    f"Root cause: {diagnosis.root_cause_category}\n"
                    f"Diagnosis: {diagnosis.summary}\n"
                    "Submit the summary via the submit_ticket_summary tool."
                ),
            },
        ]
        self.llm.set_agent_context(self.name)
        try:
            call = self.llm.submit_ticket_summary(trace_id=trace_id, messages=messages)
            if not call.tool_calls:
                raise ValueError("Model did not call submit_ticket_summary tool")
            tc = call.tool_calls[0]
            args = json.loads(tc.get("arguments", "{}"))
            summary = (args.get("summary", "") or "").strip().strip('"')
            if summary and summary != "{}":
                return summary[:200]
        except Exception:
            pass
        finally:
            self.llm.clear_agent_context()
        # Deterministic fallback - never "{}"
        # severity can be a Severity enum or string; use .value if enum
        severity_str = severity.value if hasattr(severity, "value") else str(severity)
        return f"{severity_str}: {diagnosis.root_cause_category}"[:200]

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def run(
        self,
        trace_id: str,
        alert: dict[str, Any],
        classification: Any,
        diagnosis: Diagnosis,
        scenario_id: str | None = None,
        escalated: bool = False,
    ) -> Ticket:
        roster = self.registry.call(
            trace_id, TICKET_CREATOR, "get_oncall_roster", scenario_id=scenario_id
        )

        runbook_id = getattr(diagnosis, "runbook_id", "") or ""
        required_skill = self._required_skill(trace_id, runbook_id, alert)
        assignee = self._select_assignee(
            trace_id, scenario_id, required_skill, roster
        )

        severity = classification.severity
        status = TicketStatus.ESCALATED if escalated else TicketStatus.OPEN

        # Critical or escalated: page the on-call lead.
        lead = self.default_lead or roster.get("default_on_call_lead")
        paged = False
        if severity == Severity.CRITICAL or escalated:
            if lead:
                try:
                    self.registry.call(
                        trace_id,
                        TICKET_CREATOR,
                        "page_oncall",
                        target=lead,
                        reason=f"{severity} incident: {diagnosis.root_cause_category}",
                        ticket_id="",
                    )
                    paged = True
                except Exception:
                    paged = False

        title = self._generate_summary(trace_id, diagnosis, str(severity))

        # Label AI-generated content in the ticket.
        ai_note = "\n[AI-generated by OnCall Copilot Diagnosis Agent]"
        diagnosis_payload = diagnosis.model_dump(mode="json")

        ticket = self.registry.call(
            trace_id,
            TICKET_CREATOR,
            "create_ticket",
            ticket_data={
                "title": title,
                "severity": severity,
                "assignee": assignee,
                "diagnosis": diagnosis_payload,
                "trace_id": trace_id,
                "status": status,
            },
        )

        return Ticket.model_validate(ticket)
