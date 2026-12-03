"""Unit tests for the LLM layer (app/llm.py).

Uses a stub completion function -- no network calls to Nvidia NIM.

Covers:
- fault injection (first N calls return HTTP 429) then fallback success
- token budget enforcement
- escalation when both primary and fallback fail
"""

from __future__ import annotations

import json
from unittest.mock import patch

import httpx
import pytest
from openai import APIStatusError

from app.llm import LLMClient, LLMCall, LLMEscalation, TokenBudgetExceeded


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


class _FakeFunction:
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments


class _FakeChoice:
    def __init__(self, message):
        self.message = message


class _FakeUsage:
    def __init__(self, prompt, completion, total):
        self.prompt_tokens = prompt
        self.completion_tokens = completion
        self.total_tokens = total


class _FakeResponse:
    def __init__(self, content=None, tool_calls=None, model="stub-model",
                 prompt_tokens=10, completion_tokens=10, total_tokens=20):
        message = _FakeMessage(content=content, tool_calls=tool_calls)
        self.choices = [_FakeChoice(message)]
        self.model = model
        self.usage = _FakeUsage(prompt_tokens, completion_tokens, total_tokens)


def _tool_call(call_id, name, arguments):
    return _FakeToolCall(call_id, name, json.dumps(arguments))


# --------------------------------------------------------------------------- #
# Stub completions
# --------------------------------------------------------------------------- #

def _stub_complete(**kwargs):
    """A stub completion returning a fixed valid response."""
    return _FakeResponse(
        content=json.dumps({"ok": True}),
        model=kwargs.get("model", "stub"),
    )


def _failing_stub(**kwargs):
    """A stub that always raises a retryable rate-limit error."""
    response = httpx.Response(
        429,
        request=httpx.Request("POST", "https://api.nvidia.com/v1/chat/completions"),
    )
    raise APIStatusError("rate limited", response=response, body=None)


# --------------------------------------------------------------------------- #
# Tests
# --------------------------------------------------------------------------- #

def test_429_then_fallback_succeeds(monkeypatch):
    """FAULT_INJECT_LLM_429=2: first 2 calls get 429, fallback succeeds."""
    monkeypatch.setenv("FAULT_INJECT_LLM_429", "2")
    # Fresh client reads the env var at init.
    client = LLMClient(complete_fn=_stub_complete)
    # Primary model (2 attempts both 429) -> fallback model succeeds.
    result = client.chat(
        trace_id="trace-429",
        messages=[{"role": "user", "content": "hello"}],
    )
    assert result.content == '{"ok": true}'
    # Fault injection is now per-trace
    assert client._fault_inject_remaining.get("trace-429") == 0


def test_token_budget_enforced():
    """Tokens accumulate per trace and TokenBudgetExceeded is raised."""
    client = LLMClient(complete_fn=_stub_complete, config_path="config.yaml")
    # Override the budget to something tiny.
    client.budget = 5
    # First call uses 20 tokens (stub default) -> already over budget after add.
    with pytest.raises(TokenBudgetExceeded):
        client.chat(
            trace_id="trace-budget",
            messages=[{"role": "user", "content": "hello"}],
        )


def test_both_models_fail_escalates(monkeypatch):
    """Primary + fallback both fail -> LLMEscalation raised."""
    monkeypatch.setenv("FAULT_INJECT_LLM_429", "0")
    client = LLMClient(complete_fn=_failing_stub)
    with pytest.raises(LLMEscalation):
        client.chat(
            trace_id="trace-esc",
            messages=[{"role": "user", "content": "hello"}],
        )


def test_tokens_tracked_per_incident():
    """Token usage is tracked per trace_id."""
    client = LLMClient(complete_fn=_stub_complete)
    client.chat(trace_id="trace-a", messages=[{"role": "user", "content": "x"}])
    client.chat(trace_id="trace-a", messages=[{"role": "user", "content": "y"}])
    client.chat(trace_id="trace-b", messages=[{"role": "user", "content": "z"}])
    assert client.tokens_used("trace-a") == 40  # 2 calls * 20 tokens
    assert client.tokens_used("trace-b") == 20


def test_model_ids_come_from_config():
    """Model IDs are read from config.yaml, never hard-coded."""
    client = LLMClient()
    assert client.model_for("primary") == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    assert client.model_for("fallback") == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert client.model_for("classifier") == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert client.model_for("diagnosis") == "nvidia/nemotron-3.5-super-vl-120b-a12b"
    assert client.model_for("ticket_summary") == "nvidia/nemotron-3.5-lightning-30b-a3b"
    assert client.model_for("report") == "nvidia/nemotron-3.5-lightning-30b-a3b"
