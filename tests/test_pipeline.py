"""Unit tests for the pipeline (app/pipeline.py) using a stub LLM -- no network.

Covers:
- Full pipeline produces a ticket + trace_id with runbook citation
- Classifier validation failure -> escalated ticket
- Diagnosis validation failure -> escalated ticket
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from app.pipeline import Pipeline
from app.llm import LLMClient
from app.agents.classifier import ClassifierAgent
from app.agents.diagnosis import DiagnosisAgent
from app.agents.ticket_creator import TicketCreatorAgent
from app.tools import build_default_registry
from app.tools.audit import AuditLogger


# --------------------------------------------------------------------------- #
# Fake OpenAI-compatible response objects
# --------------------------------------------------------------------------- #

class _FakeMessage:
    def __init__(self, content=None, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls or []


class _FakeToolCall:
    def __init__(self, call_id, name, arguments):
        self.id = call_id
        self.function = _FakeFunction(name, arguments)
        # Store arguments as a dict for easy access
        self.arguments = arguments if isinstance(arguments, str) else json.dumps(arguments)
    
    def get(self, key, default=None):
        """Mimic dict.get() for compatibility."""
        if key == "arguments":
            return self.arguments
        return default


class _FakeFunction:
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments


class _FakeChoice:
    def __init__(self, message):
        self.message = message


class _FakeUsage:
    def __init__(self, total):
        self.prompt_tokens = 5
        self.completion_tokens = 5
        self.total_tokens = total


class _FakeResponse:
    def __init__(self, content=None, tool_calls=None, model="stub", total_tokens=10, reasoning_tokens=0):
        self.choices = [_FakeChoice(_FakeMessage(content, tool_calls))]
        self.model = model
        self.usage = _FakeUsage(total_tokens)
        self.total_tokens = total_tokens
        self.reasoning_tokens = reasoning_tokens
        # Also expose tool_calls at top level for compatibility
        self.tool_calls = tool_calls or []
        self.content = content


def _tool_call(call_id, name, arguments):
    return _FakeToolCall(call_id, name, json.dumps(arguments))


# --------------------------------------------------------------------------- #
# Stub LLM
# --------------------------------------------------------------------------- #

class _StubLLM:
    def __init__(self, chat_responses, forced_responses):
        self.chat_responses = list(chat_responses)
        self.forced_responses = list(forced_responses)
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        # Check if this is a forced tool call (has tools parameter with a single submit_* tool)
        # Regular chat calls pass multiple tools (search_runbooks, get_logs, etc.)
        # Forced tool calls pass a single tool with name like "submit_diagnosis"
        tools = kwargs.get("tools")
        if tools and len(tools) == 1 and tools[0].get("function", {}).get("name", "").startswith("submit_"):
            # This is a forced tool call - return the forced response
            if self.forced_responses:
                return self.forced_responses.pop(0)
            return _FakeResponse(content="{}")
        # Regular chat completion
        if not self.chat_responses:
            return _FakeResponse(content="{}")
        return self.chat_responses.pop(0)


def _make_client(chat_responses, forced_responses):
    return LLMClient(complete_fn=_StubLLM(chat_responses, forced_responses))


# --------------------------------------------------------------------------- #
# Mock tool functions (no HTTP, no DB)
# --------------------------------------------------------------------------- #

ROSTER = {
    "default_on_call_lead": "Priya Nair",
    "members": [
        {"name": "Alex Kim", "skills": ["database"], "available": True, "on_call": True},
        {"name": "Dana Patel", "skills": ["database"], "available": True, "on_call": True},
    ],
}

TICKET = {
    "ticket_id": "TKT-0001",
    "title": "test",
    "severity": "High",
    "assignee": "Alex Kim",
    "trace_id": "trace-1",
    "status": "open",
}

RUNBOOK_CONTENT = (
    "# Runbook: Database connection pool exhausted\n"
    "Escalate to: Database on-call engineer; on-call lead if the pool stays saturated.\n"
    "Safe actions: Restart a single api service instance.\n"
)

MOCK_TOOLS = {
    "search_runbooks": lambda **kwargs: [
        {"runbook_id": "db-connection-pool", "title": "DB pool", "score": 3,
         "content": RUNBOOK_CONTENT}
    ],
    "get_oncall_roster": lambda **kwargs: ROSTER,
    "create_ticket": lambda **kwargs: {**TICKET, **kwargs.get("ticket_data", {})},
    "page_oncall": lambda **kwargs: {"status": "paged"},
}


def _audit_path():
    fd, path = tempfile.mkstemp(suffix=".jsonl")
    import os
    os.close(fd)
    return path


def _build_pipeline(chat_responses, forced_responses, audit_path):
    """Build a Pipeline with a stub LLM and mocked HTTP-based tools."""
    import app.mock_env as mock_env_mod

    client_llm = _make_client(chat_responses, forced_responses)
    env = mock_env_mod.MockEnv(db_path=":memory:")
    registry = build_default_registry(AuditLogger(audit_path))
    # Replace HTTP-backed tools with in-memory mocks.
    for name, func in MOCK_TOOLS.items():
        entry = registry._entries.get(name)
        if entry is not None:
            entry.func = func

    pipeline = Pipeline.__new__(Pipeline)
    pipeline.llm = client_llm
    pipeline.env = env
    pipeline.registry = registry
    pipeline.classifier = ClassifierAgent(client_llm)
    pipeline.diagnosis = DiagnosisAgent(client_llm, registry=registry)
    pipeline.ticket_creator = TicketCreatorAgent(
        client_llm, registry=registry,
        default_lead=env.roster.get("default_on_call_lead"),
    )
    return pipeline


def _cleanup(audit_path):
    Path(audit_path).unlink(missing_ok=True)


def _classification_response():
    return _FakeResponse(
        tool_calls=[_tool_call("tc-class", "submit_classification", {
            "severity": "High",
            "blast_radius": "api service",
            "confidence": 0.9,
            "reasoning": "Too many DB connections after a deploy.",
        })],
        total_tokens=50
    )


def _diagnosis_response():
    return _FakeResponse(
        tool_calls=[_tool_call("tc-diag", "submit_diagnosis", {
            "root_cause_category": "connection_leak_after_deploy",
            "summary": "Connection pool exhausted after deploy v1.4.2.",
            "confidence": 0.85,
            "evidence": ["pool at 93%", "connection leak suspected"],
            "runbook_id": "db-connection-pool",
            "proposed_actions": [],
        })],
        total_tokens=50
    )


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #

def test_pipeline_returns_ticket_and_trace_id():
    """End-to-end: valid alert -> ticket with trace_id and runbook citation."""
    audit_path = _audit_path()
    pipeline = _build_pipeline(
        [],  # no regular chat calls needed
        [_classification_response(), _diagnosis_response()], audit_path
    )
    try:
        result = pipeline.run(
            {"service": "api", "message": "too many connections", "db_connections_pct": 93},
            scenario_id="EVAL-001",
        )

        assert "ticket" in result
        assert "trace_id" in result
        assert result["ticket"]["ticket_id"]
        assert result["ticket"]["trace_id"] == result["trace_id"]
        assert result["ticket"]["severity"] == "High"
        # Diagnosis attached and runbook cited.
        assert result["ticket"]["diagnosis"]["runbook_id"] == "db-connection-pool"
        assert result["ticket"]["diagnosis"]["root_cause_category"] == "connection_leak_after_deploy"
    finally:
        _cleanup(audit_path)


def test_pipeline_classifier_escalation():
    """Classifier output fails validation twice -> escalated ticket."""
    audit_path = _audit_path()
    invalid = _FakeResponse(content="not valid json")
    pipeline = _build_pipeline(
        [],
        [invalid, invalid], audit_path
    )
    try:
        result = pipeline.run(
            {"service": "api", "message": "too many connections"},
            scenario_id="EVAL-001",
        )

        assert result["ticket"]["status"] == "escalated"
        assert result["trace_id"]
    finally:
        _cleanup(audit_path)


def test_pipeline_diagnosis_escalation():
    """Diagnosis output fails validation twice -> escalated ticket."""
    audit_path = _audit_path()
    invalid = _FakeResponse(content="not valid diagnosis")
    pipeline = _build_pipeline(
        [],
        [_classification_response(), invalid, invalid], audit_path
    )
    try:
        result = pipeline.run(
            {"service": "api", "message": "too many connections", "db_connections_pct": 93},
            scenario_id="EVAL-001",
        )

        assert result["ticket"]["status"] == "escalated"
        assert result["trace_id"]
    finally:
        _cleanup(audit_path)
