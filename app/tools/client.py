"""HTTPX client configuration for calling the mock environment APIs.

Tools call the mock APIs through HTTPX, never the database directly. The base
URL defaults to ``http://localhost:8000`` where the FastAPI mock environment
runs, but can be overridden via the ``MOCK_API_BASE_URL`` environment variable
or by passing an :class:`httpx.Client` directly to each tool function.
"""

from __future__ import annotations

import os
from typing import Any

import httpx

DEFAULT_BASE_URL = "http://localhost:8000"


def get_base_url() -> str:
    """Return the mock API base URL from env or the default."""
    return os.environ.get("MOCK_API_BASE_URL", DEFAULT_BASE_URL)


def new_client(base_url: str | None = None, **kwargs: Any) -> httpx.Client:
    """Create a new :class:`httpx.Client` pointed at the mock API."""
    return httpx.Client(base_url=base_url or get_base_url(), timeout=15.0, **kwargs)
