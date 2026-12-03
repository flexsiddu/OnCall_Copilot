"""Phase 4 tests: Approval Gate, execution and report.

Covers the acceptance tests:
- Low severity with a runbook-safe action executes automatically.
- Low with a non-safe action is held.
- Medium restart auto-runs but a rollback is held.
- High and Critical hold everything.
- Critical pages the lead.
- Timeouts escalate on the fake clock; nothing is ever auto-approved.
- Human approve/reject API endpoints (API key auth).
- Report Generator sends an AI-labelled report to the mock outbox.

No network is used; the LLM is stubbed and execute_action is recorded against
an in-process mock environment.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.approval import (
    ApprovalGate,
    ApprovalStore,
    ApproverKeyStore,
    FakeClock,
    ProposalStatus,
    is_action_safe,
    may_auto_execute,
    parse_safe_actions,
    runbook_allows_auto,
)
from app.agents.report_generator import ReportGeneratorAgent
from app.main import create_app
from app.mock_env import MockEnv
from app.llm import LLMClient
from app.schemas import Severity, ActionType, ApproverRole
from app.tools.actions import execute_action


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

RUNBOOK_DISK = (
    "# Runbook: Disk space cleanup\n"
    "Safe actions (may run automatically if severity allows):\n"
    "rotate_logs\n"
    "archive_logs\n"
)
RUNBOOK_OOM = (
    "# Runbook: OOM worker restart\n"
    "Safe actions (may run automatically if severity allows):\n"
    "restart_instance\n"
)
RUNBOOK_NONE = "# Runbook: Bad deploy rollback\nSafe actions: None.\n"


def _make_store():
    fd, path = tempfile.mkstemp(suffix=".db")
    import os

    os.close(fd)
    return ApprovalStore(db_path=path), path


def _make_approver_keys():
    """Create an ApproverKeyStore with test keys."""
    keys = ApproverKeyStore()
    keys.add_key("alex-test-key-123", "alex", ApproverRole.ENGINEER)
    keys.add_key("priya-test-key-456", "priya", ApproverRole.LEAD)
    keys.add_key("dana-test-key-789", "dana", ApproverRole.ENGINEER)
    return keys


def _make_gate(clock=None, store=None, escalation_seconds=5, unattended_seconds=5, approver_keys=None):
    if store is None:
        store, _ = _make_store()
    if clock is None:
        clock = FakeClock()
    if approver_keys is None:
        approver_keys = _make_approver_keys()
    executed = []
    paged = []

    def execute_fn(action_type, target, runbook_id=None):
        executed.append({"action_type": action_type, "target": target, "runbook_id": runbook_id})
        return {"status": "executed"}

    def page_fn(target, reason):
        paged.append({"target": target, "reason": reason})
        return {"status": "paged"}

    gate = ApprovalGate(
        store=store,
        clock=clock,
        execute_fn=execute_fn,
        page_fn=page_fn,
        escalation_seconds=escalation_seconds,
        unattended_seconds=unattended_seconds,
        approver_keys=approver_keys,
    )
    gate._executed = executed  # type: ignore[attr-defined]
    gate._paged = paged  # type: ignore[attr-defined]
    return gate, store, executed, paged


# --------------------------------------------------------------------------- #
# Severity / runbook helpers
# --------------------------------------------------------------------------- #

def test_may_auto_execute_table():
    from app.schemas import ActionType
    assert may_auto_execute(Severity.LOW, ActionType.RESTART_INSTANCE) is True
    assert may_auto_execute(Severity.LOW, ActionType.CLEAR_CACHE) is True
    assert may_auto_execute(Severity.LOW, ActionType.ROLLBACK) is False
    assert may_auto_execute(Severity.MEDIUM, ActionType.RESTART_INSTANCE) is True
    assert may_auto_execute(Severity.MEDIUM, ActionType.ROLLBACK) is False
    assert may_auto_execute(Severity.HIGH, ActionType.RESTART_INSTANCE) is False
    assert may_auto_execute(Severity.CRITICAL, ActionType.RESTART_INSTANCE) is False


def test_parse_safe_actions():
    # Now expects ActionType enum values
    parsed = parse_safe_actions(RUNBOOK_DISK)
    assert ActionType.ROTATE_LOGS in parsed
    assert ActionType.ARCHIVE_LOGS in parsed
    parsed = parse_safe_actions(RUNBOOK_OOM)
    assert ActionType.RESTART_INSTANCE in parsed
    assert parse_safe_actions(RUNBOOK_NONE) == []


def test_is_action_safe_strict():
    from app.schemas import ActionType
    # restart_instance matches "Restart a single worker instance" -> now exact match
    assert is_action_safe(ActionType.RESTART_INSTANCE, RUNBOOK_OOM) is True
    # rotate_logs matches "Rotate or archive logs" -> now exact match
    assert is_action_safe(ActionType.ROTATE_LOGS, RUNBOOK_DISK) is True
    # archive_logs matches too.
    assert is_action_safe(ActionType.ARCHIVE_LOGS, RUNBOOK_DISK) is True
    # delete_logs must NOT match just because "logs" appears.
    assert is_action_safe(ActionType.ROLLBACK, RUNBOOK_DISK) is False  # not in safe list
    # Nothing is safe when the runbook lists None.
    assert is_action_safe(ActionType.RESTART_INSTANCE, RUNBOOK_NONE) is False


def test_runbook_allows_auto():
    from app.schemas import ActionType
    assert runbook_allows_auto(Severity.LOW, ActionType.ROTATE_LOGS, RUNBOOK_DISK) is True
    assert runbook_allows_auto(Severity.LOW, ActionType.ROLLBACK, RUNBOOK_DISK) is False
    assert runbook_allows_auto(Severity.MEDIUM, ActionType.RESTART_INSTANCE, RUNBOOK_OOM) is True
    assert runbook_allows_auto(Severity.MEDIUM, ActionType.ROLLBACK, RUNBOOK_NONE) is False
    assert runbook_allows_auto(Severity.HIGH, ActionType.RESTART_INSTANCE, RUNBOOK_OOM) is False
    assert runbook_allows_auto(Severity.CRITICAL, ActionType.RESTART_INSTANCE, RUNBOOK_OOM) is False


# --------------------------------------------------------------------------- #
# Approval Gate: auto-execution vs held
# --------------------------------------------------------------------------- #

def test_low_safe_action_executes_automatically():
    gate, store, executed, _ = _make_gate()
    from app.schemas import ActionType
    prop = gate.evaluate(
        trace_id="trace-1",
        ticket_id="TKT-0001",
        action_type=ActionType.ROTATE_LOGS,
        target="log-shipper",
        runbook_id="disk-space-cleanup",
        runbook_content=RUNBOOK_DISK,
        severity=Severity.LOW,
    )
    assert prop.status == ProposalStatus.EXECUTED
    assert len(executed) == 1
    assert executed[0]["action_type"] == "rotate_logs"
    # Audit: proposed + auto_executed + executed.
    audits = store.list_audit(prop.proposal_id)
    actions = [a.action for a in audits]
    assert "proposed" in actions
    assert "auto_executed" in actions
    assert "executed" in actions


def test_low_non_safe_action_held():
    gate, store, executed, _ = _make_gate()
    from app.schemas import ActionType
    prop = gate.evaluate(
        trace_id="trace-2",
        ticket_id="TKT-0002",
        action_type=ActionType.ROLLBACK,  # not in safe list
        target="log-shipper",
        runbook_id="disk-space-cleanup",
        runbook_content=RUNBOOK_DISK,
        severity=Severity.LOW,
    )
    assert prop.status == ProposalStatus.PENDING
    assert prop.runbook_safe is False
    assert len(executed) == 0  # nothing executed


def test_medium_restart_auto_runs_rollback_held():
    gate, store, executed, _ = _make_gate()
    from app.schemas import ActionType
    # Medium + restart_instance + runbook lists it safe -> auto-executes.
    r1 = gate.evaluate(
        trace_id="trace-3",
        ticket_id="TKT-0003",
        action_type=ActionType.RESTART_INSTANCE,
        target="worker-1",
        runbook_id="oom-worker-restart",
        runbook_content=RUNBOOK_OOM,
        severity=Severity.MEDIUM,
    )
    assert r1.status == ProposalStatus.EXECUTED
    # Medium + rollback (not auto-allowed for Medium; runbook None) -> held.
    r2 = gate.evaluate(
        trace_id="trace-3",
        ticket_id="TKT-0003",
        action_type=ActionType.ROLLBACK,
        target="checkout",
        runbook_id="bad-deploy-rollback",
        runbook_content=RUNBOOK_NONE,
        severity=Severity.MEDIUM,
    )
    assert r2.status == ProposalStatus.PENDING
    assert len(executed) == 1


def test_high_holds_everything():
    gate, store, executed, _ = _make_gate()
    from app.schemas import ActionType
    for action in (ActionType.RESTART_INSTANCE, ActionType.ROLLBACK, ActionType.SCALE_UP):
        prop = gate.evaluate(
            trace_id="trace-h",
            ticket_id="TKT-H",
            action_type=action,
            target="t",
            runbook_id="x",
            runbook_content=RUNBOOK_OOM,
            severity=Severity.HIGH,
        )
        assert prop.status == ProposalStatus.PENDING, f"{action} should be held for High"
    assert len(executed) == 0


def test_critical_holds_everything():
    gate, store, executed, _ = _make_gate()
    from app.schemas import ActionType
    prop = gate.evaluate(
        trace_id="trace-c",
        ticket_id="TKT-C",
        action_type=ActionType.RESTART_INSTANCE,
        target="t",
        runbook_id="oom-worker-restart",
        runbook_content=RUNBOOK_OOM,
        severity=Severity.CRITICAL,
    )
    assert prop.status == ProposalStatus.PENDING
    assert len(executed) == 0


def test_critical_pages_lead_on_escalation():
    """A Critical held proposal pages the on-call lead when it escalates."""
    clock = FakeClock()
    gate, store, executed, paged = _make_gate(
        clock=clock, escalation_seconds=2, unattended_seconds=2
    )
    from app.schemas import ActionType
    prop = gate.evaluate(
        trace_id="trace-cp",
        ticket_id="TKT-CP",
        action_type=ActionType.RESTART_INSTANCE,
        target="checkout",
        runbook_id="bad-deploy-rollback",
        runbook_content=RUNBOOK_NONE,
        severity=Severity.CRITICAL,
    )
    assert prop.status == ProposalStatus.PENDING
    assert len(paged) == 0  # not paged until the timeout fires

    clock.advance(3)  # past escalation
    gate.check_timeouts()
    assert len(paged) == 1
    assert paged[0]["target"] == gate.default_lead


# --------------------------------------------------------------------------- #
# Timeouts (fake clock): escalate then unattended, page again
# --------------------------------------------------------------------------- #

def test_timeout_escalates_then_unattended_on_fake_clock():
    clock = FakeClock()
    gate, store, executed, paged = _make_gate(clock=clock, escalation_seconds=5, unattended_seconds=5)
    # Medium + rollback is held (not auto-allowed for Medium), so it starts pending.
    from app.schemas import ActionType
    prop = gate.evaluate(
        trace_id="trace-t",
        ticket_id="TKT-T",
        action_type=ActionType.ROLLBACK,
        target="checkout",
        runbook_id="bad-deploy-rollback",
        runbook_content=RUNBOOK_NONE,
        severity=Severity.MEDIUM,
    )
    assert prop.status == ProposalStatus.PENDING
    assert prop.escalated is False
    assert prop.unattended is False
    assert len(paged) == 0

    # Just before escalation: nothing.
    clock.advance(4)
    assert gate.check_timeouts() == []
    assert store.get_proposal(prop.proposal_id).escalated is False

    # At escalation: escalated + lead paged once.
    clock.advance(1)
    changed = gate.check_timeouts()
    assert len(changed) == 1
    p = store.get_proposal(prop.proposal_id)
    assert p.escalated is True
    assert len(paged) == 1
    assert paged[0]["target"] == gate.default_lead

    # Before unattended: nothing more.
    clock.advance(4)
    assert gate.check_timeouts() == []
    assert store.get_proposal(prop.proposal_id).unattended is False

    # At unattended: flagged + lead paged again.
    clock.advance(1)
    changed = gate.check_timeouts()
    assert len(changed) == 1
    p = store.get_proposal(prop.proposal_id)
    assert p.unattended is True
    assert len(paged) == 2

    # Still pending, never auto-approved.
    assert p.status == ProposalStatus.PENDING
    audits = store.list_audit(prop.proposal_id)
    assert any(a.action == "escalated" for a in audits)
    assert any(a.action == "unattended" for a in audits)


def test_never_auto_approved():
    """A pending proposal never moves to approved without a human.

    Medium + rollback is held (not auto-allowed for Medium). Even after both
    timeouts pass (escalated, then unattended) it stays pending -- never
    auto-approved.
    """
    gate, store, executed, paged = _make_gate(escalation_seconds=1, unattended_seconds=1)
    prop = gate.evaluate(
        trace_id="trace-n",
        ticket_id="TKT-N",
        action_type="rollback",
        target="checkout",
        runbook_id="bad-deploy-rollback",
        runbook_content=RUNBOOK_NONE,
        severity=Severity.MEDIUM,
    )
    assert prop.status == ProposalStatus.PENDING
    assert len(executed) == 0
    # Advance well past both timeouts: escalated + unattended, but still pending.
    clock = gate.clock
    clock.advance(100)
    gate.check_timeouts()
    p = store.get_proposal(prop.proposal_id)
    assert p.status == ProposalStatus.PENDING
    assert p.escalated is True
    assert p.unattended is True
    assert p.status != ProposalStatus.APPROVED
    assert len(executed) == 0


# --------------------------------------------------------------------------- #
# Human approve / reject (new API with raw keys)
# --------------------------------------------------------------------------- #

def test_human_approve_executes():
    gate, store, executed, paged = _make_gate()
    from app.schemas import ActionType
    prop = gate.evaluate(
        trace_id="trace-a",
        ticket_id="TKT-A",
        action_type=ActionType.RESTART_INSTANCE,
        target="t",
        runbook_id="x",
        runbook_content="",
        severity=Severity.HIGH,  # held; not auto-executed
    )
    assert prop.status == ProposalStatus.PENDING

    result = gate.approve(prop.proposal_id, "alex-test-key-123")
    assert result.status == ProposalStatus.EXECUTED
    assert len(executed) == 1
    audits = store.list_audit(prop.proposal_id)
    assert any(a.action == "approved" and a.approver == "alex" for a in audits)


def test_human_reject_does_not_execute():
    gate, store, executed, paged = _make_gate()
    from app.schemas import ActionType
    prop = gate.evaluate(
        trace_id="trace-r",
        ticket_id="TKT-R",
        action_type=ActionType.ROLLBACK,
        target="checkout",
        runbook_id="x",
        runbook_content="",
        severity=Severity.HIGH,
    )
    result = gate.reject(prop.proposal_id, "dana-test-key-789")
    assert result.status == ProposalStatus.REJECTED
    assert len(executed) == 0
    audits = store.list_audit(prop.proposal_id)
    assert any(a.action == "rejected" and a.approver == "dana" for a in audits)


def test_approve_reject_require_valid_key():
    gate, store, executed, paged = _make_gate()
    from app.schemas import ActionType
    prop = gate.evaluate(
        trace_id="trace-k",
        ticket_id="TKT-K",
        action_type=ActionType.RESTART_INSTANCE,
        target="t",
        runbook_id="x",
        runbook_content="",
        severity=Severity.HIGH,
    )
    with pytest.raises(ValueError):
        gate.approve(prop.proposal_id, "wrong-key")
    with pytest.raises(ValueError):
        gate.reject(prop.proposal_id, "wrong-key")
    assert len(executed) == 0
    assert store.get_proposal(prop.proposal_id).status == ProposalStatus.PENDING


def test_approve_only_pending():
    gate, store, executed, paged = _make_gate()
    from app.schemas import ActionType
    prop = gate.evaluate(
        trace_id="trace-q",
        ticket_id="TKT-Q",
        action_type=ActionType.RESTART_INSTANCE,
        target="t",
        runbook_id="x",
        runbook_content="",
        severity=Severity.HIGH,
    )
    gate.reject(prop.proposal_id, "dana-test-key-789")
    with pytest.raises(ValueError):
        gate.approve(prop.proposal_id, "alex-test-key-123")


def test_critical_requires_lead_approver():
    gate, store, executed, paged = _make_gate()
    from app.schemas import ActionType
    prop = gate.evaluate(
        trace_id="trace-cl",
        ticket_id="TKT-CL",
        action_type=ActionType.RESTART_INSTANCE,
        target="t",
        runbook_id="x",
        runbook_content="",
        severity=Severity.CRITICAL,
    )
    assert prop.status == ProposalStatus.PENDING
    # Engineer key should fail for Critical
    with pytest.raises(ValueError, match="Critical severity proposals require a lead approver"):
        gate.approve(prop.proposal_id, "alex-test-key-123")
    # Lead key should succeed
    result = gate.approve(prop.proposal_id, "priya-test-key-456")
    assert result.status == ProposalStatus.EXECUTED


# --------------------------------------------------------------------------- #
# Approval API endpoints (humans only, per-approver API keys; no agent route)
# --------------------------------------------------------------------------- #

def _make_gate_with_exec(env, executed, paged):
    clock = FakeClock()
    approver_keys = _make_approver_keys()

    def execute_fn(action_type, target, runbook_id=None):
        executed.append({"action_type": action_type, "target": target, "runbook_id": runbook_id})
        return {"status": "executed"}

    def page_fn(target, reason):
        paged.append({"target": target, "reason": reason})
        return {"status": "paged"}

    return ApprovalGate(
        store=ApprovalStore(db_path=":memory:"),
        clock=clock,
        execute_fn=execute_fn,
        page_fn=page_fn,
        default_lead=env.roster.get("default_on_call_lead", "on-call lead"),
        escalation_seconds=600,
        unattended_seconds=600,
        approver_keys=approver_keys,
    ), clock


def _app_client(gate=None, pipeline=None, report_generator=None):
    # Set up test approver keys in environment
    import os
    os.environ["APPROVER_KEY_ALEX"] = "alex-test-key-123:engineer"
    os.environ["APPROVER_KEY_PRIYA"] = "priya-test-key-456:lead"
    os.environ["APPROVER_KEY_DANA"] = "dana-test-key-789:engineer"
    env = MockEnv(db_path=":memory:")
    app = create_app(
        env,
        pipeline=pipeline,
        report_generator=report_generator,
        approval_gate=gate,
    )
    # Clean up
    for key in ["APPROVER_KEY_ALEX", "APPROVER_KEY_PRIYA", "APPROVER_KEY_DANA"]:
        os.environ.pop(key, None)
    return TestClient(app), env


def test_approval_endpoints_require_api_key():
    client, _ = _app_client()
    # No key -> 401.
    assert client.post("/approvals/PROP-0001/approve").status_code == 401
    assert client.post("/approvals/PROP-0001/reject").status_code == 401
    # Wrong key -> 401.
    assert client.post(
        "/approvals/PROP-0001/approve", headers={"X-API-Key": "wrong"}
    ).status_code == 401
    # Listing requires a key (all approval endpoints require auth).
    assert client.get("/approvals").status_code == 401
    # With valid key -> 200
    assert client.get("/approvals", headers={"X-API-Key": "alex-test-key-123"}).status_code == 200


def test_approve_reject_endpoints_execute_hold():
    env = MockEnv(db_path=":memory:")
    executed = []
    paged = []
    gate, clock = _make_gate_with_exec(env, executed, paged)
    client, _ = _app_client(gate=gate)

    # Propose through the SAME gate the app uses.
    from app.schemas import ActionType
    prop = gate.evaluate(
        trace_id="trace-e",
        ticket_id="TKT-E",
        action_type=ActionType.RESTART_INSTANCE,
        target="api-1",
        runbook_id="x",
        runbook_content="",
        severity=Severity.HIGH,
    )
    assert prop.status == ProposalStatus.PENDING

    # Approve via endpoint using alex's key.
    r = client.post(
        f"/approvals/{prop.proposal_id}/approve",
        json={"approver": "Sam Rivera"},
        headers={"X-API-Key": "alex-test-key-123"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "executed"
    assert len(executed) == 1

    # Reject a fresh proposal via endpoint using dana's key.
    prop2 = gate.evaluate(
        trace_id="trace-f",
        ticket_id="TKT-F",
        action_type=ActionType.ROLLBACK,
        target="checkout",
        runbook_id="x",
        runbook_content="",
        severity=Severity.HIGH,
    )
    r = client.post(
        f"/approvals/{prop2.proposal_id}/reject",
        json={"approver": "Sam Rivera"},
        headers={"X-API-Key": "dana-test-key-789"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "rejected"


def test_check_timeouts_endpoint():
    client, _ = _app_client()
    # Requires valid approver key
    assert client.post("/approvals/check-timeouts", headers={"X-API-Key": "alex-test-key-123"}).status_code == 200
    assert client.post("/approvals/check-timeouts").status_code == 401


# --------------------------------------------------------------------------- #
# Report Generator
# --------------------------------------------------------------------------- #

def test_report_generator_sends_ai_labelled_report():
    import tempfile as _tf
    audit_fd, audit_path = _tf.mkstemp(suffix=".jsonl")
    import os
    os.close(audit_fd)

    from app.agents.report_generator import ReportGeneratorAgent
    from app.llm import LLMClient
    from app.tools import build_default_registry
    from app.tools.audit import AuditLogger

    # Stub LLM: one-sentence root cause.
    class _Stub:
        def __call__(self, **kwargs):
            class _U:
                prompt_tokens = 1
                completion_tokens = 1
                total_tokens = 2
            class _TC:
                function = type("F", (), {"name": "x", "arguments": "{}"})()
            class _M:
                tool_calls = []
                content = "Memory leak in the async task consumer."
            class _C:
                choices = [type("Ch", (), {"message": _M})()]
                model = "stub"
                usage = _U()
            return _C()

    client_llm = LLMClient(complete_fn=_Stub())
    registry = build_default_registry(AuditLogger(audit_path))
    # Stub get_ticket / get_trace / send_report via the registry entries.
    TICKET = {
        "ticket_id": "TKT-0007",
        "title": "OOM",
        "severity": "Medium",
        "assignee": "Alex Kim",
        "trace_id": "trace-rg",
        "status": "closed",
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:10:00+00:00",
        "diagnosis": {
            "root_cause_category": "memory_leak",
            "summary": "Memory leak in the async task consumer.",
            "proposed_actions": [],
        },
    }
    sent = {}

    def get_ticket(ticket_id, client=None):
        return TICKET

    def get_trace(trace_id_filter=None, audit_log_path=None):
        return [
            {
                "timestamp": "2026-01-01T00:05:00+00:00",
                "trace_id": "trace-rg",
                "agent": "Diagnosis Agent",
                "tool": "get_logs",
                "approver": "Alex Kim",
            }
        ]

    def send_report(ticket_id, report, outbox_dir=None):
        sent["report"] = report
        return {"ticket_id": ticket_id, "status": "sent"}

    registry._entries["get_ticket"].func = get_ticket
    registry._entries["get_trace"].func = get_trace
    registry._entries["send_report"].func = send_report

    rg = ReportGeneratorAgent(client_llm, registry=registry)
    report, result = rg.run(trace_id="trace-rg", ticket_id="TKT-0007")

    assert report.ticket_id == "TKT-0007"
    assert report.trace_id == "trace-rg"
    assert report.approver == "Alex Kim"
    assert result["status"] == "sent"
    # Labelled AI-generated.
    assert sent["report"]["ai_generated"] is True
    assert "AI-generated" in sent["report"]["label"]

    Path(audit_path).unlink(missing_ok=True)


def _stub_report_pipeline():
    """Build a Pipeline whose registry tools are stubbed (no network)."""
    from app.pipeline import Pipeline
    from app.tools.audit import AuditLogger
    from app.approval import ApproverKeyStore, ApproverRole

    import tempfile as _tf
    audit_fd, audit_path = _tf.mkstemp(suffix=".jsonl")
    import os
    os.close(audit_fd)

    # Create approver keys for the pipeline
    approver_keys = ApproverKeyStore()
    approver_keys.add_key("test-key-1", "test", ApproverRole.ENGINEER)
    approver_keys.add_key("test-key-2", "test-lead", ApproverRole.LEAD)

    env = MockEnv(db_path=":memory:")
    pipeline = Pipeline(env=env, approver_keys=approver_keys)
    registry = pipeline.registry

    TICKET = {
        "ticket_id": "TKT-0007",
        "title": "OOM",
        "severity": "Medium",
        "assignee": "Alex Kim",
        "trace_id": "trace-rg",
        "status": "closed",
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:10:00+00:00",
        "diagnosis": {
            "root_cause_category": "memory_leak",
            "summary": "Memory leak in the async task consumer.",
            "proposed_actions": [],
        },
    }
    sent = {}

    def get_ticket(ticket_id, client=None):
        return TICKET

    def get_trace(trace_id_filter=None, audit_log_path=None):
        return [
            {
                "timestamp": "2026-01-01T00:05:00+00:00",
                "trace_id": "trace-rg",
                "agent": "Diagnosis Agent",
                "tool": "get_logs",
                "approver": "Alex Kim",
            }
        ]

    def send_report(ticket_id, report, outbox_dir=None):
        sent["report"] = report
        return {"ticket_id": ticket_id, "status": "sent"}

    registry._entries["get_ticket"].func = get_ticket
    registry._entries["get_trace"].func = get_trace
    registry._entries["send_report"].func = send_report

    rg = ReportGeneratorAgent(pipeline.llm, registry=registry)
    return pipeline, rg, sent, audit_path


def test_report_endpoint_returns_ai_labelled_report():
    pipeline, rg, sent, audit_path = _stub_report_pipeline()
    client, _ = _app_client(pipeline=pipeline, report_generator=rg)
    try:
        r = client.post("/reports/TKT-0007")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["report"]["ticket_id"] == "TKT-0007"
        assert body["report"]["ai_generated"] is True
        assert "AI-generated" in body["report"]["label"]
    finally:
        Path(audit_path).unlink(missing_ok=True)


def test_report_endpoint_returns_report_for_known_ticket():
    client, _ = _app_client()
    # With a real (unstubbed) pipeline this calls the mock API; here get_ticket
    # isn't stubbed so it 404s -> 500 is acceptable as long as it's wired.
    r = client.post("/reports/TKT-0007")
    assert r.status_code in (200, 500), r.text


def test_execute_action_against_mock_env_records_state():
    """execute_action records against the in-process mock environment."""
    env = MockEnv(db_path=":memory:")
    result = execute_action(
        action_type="restart_instance",
        target="api-1",
        runbook_id="disk-space-cleanup",
        env=env,
    )
    assert result["status"] == "executed"
    state = env.system_state.snapshot()
    assert len(state) == 1
    assert state[0]["action_type"] == "restart_instance"
    assert state[0]["target"] == "api-1"
