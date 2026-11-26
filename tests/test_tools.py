"""Tests for the tool registry and all tools (app/tools/).

Covers:
- Cross-agent tool calls blocked with PermissionError + audit record.
- execute_action not callable by any agent through the registry.
- Every allowed call logged to JSONL audit log with trace_id, agent, tool,
  inputs, outputs, latency (after redaction).
- Tools call mock APIs through HTTPX, never the database directly.
- Read-only tools are incapable of writing (only GET).
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import httpx
import pytest

from app.tools import (
    DIAGNOSIS_AGENT,
    REPORT_GENERATOR,
    TICKET_CREATOR,
    build_default_registry,
)
from app.tools.audit import AuditLogger
from app.tools.monitoring import get_logs, get_metrics, get_recent_deploys
from app.tools.roster import get_oncall_roster
from app.tools.tickets import create_ticket, get_ticket
from app.tools.paging import page_oncall
from app.tools.actions import propose_action, execute_action


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #

@pytest.fixture()
def audit_path():
    with tempfile.NamedTemporaryFile(suffix=".jsonl", delete=False, mode="w") as fh:
        yield fh.name
    Path(fh.name).unlink(missing_ok=True)


@pytest.fixture()
def registry(audit_path):
    logger = AuditLogger(audit_path)
    return build_default_registry(logger)


def audit_records(audit_path):
    path = Path(audit_path)
    if not path.exists():
        return []
    records = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


# --------------------------------------------------------------------------- #
# Mock HTTP transport for testing tools without a running server
# --------------------------------------------------------------------------- #

def _mock_transport(routes: dict[str, tuple[int, object]]) -> httpx.MockTransport:
    """Build an httpx.MockTransport from a {path: (status, json_body)} map."""

    def handler(request: httpx.Request) -> httpx.Response:
        key = str(request.url.path)
        if key in routes:
            status, body = routes[key]
            return httpx.Response(status, json=body)
        return httpx.Response(404, json={"detail": "not found"})

    return httpx.MockTransport(handler)


def _mock_client(routes: dict[str, tuple[int, object]]) -> httpx.Client:
    return httpx.Client(
        base_url="http://testserver",
        transport=_mock_transport(routes),
    )


LOGS = [
    {"timestamp": "2026-11-22T18:56:00Z", "level": "ERROR", "service": "api", "message": "pool exhausted"},
]
METRICS = [
    {"name": "db_connections_pct", "unit": "%", "samples": [{"timestamp": "t", "value": 93}]},
]
DEPLOYS = [
    {"id": "d-1", "service": "api", "version": "v1.4.2", "status": "succeeded"},
]
ROSTER = {
    "default_on_call_lead": "Priya Nair",
    "members": [{"name": "Alex Kim", "skills": ["database"], "available": True, "on_call": True}],
}
TICKET = {
    "ticket_id": "TKT-0001",
    "title": "test",
    "severity": "High",
    "assignee": "Alex Kim",
    "trace_id": "trace-1",
    "status": "open",
}


# --------------------------------------------------------------------------- #
# Registry: permission enforcement
# --------------------------------------------------------------------------- #

def test_cross_agent_call_blocked(registry, audit_path):
    """Diagnosis Agent calling Ticket Creator's tool raises PermissionError."""
    client = _mock_client({"/tickets": (201, TICKET)})
    with pytest.raises(PermissionError):
        registry.call(
            trace_id="trace-1",
            agent=DIAGNOSIS_AGENT,
            name="create_ticket",
            ticket_data=TICKET,
            client=client,
        )
    records = audit_records(audit_path)
    assert any(r["tool"] == "create_ticket" and r["denied"] is True for r in records)


def test_correct_agent_can_call(registry, audit_path):
    """Ticket Creator can call create_ticket."""
    client = _mock_client({"/tickets": (201, TICKET)})
    result = registry.call(
        trace_id="trace-1",
        agent=TICKET_CREATOR,
        name="create_ticket",
        ticket_data=TICKET,
        client=client,
    )
    assert result == TICKET
    records = audit_records(audit_path)
    assert any(r["tool"] == "create_ticket" and r["denied"] is False for r in records)


def test_execute_action_not_callable_by_any_agent(registry, audit_path):
    """execute_action has no registered agent; any agent calling it is blocked."""
    for agent in (DIAGNOSIS_AGENT, TICKET_CREATOR, REPORT_GENERATOR, "Approval Gate"):
        with pytest.raises(PermissionError):
            registry.call(
                trace_id="trace-1",
                agent=agent,
                name="execute_action",
                action_type="restart",
                target="api-1",
            )
    records = audit_records(audit_path)
    denied = [r for r in records if r["tool"] == "execute_action" and r["denied"] is True]
    assert len(denied) == 4, f"expected 4 denied execute_action records, got {len(denied)}"


def test_unknown_tool_raises_key_error(registry):
    with pytest.raises(KeyError):
        registry.call(trace_id="t", agent=DIAGNOSIS_AGENT, name="nonexistent_tool")


# --------------------------------------------------------------------------- #
# Audit log: trace_id, agent, tool, inputs, outputs, latency, redaction
# --------------------------------------------------------------------------- #

def test_audit_record_fields(registry, audit_path):
    client = _mock_client({"/monitoring/scenarios/EVAL-001/logs": (200, LOGS)})
    registry.call(
        trace_id="trace-abc",
        agent=DIAGNOSIS_AGENT,
        name="get_logs",
        scenario_id="EVAL-001",
        client=client,
    )
    records = audit_records(audit_path)
    assert len(records) == 1
    rec = records[0]
    assert rec["trace_id"] == "trace-abc"
    assert rec["agent"] == DIAGNOSIS_AGENT
    assert rec["tool"] == "get_logs"
    assert rec["denied"] is False
    assert "latency_ms" in rec and rec["latency_ms"] >= 0
    assert "timestamp" in rec


