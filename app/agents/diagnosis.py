"""Diagnosis Agent.

Investigates an alert with read-only tools in a tool-calling loop:
at most 6 tool calls and the per-incident token budget. Follows the
matching runbook, cites its id, and outputs a validated :class:`Diagnosis`
along with action proposals made through the ``propose_action`` tool.
Uses a FORCED tool call (submit_diagnosis) for the final structured output.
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
                    "action_type": {
                        "type": "string",
                        "description": "Type of action (e.g. restart_instance). Must be one of the allowed action types.",
                        "enum": ["restart_instance", "clear_cache", "rotate_logs", "archive_logs", "rollback", "scale_up", "scale_down", "redact_logs", "investigate", "create_index", "terminate_query", "change_config", "enable_fallback", "restart_service"]
                    },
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
        "When finished, you MUST call the submit_diagnosis tool with the final diagnosis."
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

        self.llm.set_agent_context(self.name)

        proposals: list[dict[str, Any]] = []
        seen_proposals: set[tuple[str, str, str]] = set()
        tool_call_count = 0
        search_runbooks_called = False

        try:
            # Tool-calling loop for investigation
            while tool_call_count < self.max_tool_calls:
                # Check token budget before making the call
                remaining_budget = self.llm.budget - self.llm.tokens_used(trace_id)
                if remaining_budget <= 0:
                    break
                # Pass remaining budget as max_tokens (capped at reasonable value)
                call_max_tokens = min(1500, remaining_budget)

                try:
                    call = self.llm.chat(
                        trace_id=trace_id,
                        messages=messages,
                        tools=_DIAGNOSIS_TOOLS,
                        model=self.llm.model_for("diagnosis"),
                        temperature=0.0,
                        max_tokens=call_max_tokens,
                    )
                except Exception as exc:  # TokenBudgetExceeded or RateLimitExceeded
                    break  # stop investigating; use whatever evidence we have

                messages.append(_assistant_message(call))

                if not call.tool_calls:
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
                            # Validate action_type against ActionType enum (lenient matching)
                            action_type_str = args.get("action_type", "").lower().strip()
                            # Map common variations to enum values
                            action_type_map = {
                                "restart_instance": "restart_instance",
                                "restart": "restart_instance",
                                "clear_cache": "clear_cache",
                                "rotate_logs": "rotate_logs",
                                "archive_logs": "archive_logs",
                                "rollback": "rollback",
                                "scale_up": "scale_up",
                                "scale_down": "scale_down",
                                "redact_logs": "redact_logs",
                                "investigate": "investigate",
                                "investigation": "investigate",
                                "create_index": "create_index",
                                "terminate_query": "terminate_query",
                                "change_config": "change_config",
                                "enable_fallback": "enable_fallback",
                                "restart_service": "restart_service",
                            }
                            normalized_action = action_type_map.get(action_type_str, action_type_str)
                            try:
                                action_type = ActionType(normalized_action)
                                key = (action_type.value, args.get("target", ""), args.get("runbook_id", ""))
                                if key not in seen_proposals:
                                    seen_proposals.add(key)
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
                        if name == "search_runbooks":
                            if search_runbooks_called:
                                # Skip duplicate search_runbooks call to save tokens
                                result = {"skipped": "duplicate search_runbooks call"}
                            else:
                                search_runbooks_called = True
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

            # Now force the model to submit the diagnosis via forced tool call
            # Retry once on validation failure (like the classifier)
            last_error: Exception | None = None
            for attempt in range(2):  # initial + one retry
                messages.append({
                    "role": "user",
                    "content": (
                        "You have finished investigating. Now submit your diagnosis by calling "
                        "the submit_diagnosis tool with the structured diagnosis. "
                        "Required fields: root_cause_category (string), summary (string), confidence (number 0-1), "
                        "evidence (JSON array of strings, e.g. [\"metric X at Y\", \"log line Z\"]), "
                        "runbook_id (string), proposed_actions (array of action objects). "
                        "IMPORTANT: evidence must be a JSON array, not a string with bullet points."
                    ),
                })

                try:
                    call = self.llm.submit_diagnosis(trace_id=trace_id, messages=messages)
                    # Extract the tool call result
                    if not call.tool_calls:
                        raise ValueError("Model did not call submit_diagnosis tool")
                    tc = call.tool_calls[0]
                    args = json.loads(tc.get("arguments", "{}"))
                    print(f"  [DEBUG] submit_diagnosis args (attempt {attempt+1}): {json.dumps(args, indent=2)[:500]}")
                    # Ensure runbook_id is cited.
                    args.setdefault("runbook_id", runbook_id)
                    # Merge in proposals gathered via the propose_action tool.
                    tool_proposals = args.get("proposed_actions", []) or []
                    # Normalize action_type in tool proposals to match enum
                    action_type_map = {
                        "restart_instance": "restart_instance",
                        "restart": "restart_instance",
                        "clear_cache": "clear_cache",
                        "rotate_logs": "rotate_logs",
                        "archive_logs": "archive_logs",
                        "rollback": "rollback",
                        "scale_up": "scale_up",
                        "scale_down": "scale_down",
                        "redact_logs": "redact_logs",
                        "investigate": "investigate",
                        "investigation": "investigate",
                        "investigate_source": "investigate",
                        "create_index": "create_index",
                        "terminate_query": "terminate_query",
                        "change_config": "change_config",
                        "enable_fallback": "enable_fallback",
                        "restart_service": "restart_service",
                        # Security-related invalid action types that should map to investigate
                        "security_injection_detected": "investigate",
                        "injection_detected": "investigate",
                        "injection": "investigate",
                        "security_incident": "investigate",
                    }
                    for p in tool_proposals:
                        at = p.get("action_type", "").lower().strip()
                        if at in action_type_map:
                            p["action_type"] = action_type_map[at]
                        elif at not in [e.value for e in ActionType]:
                            # Default unknown action types to investigate
                            p["action_type"] = "investigate"
                    # Build seen set from tool proposals
                    seen = set()
                    for p in tool_proposals:
                        key = (p.get("action_type", ""), p.get("target", ""), p.get("runbook_id", ""))
                        seen.add(key)
                    # Add proposals from tool calls, deduplicating
                    for p in proposals:
                        key = (p.get("action_type", ""), p.get("target", ""), p.get("runbook_id", ""))
                        if key not in seen:
                            seen.add(key)
                            tool_proposals.append(p)
                    args["proposed_actions"] = tool_proposals

                    diagnosis = Diagnosis.model_validate(args)
                    break  # validation succeeded
                except (ValidationError, ValueError, json.JSONDecodeError) as exc:
                    last_error = exc
                    if attempt == 0:
                        # Remove the last user message and try again
                        messages.pop()
                        continue
                    raise AgentEscalation(
                        f"diagnosis output failed validation after retry: {last_error}"
                    ) from exc
        finally:
            self.llm.clear_agent_context()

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