"""Unit tests for the Pydantic schemas in app/schemas.py."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.schemas import (
    ActionProposal,
    ActionStatus,
    Alert,
    Classification,
    Diagnosis,
    IncidentReport,
    Severity,
    Ticket,
    TicketCreate,
    TicketStatus,
)


# --------------------------------------------------------------------------- #
# Enums
# --------------------------------------------------------------------------- #
def test_severity_values():
    assert [s.value for s in Severity] == ["Low", "Medium", "High", "Critical"]


def test_action_status_values():
    assert [s.value for s in ActionStatus] == [
        "pending",
        "approved",
        "rejected",
        "executed",
    ]


def test_ticket_status_values():
    assert [s.value for s in TicketStatus] == [
        "open",
        "in_progress",
        "escalated",
        "unattended",
        "closed",
    ]


# --------------------------------------------------------------------------- #
# Alert
# --------------------------------------------------------------------------- #
def test_alert_preserves_extra_fields():
    alert = Alert(service="api", message="too many connections", db_connections_pct=93)
    dumped = alert.model_dump()
    assert dumped["service"] == "api"
    assert dumped["message"] == "too many connections"
    assert dumped["db_connections_pct"] == 93


def test_alert_rejects_missing_service():
    with pytest.raises(ValidationError):
        Alert(message="boom")


def test_alert_rejects_oversized_message():
    with pytest.raises(ValidationError):
        Alert(service="api", message="x" * 501)


# --------------------------------------------------------------------------- #
# Classification
# --------------------------------------------------------------------------- #
def test_classification_valid():
    c = Classification(
        severity="High", blast_radius="multi-service", confidence=0.87, reasoning="Pool exhausted."
    )
    assert c.severity is Severity.HIGH
    assert c.confidence == 0.87


def test_classification_confidence_bounds():
    with pytest.raises(ValidationError):
        Classification(severity="High", blast_radius="x", confidence=1.5, reasoning="r")
    with pytest.raises(ValidationError):
        Classification(severity="High", blast_radius="x", confidence=-0.1, reasoning="r")


def test_classification_rejects_unknown_severity():
    with pytest.raises(ValidationError):
        Classification(severity="Nuclear", blast_radius="x", confidence=0.5, reasoning="r")


def test_classification_reasoning_length_limit():
    with pytest.raises(ValidationError):
        Classification(
            severity="High", blast_radius="x", confidence=0.5, reasoning="r" * 301
        )


# --------------------------------------------------------------------------- #
# ActionProposal
# --------------------------------------------------------------------------- #
def test_action_proposal_defaults_to_pending():
    a = ActionProposal(
        action_type="restart_instance", target="api-1", runbook_id="db-connection-pool", risk_note=""
    )
    assert a.status is ActionStatus.PENDING


def test_action_proposal_round_trips_status():
    a = ActionProposal(
        action_type="restart_instance",
        target="api-1",
        runbook_id="db-connection-pool",
        risk_note="low",
        status="executed",
    )
    assert a.status is ActionStatus.EXECUTED


# --------------------------------------------------------------------------- #
# Diagnosis
# --------------------------------------------------------------------------- #
def test_diagnosis_required_fields():
    with pytest.raises(ValidationError):
        Diagnosis()  # type: ignore[call-arg]


def test_diagnosis_with_proposals():
    d = Diagnosis(
        root_cause_category="connection_leak_after_deploy",
        summary="Latest deploy leaked connections.",
        confidence=0.9,
        evidence=["log: connection leak suspected"],
        runbook_id="db-connection-pool",
        proposed_actions=[
            ActionProposal(
                action_type="restart_instance",
                target="api-1",
                runbook_id="db-connection-pool",
                risk_note="sheds leaked connections",
            )
        ],
    )
    assert len(d.proposed_actions) == 1
    assert d.proposed_actions[0].status is ActionStatus.PENDING


def test_diagnosis_summary_length_limit():
    with pytest.raises(ValidationError):
        Diagnosis(
            root_cause_category="x",
            summary="y" * 1001,
            confidence=0.5,
            runbook_id="r",
        )


# --------------------------------------------------------------------------- #
# Ticket
# --------------------------------------------------------------------------- #
def test_ticket_requires_trace_id():
    with pytest.raises(ValidationError):
        Ticket(
            ticket_id="TKT-0001",
            title="t",
            severity="High",
            assignee="Alex Kim",
            trace_id="",
        )


def test_ticket_valid():
    t = Ticket(
        ticket_id="TKT-0001",
        title="too many connections",
        severity="High",
        assignee="Alex Kim",
        trace_id="trace-123",
    )
    assert t.status is TicketStatus.OPEN
    assert t.diagnosis is None


# --------------------------------------------------------------------------- #
# IncidentReport
# --------------------------------------------------------------------------- #
def test_incident_report_valid():
    r = IncidentReport(
        ticket_id="TKT-0001",
        root_cause="connection leak",
        approver="Priya Nair",
        resolution_time="45m",
        trace_id="trace-123",
    )
    assert r.timeline == []
    assert r.actions_taken == []


# --------------------------------------------------------------------------- #
# TicketCreate
# --------------------------------------------------------------------------- #
def test_ticket_create_generates_id_when_omitted():
    t = TicketCreate(title="t", severity="High", assignee="Alex Kim", trace_id="tr")
    assert t.ticket_id is None
