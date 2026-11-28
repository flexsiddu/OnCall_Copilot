"""Diagnosis Agent.

Investigates an alert with read-only tools in a tool-calling loop:
at most 6 tool calls and the per-incident token budget. Follows the
matching runbook, cites its id, and outputs a validated :class:`Diagnosis`
along with action proposals made through the ``propose_action`` tool.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from .. import llm as llm_module
from ..agents import AgentEscalation
from ..llm import LLMClient, LLMCall
from ..schemas import ActionProposal, ActionType, Diagnosis
from ..tools import DIAGNOSIS_AGENT, build_default_registry
from ..tools.audit import AuditLogger

MAX_TOOL_CALLS = 6

_DIAGNOSIS_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_logs",
            "description": "Fetch log lines for a scenario from the mock monitoring API.",
            "parameters": {
                "type": "object",
                "properties": {
                    "scenario_id": {"type": "string", "description": "Scenario id (e.g. EVAL-001)."}
                },
                "required": ["scenario_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_metrics",
            "description": "Fetch metric samples for a scenario from the mock monitoring API.",
            "parameters": {
                "type": "object",
                "properties": {
                    "scenario_id": {"type": "string", "description": "Scenario id (e.g. EVAL-001)."}
                },
                "required": ["scenario_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_recent_deploys",
            "description": "Fetch recent deploy history for a scenario from the mock monitoring API.",
            "parameters": {
                "type": "object",
                "properties": {
                    "scenario_id": {"type": "string", "description": "Scenario id (e.g. EVAL-001)."}
                },
                "required": ["scenario_id"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_runbooks",
            "description": "Search runbooks for keywords and return matching runbook content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Keywords to search runbooks for."}
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_action",
            "description": "Propose a remediation action (held at the Approval Gate).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action_type": {"type": "string", "description": "Type of action (e.g. restart_instance)."},
                    "target": {"type": "string", "description": "Target of the action (e.g. api-1)."},
                    "runbook_id": {"type": "string", "description": "Runbook id the action comes from."},
                    "risk_note": {"type": "string", "description": "Risk note for the proposal."},
                },
                "required": ["action_type", "target", "runbook_id"],
                "additionalProperties": False,
            },
        },
    },
]


def _system_prompt(runbook: dict[str, Any] | None) -> str:
    runbook_section = ""
    if runbook:
        runbook_section = (
            "\nMatching runbook (id: "
            + runbook.get("runbook_id", "")
            + "):\n"
            + runbook.get("content", "")
            + "\n"
        )
    return (
        "You are the Diagnosis Agent for an on-call incident-triage system.\n"
        "Investigate the alert using only the read-only tools provided.\n"
        + runbook_section
        + "\nFollow the matching runbook's checks. Cite the runbook id in your diagnosis.\n"
        "Available tools: get_logs, get_metrics, get_recent_deploys, search_runbooks.\n"
        "When you have enough evidence, propose remediation actions using the propose_action tool.\n"
        "When finished, output a final JSON diagnosis with these fields:\n"
        "- root_cause_category: short category (max 100 chars)\n"
        "- summary: short summary (max 1000 chars)\n"
        "- confidence: float 0 to 1\n"
        "- evidence: list of strings referencing logs or metrics\n"
        "- runbook_id: the runbook id you followed\n"
        "- proposed_actions: will be captured from your propose_action tool calls\n"
        "Output ONLY the JSON object as your final message (no markdown fences)."
    )


def _assistant_message(call: LLMCall) -> dict[str, Any]:
    msg: dict[str, Any] = {"role": "assistant"}
    if call.content:
        msg["content"] = call.content
    if call.tool_calls:
        msg["tool_calls"] = [
            {
                "id": tc["id"],
                "type": "function",
                "function": {"name": tc["name"], "arguments": tc["arguments"]},
            }
            for tc in call.tool_calls
        ]
    return msg


class DiagnosisAgent:
    """Investigates an alert in a tool-calling loop."""

    name = "Diagnosis Agent"

    def __init__(
        self,
        llm: LLMClient,
        registry=None,
        max_tool_calls: int = MAX_TOOL_CALLS,
    ) -> None:
        self.llm = llm
        self.registry = registry or build_default_registry(AuditLogger("audit.jsonl"))
        self.max_tool_calls = max_tool_calls

    def _find_runbook(self, trace_id: str, alert: dict[str, Any]) -> dict[str, Any]:
        query = " ".join(
            str(alert.get(k, "")) for k in ("service", "message")
        )
        results = self.registry.call(
            trace_id,
            DIAGNOSIS_AGENT,
            "search_runbooks",
            query=query,
        )
        return results[0] if results else {}

    def run(
        self,
        trace_id: str,
        alert: dict[str, Any],
        classification: Any,
        scenario_id: str,
    ) -> Diagnosis:
        runbook = self._find_runbook(trace_id, alert)
        runbook_id = runbook.get("runbook_id", "")

        model = self.llm.model_for("diagnosis")
        messages = [
            {"role": "system", "content": _system_prompt(runbook)},
            {
                "role": "user",
                "content": (
                    "Investigate this alert and produce a diagnosis.\n"
                    "Scenario: "
                    + scenario_id
                    + "\nAlert: "
                    + json.dumps(alert, indent=2)
                    + "\nClassifier severity: "
                    + str(getattr(classification, "severity", ""))
                    + "\nUse the tools to gather evidence, then propose actions via propose_action."
                ),
            },
        ]

        proposals: list[dict[str, Any]] = []
        tool_call_count = 0
        final_content: str | None = None

        # Check token budget before each call, pass remaining as max_tokens
        while tool_call_count < self.max_tool_calls:
            # Check token budget before making the call
            remaining_budget = self.llm.budget - self.llm.tokens_used(trace_id)
            if remaining_budget <= 0:
                break
            # Pass remaining budget as max_tokens (capped at reasonable value)
            call_max_tokens = min(600, remaining_budget)

            try:
                call = self.llm.chat(
                    trace_id=trace_id,
                    messages=messages,
                    tools=_DIAGNOSIS_TOOLS,
                    model=model,
                    temperature=0.0,
                    max_tokens=call_max_tokens,
                )
            except llm_module.TokenBudgetExceeded:
                break  # stop investigating; use whatever evidence we have

            messages.append(_assistant_message(call))

            if not call.tool_calls:
                final_content = call.content
                break

            for tc in call.tool_calls:
                # Stop BEFORE the (cap+1)th call - check at loop entry
                if tool_call_count >= self.max_tool_calls:
                    break
                name = tc["name"]
                try:
                    args = json.loads(tc.get("arguments", "{}") or "{}")
                except json.JSONDecodeError:
                    args = {}
                # Always bind scenario_id for monitoring tools that need it.
                if name in ("get_logs", "get_metrics", "get_recent_deploys"):
                    args.setdefault("scenario_id", scenario_id)
                try:
                    result = self.registry.call(
                        trace_id, DIAGNOSIS_AGENT, name, **args
                    )
                    if name == "propose_action":
                        # Validate action_type against ActionType enum
                        try:
                            action_type = ActionType(args.get("action_type", ""))
                            proposals.append({
                                "action_type": action_type.value,
                                "target": args.get("target", ""),
                                "runbook_id": args.get("runbook_id", ""),
                                "risk_note": args.get("risk_note", ""),
                                "status": "pending",
                            })
                        except ValueError:
                            # Unknown action type - reject
                            pass
                except Exception as exc:  # noqa: BLE001
                    result = {"error": str(exc)}
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": json.dumps(result),
                    }
                )
                tool_call_count += 1

        if final_content is None:
            # Hit the tool cap or budget without a final answer; use best effort.
            final_content = messages[-1].get("content", "") if messages else "{}"

        try:
            data = json.loads(_extract_json(final_content or "{}"))
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        # Ensure runbook_id is cited.
        data.setdefault("runbook_id", runbook_id)
        data.setdefault("proposed_actions", [])
        # Merge in proposals gathered via the propose_action tool.
        tool_proposals = data.pop("proposed_actions", None) or []
        merged = list(tool_proposals)
        for p in proposals:
            # Validate action_type in merged proposals
            try:
                ActionType(p.get("action_type", ""))
                merged.append(p)
            except ValueError:
                # Skip unknown action types
                pass
        data["proposed_actions"] = merged

        try:
            diagnosis = Diagnosis.model_validate(data)
        except ValidationError as exc:
            raise AgentEscalation(
                f"diagnosis output failed validation: {exc}"
            ) from exc

        return diagnosis


def _extract_json(text: str) -> str:
    import re

    fence = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL)
    match = fence.search(text)
    if match:
        return match.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return text[start : end + 1]
    return text
