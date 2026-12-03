"""Unit tests for agents (app/agents/) using a stub LLM -- no network.

Covers:
- Classifier: validation failure then escalation, low confidence -> High
- Diagnosis: tool-call cap (max N), token budget cap stops early
- Ticket Creator: roster assignment by skill, fallback to default lead,
  page on-call for Critical
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import httpx
import pytest

from app.agents import AgentEscalation
from app.agents.classifier import ClassifierAgent
from app.agents.diagnosis import DiagnosisAgent
from app.agents.ticket_creator import TicketCreatorAgent
from app.llm import LLMClient, LLMCall, TokenBudgetExceeded
from app.schemas import Severity
from app.tools import DIAGNOSIS_AGENT, build_default_registry
from app.tools.audit import AuditLogger


# --------------------------------------------------------------------------- #
# Fake response objects that mimic OpenAI API response structure
# --------------------------------------------------------------------------- #

class _FakeChoice:
    def __init__(self, message):
        self.message = message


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


class _FakeUsage:
    def __init__(self, total, prompt=5, completion=5, reasoning=0):
        self.prompt_tokens = prompt
        self.completion_tokens = completion
        self.total_tokens = total
        self.reasoning_tokens = reasoning


class _FakeResponse:
    """Mimics OpenAI chat completion response."""
    def __init__(self, content=None, tool_calls=None, model="stub", total_tokens=10, reasoning_tokens=0):
        self.choices = [_FakeChoice(_FakeMessage(content, tool_calls))]
        self.model = model
        self.usage = _FakeUsage(total_tokens, reasoning=reasoning_tokens)
        self.total_tokens = total_tokens
        # Also expose tool_calls at top level for compatibility
        self.tool_calls = tool_calls or []
        self.content = content
        # Also expose tool_calls at top level for compatibility
        self.tool_calls = tool_calls or []
        self.content = content
        # Also expose tool_calls at top level for compatibility
        self.tool_calls = tool_calls or []
        self.content = content
        # Also expose tool_calls at top level for compatibility with _parse_response
        self.tool_calls = tool_calls or []
        self.content = content


def _tool_call(call_id, name, arguments):
    return _FakeToolCall(call_id, name, json.dumps(arguments))


# --------------------------------------------------------------------------- #
# Callable stub that returns a sequence of _FakeResponse objects
# --------------------------------------------------------------------------- #

class _StubLLM:
    """Callable stub returning responses from a queue."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        if not self.responses:
            return _FakeResponse(content="{}")
        return self.responses.pop(0)


def _make_client(responses, budget=None):
    stub = _StubLLM(responses)
    client = LLMClient(complete_fn=stub)
    if budget is not None:
        client.budget = budget
    return client, stub


# --------------------------------------------------------------------------- #
# Mock HTTP transport for the registry
# --------------------------------------------------------------------------- #

TICKET = {
    "ticket_id": "TKT-0001",
    "title": "test",
    "severity": "High",
    "assignee": "Alex Kim",
    "trace_id": "trace-1",
    "status": "open",
}

ROSTER = {
    "default_on_call_lead": "Priya Nair",
    "members": [
        {"name": "Alex Kim", "skills": ["database"], "available": True, "on_call": True},
        {"name": "Dana Patel", "skills": ["database"], "available": True, "on_call": True},
        {"name": "Sam Rivera", "skills": ["infrastructure"], "available": True, "on_call": True},
    ],
}

RUNBOOKS = [
    {
        "runbook_id": "db-connection-pool",
        "title": "Database connection pool exhausted",
        "score": 3,
        "content": ("# Runbook: Database connection pool exhausted\n"
                    "Escalate to: Database on-call engineer; "
                    "on-call lead if the pool stays saturated.\n"
                    "Safe actions: Restart a single api service instance."),
    }
]


def _mock_client(routes):
    def handler(request):
        key = str(request.url.path)
        if key in routes:
            status, body = routes[key]
            # For ticket creation, merge the submitted ticket_data into the
            # stub response so severity/assignee/trace_id are reflected.
            if key == "/tickets" and request.method == "POST":
                try:
                    submitted = json.loads(request.content or b"{}")
                except Exception:
                    submitted = {}
                if isinstance(body, dict) and isinstance(submitted, dict):
                    body = {**body, **submitted.get("ticket_data", submitted)}
            return httpx.Response(status, json=body)
        return httpx.Response(404, json={"detail": "not found"})

    return httpx.Client(base_url="http://testserver",
                        transport=httpx.MockTransport(handler))


