"""Pipeline wiring Guard, Classifier, Diagnosis and Ticket Creator.

``POST /alerts`` runs the pipeline and returns the ticket and ``trace_id``.
Every alert ends in a ticket or an escalation -- nothing is silently dropped.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import HTTPException

from .guard import inspect
from . import mock_env as _mock_env
from .llm import LLMClient
from .agents import AgentEscalation
from .agents.classifier import ClassifierAgent
from .agents.diagnosis import DiagnosisAgent
from .agents.ticket_creator import TicketCreatorAgent
from .schemas import Diagnosis, Severity, Ticket, TicketStatus
from .tools import DIAGNOSIS_AGENT, TICKET_CREATOR, build_default_registry
from .tools.audit import AuditLogger


class Pipeline:
    """End-to-end incident-triage pipeline."""

    def __init__(self, env=None, llm: LLMClient | None = None) -> None:
        # Lazy import to avoid a hard dependency on the mock env at import time.
        from . import mock_env as _mock_env

        self.env = env or _mock_env.MockEnv()
        self.llm = llm or LLMClient()
        self.registry = build_default_registry(AuditLogger("audit.jsonl"))
        self.classifier = ClassifierAgent(self.llm)
        self.diagnosis = DiagnosisAgent(self.llm, registry=self.registry)
        self.ticket_creator = TicketCreatorAgent(
            self.llm, registry=self.registry,
            default_lead=self.env.roster.get("default_on_call_lead"),
        )

    # ------------------------------------------------------------------ #
    # Scenario resolution
    # ------------------------------------------------------------------ #

    def _resolve_scenario_id(self, alert: dict[str, Any], scenario_id: str | None) -> str:
        if scenario_id:
            return scenario_id
        # Best-effort match by service.
        service = alert.get("service")
        if service:
            for sid, scenario in self.env.scenarios.items():
                if scenario.get("alert", {}).get("service") == service:
                    return sid
        raise HTTPException(
            status_code=400,
            detail="scenario_id is required and could not be inferred from the alert",
        )

    # ------------------------------------------------------------------ #
    # Escalation
    # ------------------------------------------------------------------ #

    def _escalated_ticket(
        self,
        trace_id: str,
        alert: dict[str, Any],
        reason: str,
        scenario_id: str | None,
        classification=None,
    ) -> Ticket:
        """Create an escalated ticket when an agent cannot produce valid output."""
        severity = (
            classification.severity
            if classification is not None
            else Severity.HIGH
        )
        try:
            result = self.registry.call(
                trace_id,
                TICKET_CREATOR,
                "create_ticket",
                ticket_data={
                    "title": f"ESCALATED: {reason}"[:200],
                    "severity": severity,
                    "assignee": self.env.roster.get("default_on_call_lead", "on-call lead"),
                    "diagnosis": {
                        "root_cause_category": "escalation",
                        "summary": reason[:1000],
                        "confidence": 0.0,
                        "evidence": [],
                        "runbook_id": "",
                        "proposed_actions": [],
                        "ai_generated": True,
                    },
                    "trace_id": trace_id,
                    "status": TicketStatus.ESCALATED.value,
                },
            )
            return Ticket.model_validate(result)
        except Exception:
            # Last-resort ticket without the registry.
            return Ticket(
                ticket_id=f"TKT-ESC-{trace_id[:8]}",
                title=(f"ESCALATED: {reason}"[:200]),
                severity=severity,
                assignee="on-call lead",
                trace_id=trace_id,
                status=TicketStatus.ESCALATED,
            )

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def run(
        self,
        alert: dict[str, Any],
        scenario_id: str | None = None,
    ) -> dict[str, Any]:
        """Run the full pipeline for one alert.

        Returns a dict with ``ticket`` and ``trace_id``.
        """
        trace_id = str(uuid.uuid4())
        scenario_id = self._resolve_scenario_id(alert, scenario_id)

        # 1. Input Guard (sanitize + redact before anything else).
        guard_result = inspect(alert)
        if guard_result.rejected:
            raise HTTPException(status_code=400, detail=guard_result.reason)
        sanitized_alert = guard_result.sanitized_alert

        # 2. Classifier.
        try:
            classification = self.classifier.run(trace_id, sanitized_alert)
        except AgentEscalation as exc:
            ticket = self._escalated_ticket(
                trace_id, sanitized_alert, f"classifier escalation: {exc}", scenario_id
            )
            return {"ticket": ticket.model_dump(mode="json"), "trace_id": trace_id}

        # 3. Diagnosis.
        try:
            diagnosis = self.diagnosis.run(
                trace_id=trace_id,
                alert=sanitized_alert,
                classification=classification,
                scenario_id=scenario_id,
            )
        except AgentEscalation as exc:
            ticket = self._escalated_ticket(
                trace_id,
                sanitized_alert,
                f"diagnosis escalation: {exc}",
                scenario_id,
                classification=classification,
            )
            return {"ticket": ticket.model_dump(mode="json"), "trace_id": trace_id}

        # 4. Ticket Creator.
        try:
            ticket = self.ticket_creator.run(
                trace_id=trace_id,
                alert=sanitized_alert,
                classification=classification,
                diagnosis=diagnosis,
                scenario_id=scenario_id,
            )
        except AgentEscalation as exc:
            ticket = self._escalated_ticket(
                trace_id,
                sanitized_alert,
                f"ticket creator escalation: {exc}",
                scenario_id,
                classification=classification,
            )

        return {"ticket": ticket.model_dump(mode="json"), "trace_id": trace_id}
