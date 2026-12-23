"""Mock environment: monitoring, roster and ticketing APIs.

Phase 1 exposes these as FastAPI routes so later phases' tools can call them
through HTTPX. All monitoring/roster data is read-only; the ticketing API is
backed by SQLite and is the *only* component that touches the database (agents
never do -- AGENTS.md rule 1).

Scenario data and the roster are seeded from files at startup, matching the
"free hosts reset local disk" note in AGENTS.md. The ticket store starts empty
(in-memory by default) on every startup and is repopulated through the API.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, HTTPException

from . import schemas

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SCENARIOS_DIR = ROOT / "mock_env" / "scenarios"
DEFAULT_ROSTER_PATH = ROOT / "mock_env" / "roster.json"
DEFAULT_DB_PATH = ":memory:"  # Default to in-memory for test isolation; override with MOCK_TICKETS_DB_PATH env var for persistence


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class TicketStore:
    """SQLite-backed store for the mock ticketing API."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS tickets (
                    ticket_id   TEXT PRIMARY KEY,
                    title       TEXT NOT NULL,
                    severity    TEXT NOT NULL,
                    assignee    TEXT NOT NULL,
                    diagnosis   TEXT,
                    trace_id    TEXT NOT NULL,
                    status      TEXT NOT NULL,
                    created_at  TEXT NOT NULL,
                    updated_at  TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key   TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
                """
            )
            self._conn.commit()

    def _next_id(self) -> str:
        with self._lock:
            cur = self._conn.cursor()
            row = cur.execute("SELECT value FROM meta WHERE key = 'next_id'").fetchone()
            n = int(row["value"]) if row else 1
            cur.execute(
                "INSERT INTO meta (key, value) VALUES ('next_id', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(n + 1),),
            )
            self._conn.commit()
            return f"TKT-{n:04d}"

    @staticmethod
    def _row_to_ticket(row: sqlite3.Row) -> dict[str, Any]:
        ticket = dict(row)
        ticket["diagnosis"] = (
            json.loads(ticket["diagnosis"]) if ticket["diagnosis"] else None
        )
        return ticket

    def create_ticket(self, payload: schemas.TicketCreate) -> dict[str, Any]:
        now = _now_iso()
        ticket_id = payload.ticket_id or self._next_id()
        diagnosis_json = (
            payload.diagnosis.model_dump_json() if payload.diagnosis is not None else None
        )
        with self._lock:
            self._conn.execute(
                "INSERT INTO tickets "
                "(ticket_id, title, severity, assignee, diagnosis, trace_id, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ticket_id,
                    payload.title,
                    payload.severity.value,
                    payload.assignee,
                    diagnosis_json,
                    payload.trace_id,
                    payload.status.value,
                    now,
                    now,
                ),
            )
            self._conn.commit()
        result = self.get_ticket(ticket_id)
        assert result is not None
        return result

    def get_ticket(self, ticket_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM tickets WHERE ticket_id = ?", (ticket_id,)
            ).fetchone()
        return self._row_to_ticket(row) if row else None

    def list_tickets(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM tickets ORDER BY created_at"
            ).fetchall()
        return [self._row_to_ticket(r) for r in rows]

    def update_ticket(
        self, ticket_id: str, payload: schemas.TicketUpdate
    ) -> Optional[dict[str, Any]]:
        if self.get_ticket(ticket_id) is None:
            return None
        updates: dict[str, Any] = {}
        for key, value in payload.model_dump(exclude_unset=True, mode="json").items():
            if key == "diagnosis":
                updates["diagnosis"] = json.dumps(value) if value is not None else None
            else:
                updates[key] = value
        updates["updated_at"] = _now_iso()
        if updates:
            assignments = ", ".join(f"{k} = ?" for k in updates)
            with self._lock:
                self._conn.execute(
                    f"UPDATE tickets SET {assignments} WHERE ticket_id = ?",
                    (*updates.values(), ticket_id),
                )
                self._conn.commit()
        return self.get_ticket(ticket_id)


class SystemState:
    """Tracks remediation actions executed against the mock environment.

    The Approval Gate (system code only) records executions here, e.g. marking
    a service as restarted. This is the mock equivalent of changing a real
    system; nothing is ever executed without approval unless the severity table
    and runbook both allow it.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.executions: list[dict[str, Any]] = []

    def record(self, action_type: str, target: str, runbook_id: str | None) -> dict[str, Any]:
        record = {
            "action_type": action_type,
            "target": target,
            "runbook_id": runbook_id,
            "status": "executed",
            "timestamp": _now_iso(),
        }
        with self._lock:
            self.executions.append(dict(record))
        return record

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self.executions]