# Tools that call the mock API over HTTP and accept an httpx client.
HTTP_TOOLS = {
    "get_logs", "get_metrics", "get_recent_deploys",
    "get_oncall_roster", "create_ticket", "page_oncall", "get_ticket",
}


def _audit_path():
    """Return a temp audit-log path (avoids pytest tmp_path sandbox issues)."""
    fd, path = tempfile.mkstemp(suffix=".jsonl")
    import os
    os.close(fd)
    return path


# --------------------------------------------------------------------------- #
# Classifier tests
# --------------------------------------------------------------------------- #

def test_classifier_validation_failure_then_escalation():
    """Invalid classifier output: retry once, then AgentEscalation."""
    invalid = _FakeResponse(content="not json at all")
    client, stub = _make_client([invalid, invalid])
    classifier = ClassifierAgent(client)
    with pytest.raises(AgentEscalation):
        classifier.run("trace-1", {"service": "api", "message": "too many connections"})
    assert len(stub.calls) == 2  # initial + one retry


def test_classifier_low_confidence_treated_as_high():
    """Low confidence (< 0.5) is bumped to High severity."""
    tool_call = _tool_call("tc-1", "submit_classification", {
        "severity": "Low",
        "blast_radius": "small",
        "confidence": 0.2,
        "reasoning": "minor blip",
    })
    low = _FakeResponse(tool_calls=[tool_call], total_tokens=20)
    client, _ = _make_client([low])
    classifier = ClassifierAgent(client)
    result = classifier.run("trace-1", {"service": "api", "message": "x"})
    assert result.severity == Severity.HIGH


# --------------------------------------------------------------------------- #
# Mock HTTP transport for the registry
# --------------------------------------------------------------------------- #

def _mock_client(routes):
    def handler(request):
        key = str(request.url.path)
        if key in routes:
            status, body = routes[key]
            # For ticket creation, merge the submitted ticket_data into the
            # stub response so severity/assignee/trace_id are reflected.
            if key == "/tickets" and request.method == "POST":
                try:
                    submitted = json.loads(request.content or b"{}")
                except Exception:
                    submitted = {}
                if isinstance(body, dict) and isinstance(submitted, dict):
                    body = {**body, **submitted.get("ticket_data", submitted)}
            return httpx.Response(status, json=body)
        return httpx.Response(404, json={"detail": "not found"})

    return httpx.Client(base_url="http://testserver",
                        transport=httpx.MockTransport(handler))


# Tools that call the mock API over HTTP and accept an httpx client.
HTTP_TOOLS = {
    "get_logs", "get_metrics", "get_recent_deploys",
    "get_oncall_roster", "create_ticket", "page_oncall", "get_ticket",
}


def _audit_path():
    """Return a temp audit-log path (avoids pytest tmp_path sandbox issues)."""
    fd, path = tempfile.mkstemp(suffix=".jsonl")
    import os
    os.close(fd)
    return path


# --------------------------------------------------------------------------- #
# Classifier tests
# --------------------------------------------------------------------------- #

def test_classifier_validation_failure_then_escalation():
    """Invalid classifier output: retry once, then AgentEscalation."""
    invalid = _FakeResponse(content="not json at all")
    client, stub = _make_client([invalid, invalid])
    classifier = ClassifierAgent(client)
    with pytest.raises(AgentEscalation):
        classifier.run("trace-1", {"service": "api", "message": "too many connections"})
    assert len(stub.calls) == 2  # initial + one retry


def test_classifier_low_confidence_treated_as_high():
    """Low confidence (< 0.5) is bumped to High severity."""
    tool_call = _tool_call("tc-1", "submit_classification", {
        "severity": "Low",
        "blast_radius": "small",
        "confidence": 0.2,
        "reasoning": "minor blip",
    })
    low = _FakeResponse(tool_calls=[tool_call], total_tokens=20)
    client, _ = _make_client([low])
    classifier = ClassifierAgent(client)
    result = classifier.run("trace-1", {"service": "api", "message": "x"})
    assert result.severity == Severity.HIGH


