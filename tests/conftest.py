"""Shared pytest fixtures and helpers for Phase 1 tests."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parent.parent
SCENARIOS_DIR = REPO_ROOT / "mock_env" / "scenarios"
RUNBOOKS_DIR = REPO_ROOT / "runbooks"


def load_json(path: Path | str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def scenario_files() -> list[Path]:
    return sorted(SCENARIOS_DIR.glob("*.json"))


def load_scenarios() -> list[dict[str, Any]]:
    return [load_json(p) for p in scenario_files()]


@pytest.fixture()
def approver_keys():
    """Set up test approver keys in environment."""
    # Set environment variables for test approver keys
    os.environ["APPROVER_KEY_ALEX"] = "alex-test-key-123:engineer"
    os.environ["APPROVER_KEY_PRIYA"] = "priya-test-key-456:lead"
    os.environ["APPROVER_KEY_DANA"] = "dana-test-key-789:engineer"
    yield
    # Clean up
    for key in ["APPROVER_KEY_ALEX", "APPROVER_KEY_PRIYA", "APPROVER_KEY_DANA"]:
        os.environ.pop(key, None)


@pytest.fixture()
def client(approver_keys):
    """A fresh FastAPI TestClient backed by an isolated mock environment."""
    import os
    from app.main import create_app

    # Use in-memory database for test isolation
    os.environ["MOCK_TICKETS_DB_PATH"] = ":memory:"
    try:
        app = create_app()
        with TestClient(app) as c:
            yield c
    finally:
        os.environ.pop("MOCK_TICKETS_DB_PATH", None)
