"""Ticket tools: create_ticket (write) and get_ticket (read-only).

Both call the mock ticketing API through HTTPX, never the database directly.
create_ticket is write access for the Ticket Creator; get_ticket is read-only
for the Report Generator.
"""

from __future__ import annotations

from typing import Any

import httpx

from .client import new_client


def create_ticket(
    ticket_data: dict[str, Any],
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Create a ticket via the mock ticketing API (write)."""
    if client is None:
        client = new_client()
    resp = client.post("/tickets", json=ticket_data)
    resp.raise_for_status()
    return resp.json()


def get_ticket(
    ticket_id: str,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Fetch a ticket by id from the mock ticketing API (read-only)."""
    if client is None:
        client = new_client()
    resp = client.get(f"/tickets/{ticket_id}")
    resp.raise_for_status()
    return resp.json()