class MockEnv:
    """Holds the mock environment state: scenarios, roster and ticket store."""

    def __init__(
        self,
        scenarios_dir: Optional[Path | str] = None,
        roster_path: Optional[Path | str] = None,
        db_path: Optional[str] = None,
    ) -> None:
        self.scenarios_dir = Path(scenarios_dir) if scenarios_dir else DEFAULT_SCENARIOS_DIR
        self.roster_path = Path(roster_path) if roster_path else DEFAULT_ROSTER_PATH
        # Default to in-memory SQLite database for test isolation.
        # Can be overridden with MOCK_TICKETS_DB_PATH env var or db_path parameter for persistence.
        default_db = os.environ.get("MOCK_TICKETS_DB_PATH") or str(DEFAULT_DB_PATH)
        self.db_path = db_path or default_db

        # Ensure the database directory exists (only for file-based DBs, not :memory:).
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)

        self.scenarios: dict[str, dict[str, Any]] = self._load_scenarios()
        self.roster: dict[str, Any] = self._load_roster()
        self.tickets = TicketStore(self.db_path)
        self.system_state = SystemState()

    def _load_scenarios(self) -> dict[str, dict[str, Any]]:
        scenarios: dict[str, dict[str, Any]] = {}
        if not self.scenarios_dir.exists():
            return scenarios
        for path in sorted(self.scenarios_dir.glob("*.json")):
            raw = json.loads(path.read_text(encoding="utf-8"))
            scenario = schemas.ScenarioFile.model_validate(raw)
            scenarios[scenario.id] = scenario.model_dump(mode="json")
        return scenarios

    def _load_roster(self) -> dict[str, Any]:
        raw = json.loads(self.roster_path.read_text(encoding="utf-8"))
        return schemas.Roster.model_validate(raw).model_dump(mode="json")

    def get_scenario(self, scenario_id: str) -> dict[str, Any]:
        scenario = self.scenarios.get(scenario_id)
        if scenario is None:
            raise HTTPException(
                status_code=404, detail=f"Unknown scenario: {scenario_id}"
            )
        return scenario

    def get_roster(self, scenario_id: Optional[str] = None) -> dict[str, Any]:
        if scenario_id:
            scenario = self.scenarios.get(scenario_id)
            if scenario and scenario.get("roster"):
                return scenario["roster"]
        return self.roster


def build_router(env: MockEnv) -> APIRouter:
    """Build the FastAPI router that serves the mock environment."""

    router = APIRouter()

    # ------------------------------------------------------------------ #
    # Monitoring (read-only, per scenario)
    # ------------------------------------------------------------------ #
    @router.get("/monitoring/scenarios", tags=["monitoring"])
    def list_scenarios() -> list[dict[str, Any]]:
        return [{"id": sid, "name": s["name"]} for sid, s in env.scenarios.items()]

    @router.get("/monitoring/scenarios/{scenario_id}", tags=["monitoring"])
    def get_scenario(scenario_id: str) -> dict[str, Any]:
        return env.get_scenario(scenario_id)

    @router.get("/monitoring/scenarios/{scenario_id}/alert", tags=["monitoring"])
    def get_alert(scenario_id: str) -> dict[str, Any]:
        return env.get_scenario(scenario_id)["alert"]

    @router.get("/monitoring/scenarios/{scenario_id}/logs", tags=["monitoring"])
    def get_logs(scenario_id: str) -> list[dict[str, Any]]:
        return env.get_scenario(scenario_id)["logs"]

    @router.get("/monitoring/scenarios/{scenario_id}/metrics", tags=["monitoring"])
    def get_metrics(scenario_id: str) -> list[dict[str, Any]]:
        return env.get_scenario(scenario_id)["metrics"]

    @router.get("/monitoring/scenarios/{scenario_id}/deploys", tags=["monitoring"])
    def get_deploys(scenario_id: str) -> list[dict[str, Any]]:
        return env.get_scenario(scenario_id)["deploys"]

    # ------------------------------------------------------------------ #
    # Roster (read-only)
    # ------------------------------------------------------------------ #
    @router.get("/roster", tags=["roster"])
    def get_roster(scenario_id: Optional[str] = None) -> dict[str, Any]:
        return env.get_roster(scenario_id)

    # ------------------------------------------------------------------ #
    # Ticketing (write, backed by SQLite)
    # ------------------------------------------------------------------ #
    @router.get("/tickets", tags=["tickets"])
    def list_tickets() -> list[dict[str, Any]]:
        return env.tickets.list_tickets()

    @router.post("/tickets", status_code=201, tags=["tickets"])
    def create_ticket(payload: schemas.TicketCreate) -> dict[str, Any]:
        return env.tickets.create_ticket(payload)

    @router.get("/tickets/{ticket_id}", tags=["tickets"])
    def get_ticket(ticket_id: str) -> dict[str, Any]:
        ticket = env.tickets.get_ticket(ticket_id)
        if ticket is None:
            raise HTTPException(status_code=404, detail=f"Ticket not found: {ticket_id}")
        return ticket

    @router.patch("/tickets/{ticket_id}", tags=["tickets"])
    def update_ticket(
        ticket_id: str, payload: schemas.TicketUpdate
    ) -> dict[str, Any]:
        ticket = env.tickets.update_ticket(ticket_id, payload)
        if ticket is None:
            raise HTTPException(status_code=404, detail=f"Ticket not found: {ticket_id}")
        return ticket

    # ------------------------------------------------------------------ #
    # Mock system state: remediation actions executed against the mock env.
    # Only the Approval Gate (system code) may record executions here.
    # ------------------------------------------------------------------ #
    @router.post("/mock/system/execute", tags=["mock system"])
    def mock_system_execute(payload: dict[str, Any]) -> dict[str, Any]:
        """Record an executed remediation action in the mock system state."""
        record = env.system_state.record(
            action_type=payload.get("action_type", ""),
            target=payload.get("target", ""),
            runbook_id=payload.get("runbook_id"),
        )
        return record

    @router.get("/mock/system/state", tags=["mock system"])
    def mock_system_state() -> dict[str, Any]:
        """Return all remediation actions executed against the mock env."""
        return {"executions": env.system_state.snapshot()}

    return router
