"""Read-only roster tool: get_oncall_roster.

Calls the mock roster API through HTTPX. Read-only: only issues GET requests.
"""

from __future__ import annotations

from typing import Any

import httpx

from .client import new_client


def get_oncall_roster(
    scenario_id: str | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Fetch the on-call roster, optionally overridden per scenario."""
    if client is None:
        client = new_client()
    params: dict[str, Any] = {}
    if scenario_id:
        params["scenario_id"] = scenario_id
    resp = client.get("/roster", params=params)
    resp.raise_for_status()
    return resp.json()