def test_audit_inputs_redacted(registry, audit_path):
    """Audit inputs must not contain secrets or emails."""
    client = _mock_client({"/tickets": (201, {**TICKET, "ticket_id": "TKT-0002"})})
    ticket_data = dict(TICKET)
    ticket_data["assignee"] = "user@test.com"
    ticket_data["secret_key"] = "sk_live_12345"
    registry.call(
        trace_id="trace-redact",
        agent=TICKET_CREATOR,
        name="create_ticket",
        ticket_data=ticket_data,
        client=client,
    )
    records = audit_records(audit_path)
    rec = records[0]
    inputs_str = str(rec["inputs"])
    assert "sk_live_12345" not in inputs_str
    assert "user@test.com" not in inputs_str


def test_audit_outputs_redacted(registry, audit_path):
    """Audit outputs must not contain secrets or emails."""
    leaked_ticket = dict(TICKET)
    leaked_ticket["assignee"] = "user@test.com"
    leaked_ticket["trace_id"] = "sk_live_12345"
    client = _mock_client({"/tickets": (201, leaked_ticket)})
    registry.call(
        trace_id="trace-out",
        agent=TICKET_CREATOR,
        name="create_ticket",
        ticket_data=TICKET,
        client=client,
    )
    records = audit_records(audit_path)
    rec = records[0]
    outputs_str = str(rec["outputs"])
    assert "user@test.com" not in outputs_str
    assert "sk_live_12345" not in outputs_str


# --------------------------------------------------------------------------- #
# Tools call mock APIs through HTTPX, never the database
# --------------------------------------------------------------------------- #

def test_get_logs_uses_http(registry, audit_path):
    client = _mock_client({"/monitoring/scenarios/EVAL-001/logs": (200, LOGS)})
    result = registry.call(
        trace_id="t", agent=DIAGNOSIS_AGENT, name="get_logs", scenario_id="EVAL-001", client=client
    )
    assert result == LOGS


def test_get_metrics_uses_http(registry, audit_path):
    client = _mock_client({"/monitoring/scenarios/EVAL-001/metrics": (200, METRICS)})
    result = registry.call(
        trace_id="t", agent=DIAGNOSIS_AGENT, name="get_metrics", scenario_id="EVAL-001", client=client
    )
    assert result == METRICS


def test_get_recent_deploys_uses_http(registry, audit_path):
    client = _mock_client({"/monitoring/scenarios/EVAL-001/deploys": (200, DEPLOYS)})
    result = registry.call(
        trace_id="t", agent=DIAGNOSIS_AGENT, name="get_recent_deploys", scenario_id="EVAL-001", client=client
    )
    assert result == DEPLOYS


def test_get_oncall_roster_uses_http(registry, audit_path):
    client = _mock_client({"/roster": (200, ROSTER)})
    result = registry.call(
        trace_id="t", agent=TICKET_CREATOR, name="get_oncall_roster", client=client
    )
    assert result == ROSTER


def test_create_ticket_uses_http(registry, audit_path):
    client = _mock_client({"/tickets": (201, TICKET)})
    result = registry.call(
        trace_id="t", agent=TICKET_CREATOR, name="create_ticket", ticket_data=TICKET, client=client
    )
    assert result == TICKET


def test_get_ticket_uses_http(registry, audit_path):
    client = _mock_client({"/tickets/TKT-0001": (200, TICKET)})
    result = registry.call(
        trace_id="t", agent=REPORT_GENERATOR, name="get_ticket", ticket_id="TKT-0001", client=client
    )
    assert result == TICKET


# --------------------------------------------------------------------------- #
# Read-only tools cannot write (only GET)
# --------------------------------------------------------------------------- #

def test_readonly_tools_only_use_get():
    """Read-only tool modules only define GET-based functions."""
    import app.tools.monitoring as mon
    import app.tools.roster as ros
    import app.tools.runbooks as rb

    # Read-only modules must not import sqlite3.
    for mod in (mon, ros, rb):
        src = Path(mod.__file__).read_text(encoding="utf-8")
        assert "sqlite3" not in src, f"{mod.__name__} must not touch the database"

    # get_logs/get_metrics/get_recent_deploys only call client.get.
    mon_src = Path(mon.__file__).read_text(encoding="utf-8")
    assert "client.get" in mon_src
    assert "client.post" not in mon_src
    assert "client.patch" not in mon_src
    assert "client.put" not in mon_src
    assert "client.delete" not in mon_src


# --------------------------------------------------------------------------- #
# Direct (non-registry) tool calls still work for read-only tools
# --------------------------------------------------------------------------- #

def test_propose_action_returns_proposal():
    result = propose_action(
        action_type="restart_instance",
        target="api-1",
        runbook_id="db-connection-pool",
        risk_note="sheds leaked connections",
    )
    assert result["action_type"] == "restart_instance"
    assert result["target"] == "api-1"
    assert result["runbook_id"] == "db-connection-pool"
    assert result["status"] == "pending"


def test_execute_action_direct_call_works():
    """execute_action can be called directly (Approval Gate only) and records
    against the mock environment state."""
    client = _mock_client({"/mock/system/execute": (200, {"status": "executed"})})
    result = execute_action(
        action_type="restart_instance", target="api-1", client=client
    )
    assert result["status"] == "executed"
