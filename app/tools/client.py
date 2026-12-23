"""HTTPX client configuration for calling the mock environment APIs.

Tools call the mock APIs through HTTPX, never the database directly. The base
URL defaults to ``http://localhost:8000`` where the FastAPI mock environment
runs, but can be overridden via the ``MOCK_API_BASE_URL`` environment variable
or by passing an :class:`httpx.Client` directly to each tool function.

Timeout is configurable via config.yaml (timeouts.http_client_seconds) or
MOCK_API_TIMEOUT_SECONDS environment variable.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import httpx
import yaml

DEFAULT_BASE_URL = "http://localhost:8000"
DEFAULT_TIMEOUT = 15.0


def _load_timeout() -> float:
    """Load HTTP client timeout from config.yaml or environment."""
    # Check environment variable first
    env_timeout = os.environ.get("MOCK_API_TIMEOUT_SECONDS")
    if env_timeout:
        try:
            return float(env_timeout)
        except ValueError:
            pass
    # Check config.yaml
    try:
        config_path = Path(__file__).resolve().parent.parent.parent / "config.yaml"
        if config_path.exists():
            with open(config_path, "r", encoding="utf-8") as fh:
                config = yaml.safe_load(fh)
                timeout = config.get("timeouts", {}).get("http_client_seconds")
                if timeout:
                    return float(timeout)
    except Exception:
        pass
    return DEFAULT_TIMEOUT


def get_base_url() -> str:
    """Return the mock API base URL from env or the default."""
    return os.environ.get("MOCK_API_BASE_URL", DEFAULT_BASE_URL)


def get_timeout() -> float:
    """Return the HTTP client timeout in seconds."""
    return _load_timeout()


def new_client(base_url: str | None = None, timeout: float | None = None, **kwargs: Any) -> httpx.Client:
    """Create a new :class:`httpx.Client` pointed at the mock API."""
    return httpx.Client(
        base_url=base_url or get_base_url(),
        timeout=timeout or get_timeout(),
        **kwargs,
    )
