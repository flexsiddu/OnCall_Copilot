"""Tests for the repo skeleton: config, env, requirements and layout."""

from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_config_yaml_loads():
    cfg = yaml.safe_load((REPO_ROOT / "config.yaml").read_text(encoding="utf-8"))
    assert set(cfg) >= {"models", "budgets", "timeouts", "retention"}
    assert cfg["budgets"]["token_budget_per_incident"] == 20000
    assert cfg["budgets"]["max_tool_calls_per_incident"] == 6
    assert cfg["retention"]["traces_days"] == 90
    assert cfg["retention"]["tickets_days"] == 365
    assert cfg["timeouts"]["approval_escalation_seconds"] == 600


def test_env_example_has_secret_slots():
    text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "NVIDIA_API_KEY=" in text


def test_requirements_lists_phase1_dependencies():
    text = (REPO_ROOT / "requirements.txt").read_text(encoding="utf-8")
    for pkg in ("fastapi", "uvicorn", "pydantic", "httpx", "pytest", "pyyaml"):
        assert pkg in text


def test_repo_layout_exists():
    for rel in ("app", "mock_env", "mock_env/scenarios", "runbooks", "tests"):
        assert (REPO_ROOT / rel).is_dir(), f"missing directory: {rel}"
    assert (REPO_ROOT / "mock_env" / "roster.json").is_file()