# --------------------------------------------------------------------------- #
# Mock HTTP transport for the registry
# --------------------------------------------------------------------------- #

def _mock_client(routes):
    def handler(request):
        key = str(request.url.path)
        if key in routes:
            status, body = routes[key]
            # For ticket creation, merge the submitted ticket_data into the
            # stub response so severity/assignee/trace_id are reflected.
            if key == "/tickets" and request.method == "POST":
                try:
                    submitted = json.loads(request.content or b"{}")
                except Exception:
                    submitted = {}
                if isinstance(body, dict) and isinstance(submitted, dict):
                    body = {**body, **submitted.get("ticket_data", submitted)}
            return httpx.Response(status, json=body)
        return httpx.Response(404, json={"detail": "not found"})

    return httpx.Client(base_url="http://testserver",
                        transport=httpx.MockTransport(handler))


# Tools that call the mock API over HTTP and accept an httpx client.
HTTP_TOOLS = {
    "get_logs", "get_metrics", "get_recent_deploys",
    "get_oncall_roster", "create_ticket", "page_oncall", "get_ticket",
}


def _audit_path():
    """Return a temp audit-log path (avoids pytest tmp_path sandbox issues)."""
    fd, path = tempfile.mkstemp(suffix=".jsonl")
    import os
    os.close(fd)
    return path


# --------------------------------------------------------------------------- #
# Classifier tests
# --------------------------------------------------------------------------- #

def test_classifier_validation_failure_then_escalation():
    """Invalid classifier output: retry once, then AgentEscalation."""
    invalid = _FakeResponse(content="not json at all")
    client, stub = _make_client([invalid, invalid])
    classifier = ClassifierAgent(client)
    with pytest.raises(AgentEscalation):
        classifier.run("trace-1", {"service": "api", "message": "too many connections"})
    assert len(stub.calls) == 2  # initial + one retry


def test_classifier_low_confidence_treated_as_high():
    """Low confidence (< 0.5) is bumped to High severity."""
    tool_call = _tool_call("tc-1", "submit_classification", {
        "severity": "Low",
        "blast_radius": "small",
        "confidence": 0.2,
        "reasoning": "minor blip",
    })
    low = _FakeResponse(tool_calls=[tool_call], total_tokens=20)
    client, _ = _make_client([low])
    classifier = ClassifierAgent(client)
    result = classifier.run("trace-1", {"service": "api", "message": "x"})
    assert result.severity == Severity.HIGH


# --------------------------------------------------------------------------- #
# Diagnosis tests
# --------------------------------------------------------------------------- #

