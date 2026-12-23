"""Pipeline wiring Guard, Classifier, Diagnosis and Ticket Creator.

``POST /alerts`` runs the pipeline and returns the ticket and ``trace_id``.
Every alert ends in a ticket or an escalation -- nothing is silently dropped.
"""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from typing import Any

from fastapi import HTTPException

from . import mock_env as _mock_env
from .approval import ApprovalGate, ApprovalStore, SystemClock, ApproverKeyStore
from .guard import inspect
from .llm import LLMClient
from .agents import AgentEscalation
from .agents.classifier import ClassifierAgent
from .agents.diagnosis import DiagnosisAgent
from .agents.ticket_creator import TicketCreatorAgent
from .schemas import (
    ActionType, Diagnosis, Severity, Ticket, TicketStatus, ApproverRole
)
from .tools import DIAGNOSIS_AGENT, TICKET_CREATOR, build_default_registry
from .tools.audit import AuditLogger
from .tools.actions import execute_action
from .tracing import get_tracer, LangfuseTracer


class Pipeline:
    """End-to-end incident-triage pipeline.

    The pipeline hands every proposed action to the Approval Gate, which
    decides whether it runs automatically (severity allows it and the runbook
    lists it as safe) or is held pending for a human.
    """

    def __init__(
        self,
        env=None,
        llm: LLMClient | None = None,
        approver_keys: ApproverKeyStore | None = None,
        tracer: Any | None = None,
    ) -> None:
        # Lazy import to avoid a hard dependency on the mock env at import time.
        from . import mock_env as _mock_env

        self.env = env or _mock_env.MockEnv()
        audit_logger = AuditLogger("audit.jsonl")
        self._tracer = tracer or get_tracer()
        self.llm = llm or LLMClient(audit_logger=audit_logger, tracer=self._tracer)
        self.registry = build_default_registry(audit_logger, tracer=self._tracer)
        self.classifier = ClassifierAgent(self.llm)
        self.diagnosis = DiagnosisAgent(self.llm, registry=self.registry)
        self.ticket_creator = TicketCreatorAgent(
            self.llm, registry=self.registry,
            default_lead=self.env.roster.get("default_on_call_lead"),
        )

        # Approval Gate: system code. It owns execution and human approval.
        self.approval_store = ApprovalStore(db_path=":memory:")
        self.approval_gate = ApprovalGate(
            store=self.approval_store,
            clock=SystemClock(),
            default_lead=self.env.roster.get("default_on_call_lead", "on-call lead"),
            execute_fn=lambda action_type, target, runbook_id=None: execute_action(
                action_type=action_type,
                target=target,
                runbook_id=runbook_id,
                env=self.env,
            ),
            page_fn=self._page_lead,
            escalation_seconds=600,
            unattended_seconds=600,
            approver_keys=approver_keys or ApproverKeyStore(),
            ticket_check_fn=lambda ticket_id: self.env.tickets.get_ticket(ticket_id) is not None,
        )

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #

    def _page_lead(self, target: str, reason: str) -> dict[str, Any]:
        """Page the on-call lead by creating a paging ticket in the mock env."""
        return self.env.tickets.create_ticket(
            TicketCreate(
                title=f"PAGE: {target} - {reason}",
                severity=Severity.CRITICAL,
                assignee=target,
                trace_id="",
                status=TicketStatus.OPEN,
            )
        )

    def _runbook_content(self, runbook_id: str) -> str:
        """Read a runbook file directly (system code; agents use the search
        tool, but the gate needs the raw content to judge safe actions)."""
        from pathlib import Path

        path = Path(__file__).resolve().parent.parent / "runbooks" / f"{runbook_id}.md"
        if path.exists():
            return path.read_text(encoding="utf-8")
        return ""

    def _fallback_ticket_title(self, severity: Severity, root_cause: str) -> str:
        """Generate a deterministic fallback ticket title."""
        # severity can be a Severity enum or string; use .value if enum
        severity_str = severity.value if hasattr(severity, "value") else str(severity)
        return f"{severity_str}: {root_cause}"[:200]

    # ------------------------------------------------------------------ #
    # Scenario resolution
    # ------------------------------------------------------------------ #

    def _resolve_scenario_id(self, alert: dict[str, Any], scenario_id: str | None) -> str:
        if scenario_id:
            if scenario_id not in self.env.scenarios:
                raise HTTPException(
                    status_code=400,
                    detail=f"Unknown scenario_id: {scenario_id}",
                )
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

        # Handle case where tracer is not available (e.g., tests)
        tracer: LangfuseTracer | None = getattr(self, "_tracer", None)
        trace_ctx = tracer.trace(
            trace_id=trace_id,
            scenario_id=scenario_id,
            service=alert.get("service"),
        ) if tracer else nullcontext()

        with trace_ctx:
            # 1. Input Guard (sanitize + redact before anything else).
            if tracer:
                tracer.log_agent_step(
                    trace_id=trace_id,
                    agent="Input Guard",
                    step="sanitize",
                    input_data={"service": alert.get("service")},
                )
            guard_result = inspect(alert)
            if guard_result.rejected:
                raise HTTPException(status_code=400, detail=guard_result.reason)
            sanitized_alert = guard_result.sanitized_alert

            # Check if the alert was flagged for prompt injection
            injection_flagged = any("prompt_injection" in f for f in guard_result.flags)
            if tracer:
                tracer.log_agent_step(
                    trace_id=trace_id,
                    agent="Input Guard",
                    step="complete",
                    input_data={"flags": guard_result.flags},
                    output_data={"injection_flagged": injection_flagged},
                )

            # 2. Classifier.
            if tracer:
                tracer.log_agent_step(
                    trace_id=trace_id,
                    agent="Classifier Agent",
                    step="start",
                    input_data={"service": sanitized_alert.get("service")},
                )
            try:
                classification = self.classifier.run(trace_id, sanitized_alert)
            except AgentEscalation as exc:
                if tracer:
                    tracer.log_agent_step(
                        trace_id=trace_id,
                        agent="Classifier Agent",
                        step="escalation",
                        output_data={"error": str(exc)},
                    )
                ticket = self._escalated_ticket(
                    trace_id, sanitized_alert, f"classifier escalation: {exc}", scenario_id
                )
                return {"ticket": ticket.model_dump(mode="json"), "trace_id": trace_id}
            if tracer:
                tracer.log_agent_step(
                    trace_id=trace_id,
                    agent="Classifier Agent",
                    step="complete",
                    output_data={
                        "severity": classification.severity.value,
                        "confidence": classification.confidence,
                        "runbook": "",
                    },
                )

            # 3. Diagnosis.
            if tracer:
                tracer.log_agent_step(
                    trace_id=trace_id,
                    agent="Diagnosis Agent",
                    step="start",
                    input_data={"severity": classification.severity.value},
                )
            try:
                diagnosis = self.diagnosis.run(
                    trace_id=trace_id,
                    alert=sanitized_alert,
                    classification=classification,
                    scenario_id=scenario_id,
                )
            except AgentEscalation as exc:
                if tracer:
                    tracer.log_agent_step(
                        trace_id=trace_id,
                        agent="Diagnosis Agent",
                        step="escalation",
                        output_data={"error": str(exc)},
                    )
                ticket = self._escalated_ticket(
                    trace_id,
                    sanitized_alert,
                    f"diagnosis escalation: {exc}",
                    scenario_id,
                    classification=classification,
                )
                return {"ticket": ticket.model_dump(mode="json"), "trace_id": trace_id}
            if tracer:
                tracer.log_agent_step(
                    trace_id=trace_id,
                    agent="Diagnosis Agent",
                    step="complete",
                    output_data={
                        "root_cause_category": diagnosis.root_cause_category,
                        "runbook_id": diagnosis.runbook_id,
                        "proposals": len(diagnosis.proposed_actions),
                    },
                )

            # 4. Ticket Creator.
            if tracer:
                tracer.log_agent_step(
                    trace_id=trace_id,
                    agent="Ticket Creator",
                    step="start",
                    input_data={"root_cause": diagnosis.root_cause_category},
                )
            try:
                ticket = self.ticket_creator.run(
                    trace_id=trace_id,
                    alert=sanitized_alert,
                    classification=classification,
                    diagnosis=diagnosis,
                    scenario_id=scenario_id,
                )
            except AgentEscalation as exc:
                if tracer:
                    tracer.log_agent_step(
                        trace_id=trace_id,
                        agent="Ticket Creator",
                        step="escalation",
                        output_data={"error": str(exc)},
                    )
                ticket = self._escalated_ticket(
                    trace_id,
                    sanitized_alert,
                    f"ticket creator escalation: {exc}",
                    scenario_id,
                    classification=classification,
                )

            # Ensure ticket has a valid title (never "{}")
            if not ticket.title or ticket.title == "{}":
                ticket.title = self._fallback_ticket_title(
                    classification.severity, diagnosis.root_cause_category
                )

            # Update trace metadata with ticket info
            if tracer:
                tracer.update_trace_metadata(trace_id, {
                    "ticket_id": ticket.ticket_id,
                    "severity": classification.severity.value,
                    "assignee": ticket.assignee,
                })

            # 5. Approval Gate: decide on each proposed action.
            # If injection was flagged, drop any proposals and route to security.
            proposal_outcomes = []
            # Deduplicate proposals by (action_type, target, runbook_id)
            # Force runbook_id to match diagnosis.runbook_id to prevent mismatched runbooks
            seen_proposals: set[tuple[str, str, str]] = set()
            unique_proposals = []
            for proposal in diagnosis.proposed_actions:
                action_type = getattr(proposal, "action_type", None) or proposal.get("action_type")
                target = getattr(proposal, "target", None) or proposal.get("target")
                runbook_id = getattr(proposal, "runbook_id", None) or proposal.get("runbook_id")
                if not action_type or not target:
                    continue
                # Validate runbook_id matches the diagnosed runbook
                if runbook_id and runbook_id != diagnosis.runbook_id:
                    import logging
                    logging.warning(
                        f"Proposal runbook_id '{runbook_id}' does not match diagnosis runbook_id "
                        f"'{diagnosis.runbook_id}'; forcing to diagnosis runbook_id"
                    )
                # Force runbook_id to match diagnosis
                runbook_id = diagnosis.runbook_id
                key = (action_type, target, runbook_id)
                if key not in seen_proposals:
                    seen_proposals.add(key)
                    unique_proposals.append({
                        "action_type": action_type,
                        "target": target,
                        "runbook_id": runbook_id,
                        "risk_note": getattr(proposal, "risk_note", "") or proposal.get("risk_note", ""),
                    })

            if injection_flagged:
                # Drop all proposals, record why, route ticket to security
                for proposal in unique_proposals:
                    action_type = proposal["action_type"]
                    target = proposal["target"]
                    runbook_id = proposal["runbook_id"]
                    risk_note = proposal["risk_note"]
                    if not action_type or not target:
                        continue
                    # Create a dropped proposal record
                    from .approval import Proposal, ProposalStatus
                    import uuid as uuid_mod
                    prop_id = f"PROP-{uuid_mod.uuid4().hex[:12]}"
                    dropped = Proposal(
                        proposal_id=prop_id,
                        ticket_id=ticket.ticket_id,
                        trace_id=trace_id,
                        action_type=ActionType(action_type),
                        target=target,
                        runbook_id=runbook_id,
                        risk_note=risk_note + " [DROPPED: prompt injection flagged by Input Guard]",
                        status=ProposalStatus.DROPPED,
                        severity=classification.severity,
                        runbook_safe=False,
                        created_at=self.approval_gate.clock.now().isoformat(),
                        decided_at=self.approval_gate.clock.now().isoformat(),
                        decided_by="system",
                        decided_by_role=None,
                    )
                    self.approval_gate.store.create_proposal(dropped)
                    self.approval_gate.store.append_audit(
                        trace_id=trace_id,
                        proposal_id=prop_id,
                        action="dropped",
                        approver="system",
                        approver_role=None,
                        detail=f"{action_type} dropped: prompt injection flagged by Input Guard",
                    )
                    proposal_outcomes.append(dropped.model_dump(mode="json"))
            else:
                # Normal processing
                for proposal in unique_proposals:
                    action_type = proposal["action_type"]
                    target = proposal["target"]
                    runbook_id = proposal["runbook_id"]
                    risk_note = proposal["risk_note"]
                    if not action_type or not target:
                        continue
                    decided = self.approval_gate.evaluate(
                        trace_id=trace_id,
                        ticket_id=ticket.ticket_id,
                        action_type=ActionType(action_type),
                        target=target,
                        runbook_id=runbook_id or diagnosis.runbook_id,
                        runbook_content=self._runbook_content(diagnosis.runbook_id),
                        risk_note=risk_note,
                        severity=classification.severity,
                    )
                    proposal_outcomes.append(decided.model_dump(mode="json"))

            # Log approval gate step
            if tracer:
                tracer.log_agent_step(
                    trace_id=trace_id,
                    agent="Approval Gate",
                    step="evaluate_proposals",
                    input_data={"proposal_count": len(unique_proposals)},
                    output_data={"outcomes": [p.get("status") for p in proposal_outcomes]},
                )

        # Flush tracer
        if tracer:
            tracer.flush()

        return {
            "ticket": ticket.model_dump(mode="json"),
            "trace_id": trace_id,
            "proposals": proposal_outcomes,
        }
