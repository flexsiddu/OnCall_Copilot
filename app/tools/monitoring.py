"""Read-only monitoring tools: get_logs, get_metrics, get_recent_deploys.

These call the mock monitoring API through HTTPX. They are read-only: they
only issue GET requests and are incapable of writing.
"""

from __future__ import annotations

from typing import Any

import httpx

from .client import new_client


def get_logs(scenario_id: str, client: httpx.Client | None = None) -> list[dict[str, Any]]:
    """Fetch log lines for a scenario from the mock monitoring API."""
    if client is None:
        client = new_client()
    resp = client.get(f"/monitoring/scenarios/{scenario_id}/logs")
    resp.raise_for_status()
    return resp.json()


def get_metrics(scenario_id: str, client: httpx.Client | None = None) -> list[dict[str, Any]]:
    """Fetch metric samples for a scenario from the mock monitoring API."""
    if client is None:
        client = new_client()
    resp = client.get(f"/monitoring/scenarios/{scenario_id}/metrics")
    resp.raise_for_status()
    return resp.json()


def get_recent_deploys(scenario_id: str, client: httpx.Client | None = None) -> list[dict[str, Any]]:
    """Fetch recent deploy history for a scenario from the mock monitoring API."""
    if client is None:
        client = new_client()
    resp = client.get(f"/monitoring/scenarios/{scenario_id}/deploys")
    resp.raise_for_status()
    return resp.json()
