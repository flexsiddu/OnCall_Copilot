"""Tests proving every runbook file loads and validates against the format."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from tests.conftest import RUNBOOKS_DIR

# case id -> runbook file stem, per the AGENTS.md failure-scenarios table.
SCENARIO_TO_RUNBOOK = {
    "EVAL-001": "db-connection-pool",
    "EVAL-002": "bad-deploy-rollback",
    "EVAL-003": "disk-space-cleanup",
    "EVAL-004": "cpu-high",
    "EVAL-005": "payment-gateway-timeout",
    "EVAL-006": "log-sanitization",
    "EVAL-007": "oom-worker-restart",
    "EVAL-008": "dns-outage-recovery",
    "EVAL-009": "db-deadlock-resolution",
    "EVAL-010": "security-incident",
}

REQUIRED_HEADERS = [
    "# Runbook: ",
    "Symptoms:",
    "Checks:",
    "Likely causes:",
    "Safe actions",
    "Needs approval:",
    "Escalate to:",
]


def runbook_paths() -> list[Path]:
    return sorted(RUNBOOKS_DIR.glob("*.md"))


def test_one_runbook_per_scenario():
    for case_id, runbook_id in SCENARIO_TO_RUNBOOK.items():
        path = RUNBOOKS_DIR / f"{runbook_id}.md"
        assert path.exists(), f"missing runbook {runbook_id}.md for {case_id}"


def test_no_extra_runbooks():
    actual = {p.stem for p in runbook_paths()}
    expected = set(SCENARIO_TO_RUNBOOK.values())
    assert actual == expected, f"runbook set mismatch: {actual ^ expected}"


@pytest.mark.parametrize("path", runbook_paths(), ids=lambda p: p.stem)
def test_runbook_has_required_headers(path):
    text = path.read_text(encoding="utf-8")
    for header in REQUIRED_HEADERS:
        assert header in text, f"{path.name}: missing header {header!r}"


@pytest.mark.parametrize("path", runbook_paths(), ids=lambda p: p.stem)
def test_runbook_checks_are_numbered(path):
    text = path.read_text(encoding="utf-8")
    _, _, rest = text.partition("Checks:")
    checks_block, _, _ = rest.partition("Likely causes:")
    items = re.findall(r"^\s*\d+\.\s", checks_block, flags=re.MULTILINE)
    assert items, f"{path.name}: Checks must be a numbered list"


def test_disk_space_cleanup_lists_log_rotation():
    text = (RUNBOOKS_DIR / "disk-space-cleanup.md").read_text(encoding="utf-8")
    safe = text.partition("Safe actions")[2].partition("Needs approval:")[0]
    # Should contain exact action type enum values
    assert "rotate_logs" in safe
    assert "archive_logs" in safe


def test_oom_worker_restart_lists_single_instance_restart():
    text = (RUNBOOKS_DIR / "oom-worker-restart.md").read_text(encoding="utf-8")
    safe = text.partition("Safe actions")[2].partition("Needs approval:")[0]
    assert "restart_instance" in safe


def test_bad_deploy_rollback_marks_rollback_unsafe():
    text = (RUNBOOKS_DIR / "bad-deploy-rollback.md").read_text(encoding="utf-8")
    safe = text.partition("Safe actions")[2].partition("Needs approval:")[0]
    assert "None" in safe
    assert "Rollback" in text.partition("Needs approval:")[2]
