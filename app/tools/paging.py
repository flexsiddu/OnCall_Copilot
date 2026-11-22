"""Paging tool: page_oncall (write, notifies on-call lead only).

There is no dedicated paging endpoint in the mock environment, so a page is
represented as a ticket created through the existing POST /tickets API with a
"PAGE:" title prefix. This uses the mock ticketing API through HTTPX, never
the database directly.
"""

from __future__ import annotations

from typing import Any

import httpx

from .client import new_client


def page_oncall(
    target: str,
    reason: str,
    ticket_id: str | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Page the on-call lead by creating a paging ticket (write).

    ``target`` is the person/role being paged. ``reason`` describes why.
    Optionally references an existing ``ticket_id``.
    """
    if client is None:
        client = new_client()
    title = f"PAGE: {target} - {reason}"
    payload: dict[str, Any] = {
        "title": title,
        "severity": "Critical",
        "assignee": target,
        "trace_id": ticket_id or "",
        "status": "open",
    }
    resp = client.post("/tickets", json=payload)
    resp.raise_for_status()
    return resp.json()
