"""Shared pytest fixtures and helpers for Phase 1 tests."""

from __future__ import annotations

import json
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
def client():
    """A fresh FastAPI TestClient backed by an isolated mock environment."""
    from app.main import create_app

    app = create_app()
    with TestClient(app) as c:
        yield c
