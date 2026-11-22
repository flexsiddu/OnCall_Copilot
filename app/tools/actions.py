"""Action tools: propose_action (Diagnosis Agent) and execute_action (Approval Gate only).

propose_action creates a remediation proposal (write, proposal only). It is
callable only by the Diagnosis Agent through the registry.

execute_action changes a system state and is registered with no agent, so it
cannot be called through the registry by anyone. Only the Approval Gate
(system code) calls it directly.
"""

from __future__ import annotations

from typing import Any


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
) -> dict[str, Any]:
    """Execute a remediation action (Approval Gate system code only).

    This function is NOT registered with any agent and must never be called
    through :class:`ToolRegistry`. It is invoked directly by the Approval
    Gate after approval. In this phase it records the execution against the
    mock environment state.
    """
    return {
        "action_type": action_type,
        "target": target,
        "runbook_id": runbook_id,
        "status": "executed",
    }
