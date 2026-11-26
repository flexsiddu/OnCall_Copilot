"""Action tools: propose_action (Diagnosis Agent) and execute_action (Approval Gate only).

propose_action creates a remediation proposal (write, proposal only). It is
callable only by the Diagnosis Agent through the registry.

execute_action changes a system state and is registered with no agent, so it
cannot be called through the registry by anyone. Only the Approval Gate
(system code) calls it directly.
"""

from __future__ import annotations

from typing import Any

import httpx

from .client import new_client


def _record_in_env(env, action_type: str, target: str, runbook_id: str | None) -> dict[str, Any]:
    """Record an execution directly against an in-process mock environment."""
    system_state = getattr(env, "system_state", None)
    if system_state is not None:
        return system_state.record(action_type, target, runbook_id)
    raise RuntimeError("mock environment has no system state to execute against")


def propose_action(
    action_type: str,
    target: str,
    runbook_id: str,
    risk_note: str = "",
) -> dict[str, Any]:
    """Propose a remediation action (Diagnosis Agent only).

    Returns the action proposal with status ``pending``. The Approval Gate
    persists and decides on it in Phase 4.
    """
    return {
        "action_type": action_type,
        "target": target,
        "runbook_id": runbook_id,
        "risk_note": risk_note,
        "status": "pending",
    }


def execute_action(
    action_type: str,
    target: str,
    runbook_id: str | None = None,
    client: httpx.Client | None = None,
    env: Any = None,
) -> dict[str, Any]:
    """Execute a remediation action (Approval Gate system code only).

    This function is NOT registered with any agent and must never be called
    through :class:`ToolRegistry`. It is invoked directly by the Approval
    Gate after approval and records the execution against the mock
    environment state (e.g. marking a service restarted).

    When *env* (an in-process :class:`app.mock_env.MockEnv`) is given, the
    execution is recorded directly against its system state -- this avoids
    opening a network port and is what tests use. Otherwise an HTTP call is
    made to the mock environment's ``/mock/system/execute`` endpoint.
    """
    if env is not None:
        return _record_in_env(env, action_type, target, runbook_id)
    if client is None:
        client = new_client()
    resp = client.post(
        "/mock/system/execute",
        json={"action_type": action_type, "target": target, "runbook_id": runbook_id},
    )
    resp.raise_for_status()
    return resp.json()