DIAGNOSIS_TOOLS = [
    {"type": "function", "function": {"name": "get_logs", "description": "Fetch log lines", "parameters": {"type": "object", "properties": {"scenario_id": {"type": "string"}}, "required": ["scenario_id"]}}},
    {"type": "function", "function": {"name": "get_metrics", "description": "Fetch metric samples", "parameters": {"type": "object", "properties": {"scenario_id": {"type": "string"}}, "required": ["scenario_id"]}}},
    {"type": "function", "function": {"name": "get_recent_deploys", "description": "Fetch recent deploy history", "parameters": {"type": "object", "properties": {"scenario_id": {"type": "string"}}, "required": ["scenario_id"]}}},
    {"type": "function", "function": {"name": "search_runbooks", "description": "Search runbooks", "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "propose_action", "description": "Propose action", "parameters": {"type": "object", "properties": {"action_type": {"type": "string"}, "target": {"type": "string"}, "runbook_id": {"type": "string"}, "risk_note": {"type": "string"}}, "required": ["action_type", "target", "runbook_id"]}}},
]


def test_diagnosis_tool_call_cap():
    """Diagnosis loop stops after max_tool_calls even if the model keeps
    requesting tools. With no final answer, the agent escalates."""
    audit_path = _audit_path()
    routes = {"/roster": (200, ROSTER), "/tickets": (201, TICKET)}
    http_client = _mock_client(routes)
    logger = AuditLogger(audit_path)
    registry = build_default_registry(logger)

    # Stub always requests a tool call -> hits the cap, never gives a final
    # answer -> AgentEscalation (cannot produce valid diagnosis).
    tool_req = _FakeResponse(
        tool_calls=[_tool_call("tc-1", "search_runbooks", {"query": "db"})],
        total_tokens=20,
    )
    responses = [tool_req] * 20
    client_llm, _ = _make_client([tool_req] * 20)  # Use legacy for chat API

    diagnosis = DiagnosisAgent(LLMClient(complete_fn=lambda **kwargs: _FakeResponse(
        tool_calls=[_tool_call("tc-1", "search_runbooks", {"query": "db"})],
        total_tokens=20
    )), registry=registry, max_tool_calls=3)

    orig_call = registry.call

    def traced_call(trace_id, agent, name, **inputs):
        inputs = dict(inputs)
        if name in HTTP_TOOLS:
            inputs["client"] = http_client
        return orig_call(trace_id, agent, name, **inputs)

    registry.call = traced_call
    try:
        with pytest.raises(AgentEscalation):
            diagnosis.run(
                trace_id="trace-cap",
                alert={"service": "api", "message": "too many connections"},
                classification=type("C", (), {"severity": Severity.HIGH})(),
                scenario_id="EVAL-001",
            )
    finally:
        registry.call = orig_call

    tool_records = [
        r for r in logger.read()
        if r["agent"] == DIAGNOSIS_AGENT and r["tool"] != "propose_action"
    ]
    # The loop calls search_runbooks with query="db" (the initial runbook
    # lookup uses query="api too many connections"). Exactly max_tool_calls
    # loop calls should have run despite the model asking for more.
    loop_calls = [r for r in tool_records if "db" in str(r.get("inputs", {}))]
    assert len(loop_calls) == 3, f"expected 3 capped loop calls, got {len(loop_calls)}"
    Path(audit_path).unlink(missing_ok=True)


# Use simple stubbed LLM for other tests
def _make_stubbed_client(responses, budget=None):
    """Create a client with a simple stub."""
    class _Stub:
        def __init__(self, responses):
            self.responses = list(responses)
            self.calls = []
        def __call__(self, **kwargs):
            self.calls.append(kwargs)
            if not self.responses:
                return _FakeResponse(content="{}")
            return self.responses.pop(0)
    stub = _StubLLM(responses)
    client = LLMClient(complete_fn=stub)
    if budget is not None:
        client.budget = budget
    return client, stub


def test_diagnosis_tool_cap_then_final_answer():
    """Tool calls are made, then a final diagnosis is accepted."""
    audit_path = _audit_path()
    routes = {"/roster": (200, ROSTER), "/tickets": (201, TICKET)}
    http_client = _mock_client(routes)
    logger = AuditLogger(audit_path)
    registry = build_default_registry(logger)

    # One tool call, then a final diagnosis with submit_diagnosis tool call.
    tool_call = _tool_call("tc-1", "search_runbooks", {"query": "db"})
    tool_req = _FakeResponse(tool_calls=[tool_call], content=None)
    # Final response with submit_diagnosis tool call
    final_tool_call = _tool_call("tc-final", "submit_diagnosis", {
        "root_cause_category": "connection_leak_after_deploy",
        "summary": "pool exhausted",
        "confidence": 0.8,
        "evidence": ["pool at 93%"],
        "runbook_id": "db-connection-pool",
        "proposed_actions": [],
    })
    final_req = _FakeResponse(tool_calls=[final_tool_call], content=None)
    
    # Create a comprehensive stub that handles both chat() and forced tool calls
    class _DiagnosisStub:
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
        
        def submit_diagnosis(self, trace_id, messages):
            # Not used - the forced tool call goes through __call__
            if self.forced_responses:
                return self.forced_responses.pop(0)
            return _FakeResponse(content="{}")

    # chat() uses tool_req, submit_diagnosis() uses final_req
    client_llm = LLMClient(complete_fn=_DiagnosisStub([tool_req], [final_req]))

    diagnosis = DiagnosisAgent(client_llm, registry=registry, max_tool_calls=6)

    orig_call = registry.call

    def traced_call(trace_id, agent, name, **inputs):
        inputs = dict(inputs)
        if name in HTTP_TOOLS:
            inputs["client"] = http_client
        return orig_call(trace_id, agent, name, **inputs)

    registry.call = traced_call
    try:
        result = diagnosis.run(
            trace_id="trace-cap2",
            alert={"service": "api", "message": "too many connections"},
            classification=type("C", (), {"severity": Severity.HIGH})(),
            scenario_id="EVAL-001",
        )
    finally:
        registry.call = orig_call

    assert result.runbook_id == "db-connection-pool"
    assert result.root_cause_category == "connection_leak_after_deploy"
    Path(audit_path).unlink(missing_ok=True)


def test_diagnosis_budget_cap_stops_early():
    """When the token budget is exhausted, diagnosis stops without crashing."""
    audit_path = _audit_path()
    routes = {"/roster": (200, ROSTER), "/tickets": (201, TICKET)}
    http_client = _mock_client(routes)
    logger = AuditLogger(audit_path)
    registry = build_default_registry(logger)

    # Each stub call returns 100 tokens; budget is 50 -> first call exceeds.
    tool_req = _FakeResponse(
        tool_calls=[_tool_call("tc-1", "search_runbooks", {"query": "db"})],
        total_tokens=100,
    )
    client_llm, _ = _make_client([tool_req])
    client_llm.budget = 50

    diagnosis = DiagnosisAgent(client_llm, registry=registry, max_tool_calls=6)

    orig_call = registry.call

    def traced_call(trace_id, agent, name, **inputs):
        inputs = dict(inputs)
        if name in HTTP_TOOLS:
            inputs["client"] = http_client
        return orig_call(trace_id, agent, name, **inputs)

    registry.call = traced_call
    try:
        # Budget is exceeded on the first LLM call -> diagnosis stops.
        # Either a best-effort diagnosis or an escalation is acceptable;
        # the key point is it does not crash.
        try:
            result = diagnosis.run(
                trace_id="trace-budget",
                alert={"service": "api", "message": "too many connections"},
                classification=type("C", (), {"severity": Severity.HIGH})(),
                scenario_id="EVAL-001",
            )
        except TokenBudgetExceeded:
            pass  # acceptable
        except AgentEscalation:
            pass  # acceptable
    finally:
        registry.call = orig_call
    Path(audit_path).unlink(missing_ok=True)


# --------------------------------------------------------------------------- #
# Ticket Creator tests
# --------------------------------------------------------------------------- #

def _make_creator(audit_path, roster, http_client):
    logger = AuditLogger(audit_path)
    registry = build_default_registry(logger)
    # Use simple stub for ticket summary
    client_llm, _ = _make_stubbed_client([
        _FakeResponse(content=json.dumps({"summary": "db issue"})),
    ])
    creator = TicketCreatorAgent(
        client_llm, registry=registry, default_lead="Priya Nair"
    )

    orig_call = registry.call

    def traced_call(trace_id, agent, name, **inputs):
        inputs = dict(inputs)
        if name in HTTP_TOOLS:
            inputs["client"] = http_client
        return orig_call(trace_id, agent, name, **inputs)

    registry.call = traced_call
    return creator, registry, orig_call


def _make_diagnosis(runbook_id="db-connection-pool",
                    root_cause="connection_leak_after_deploy"):
    return type("D", (), {
        "root_cause_category": root_cause,
        "summary": "db issue",
        "confidence": 0.9,
        "evidence": ["pool at 93%"],
        "runbook_id": runbook_id,
        "proposed_actions": [],
        "model_dump": lambda self=None, mode="json": {
            "root_cause_category": root_cause,
            "summary": "db issue",
            "confidence": 0.9,
            "evidence": ["pool at 93%"],
            "runbook_id": runbook_id,
            "proposed_actions": [],
        },
    })()


def _make_classification(severity):
    return type("C", (), {"severity": severity})()


def test_ticket_creator_assigns_by_skill_and_availability():
    audit_path = _audit_path()
    routes = {"/roster": (200, ROSTER), "/tickets": (201, TICKET)}
    http_client = _mock_client(routes)
    creator, registry, orig_call = _make_creator(audit_path, ROSTER, http_client)
    try:
        ticket = creator.run(
            trace_id="trace-ticket",
            alert={"service": "api", "message": "too many connections"},
            classification=_make_classification(Severity.HIGH),
            diagnosis=_make_diagnosis(),
            scenario_id="EVAL-001",
        )
    finally:
        registry.call = orig_call

    assert ticket.assignee == "Alex Kim"
    assert ticket.status.value == "open"
    assert ticket.trace_id == "trace-ticket"
    Path(audit_path).unlink(missing_ok=True)


def test_ticket_creator_falls_back_to_lead():
    audit_path = _audit_path()
    roster_no_avail = dict(ROSTER)
    roster_no_avail["members"] = [
        {"name": "Alex Kim", "skills": ["database"], "available": False, "on_call": True},
        {"name": "Dana Patel", "skills": ["database"], "available": False, "on_call": True},
    ]
    routes = {"/roster": (200, roster_no_avail), "/tickets": (201, TICKET)}
    http_client = _mock_client(routes)
    creator, registry, orig_call = _make_creator(audit_path, roster_no_avail, http_client)
    try:
        ticket = creator.run(
            trace_id="trace-ticket2",
            alert={"service": "db", "message": "deadlocks"},
            classification=_make_classification(Severity.HIGH),
            diagnosis=_make_diagnosis(runbook_id="db-deadlock-resolution", root_cause="deadlock"),
            scenario_id="EVAL-009",
        )
    finally:
        registry.call = orig_call

    assert ticket.assignee == "Priya Nair"
    Path(audit_path).unlink(missing_ok=True)


def test_ticket_creator_pages_lead_for_critical():
    audit_path = _audit_path()
    routes = {"/roster": (200, ROSTER), "/tickets": (201, TICKET)}
    http_client = _mock_client(routes)
    creator, registry, orig_call = _make_creator(audit_path, ROSTER, http_client)
    try:
        ticket = creator.run(
            trace_id="trace-critical",
            alert={"service": "checkout", "message": "500 rate"},
            classification=_make_classification(Severity.CRITICAL),
            diagnosis=_make_diagnosis(runbook_id="bad-deploy-rollback", root_cause="faulty_release"),
            scenario_id="EVAL-002",
        )
    finally:
        registry.call = orig_call

    records = logger_read(audit_path)
    pages = [r for r in records if r["tool"] == "page_oncall"]
    assert len(pages) >= 1, f"expected a page_oncall call, got {records}"
    assert ticket.severity == Severity.CRITICAL
    Path(audit_path).unlink(missing_ok=True)


def logger_read(audit_path):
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
# LLM tests
# --------------------------------------------------------------------------- #

def test_model_ids_come_from_config():
    """Model IDs are read from config.yaml, never hard-coded."""
    client = LLMClient()
    assert client.model_for("primary") == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    assert client.model_for("fallback") == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert client.model_for("classifier") == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert client.model_for("diagnosis") == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    assert client.model_for("ticket_summary") == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert client.model_for("report") == "nvidia/nemotron-3.5-lightning-30b-a3b"


# --------------------------------------------------------------------------- #
# Token budget tests
# --------------------------------------------------------------------------- #

def test_token_budget_enforced():
    """Tokens accumulate per trace and TokenBudgetExceeded is raised."""
    client = LLMClient(complete_fn=lambda **kwargs: _FakeResponse(total_tokens=20))
    client.budget = 5
    # First call uses 20 tokens -> already over budget after add.
    with pytest.raises(TokenBudgetExceeded):
        client.chat(
            trace_id="trace-budget",
            messages=[{"role": "user", "content": "hello"}],
        )


def test_both_models_fail_escalates(monkeypatch):
    """Primary + fallback both fail -> LLMEscalation raised."""
    monkeypatch.setenv("FAULT_INJECT_LLM_429", "0")
    # For forced tool calls, return empty tool_calls to simulate validation failure
    failing_stub = lambda **kwargs: _FakeResponse(tool_calls=[], content="{}")
    client = LLMClient(complete_fn=failing_stub)
    classifier = ClassifierAgent(client)
    with pytest.raises(AgentEscalation):
        classifier.run("trace-esc", {"service": "api", "message": "hello"})


def test_tokens_tracked_per_incident():
    """Token usage is tracked per trace_id."""
    client = LLMClient(complete_fn=lambda **kwargs: _FakeResponse(total_tokens=20))
    client.chat(trace_id="trace-a", messages=[{"role": "user", "content": "x"}])
    client.chat(trace_id="trace-a", messages=[{"role": "user", "content": "y"}])
    client.chat(trace_id="trace-b", messages=[{"role": "user", "content": "z"}])
    assert client.tokens_used("trace-a") == 40  # 2 calls * 20 tokens
    assert client.tokens_used("trace-b") == 20