"""Approval Gate for OnCall Copilot.

Implements the severity-to-permission table from AGENTS.md plus the rule that
automatic execution also requires the matching runbook to list the action as a
safe action. Proposals are stored as ``pending``.

The Approval Gate is *system code*, not a model and not an agent:
- only it may call ``execute_action``,
- it exposes approve/reject REST endpoints for authenticated humans
  (per-approver API keys with hmac.compare_digest), and
- agents have no route to those endpoints.

Timeouts are configurable and use an injectable clock so tests run instantly:
a pending proposal is escalated to the on-call lead after
``escalation_seconds`` (default 10 minutes) with no response, and flagged
unattended and paged again ``unattended_seconds`` later. A pending proposal is
never approved automatically.

Every approval, rejection, timeout and execution is written to an append-only
audit table with approver identity and role.
"""

from __future__ import annotations

import hmac
import re
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field

from .schemas import Severity, ActionType, ApproverRole, ApproverKey
from .tools.actions import execute_action

# --------------------------------------------------------------------------- #
# Injectable clock
# --------------------------------------------------------------------------- #

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Clock:
    """Clock interface. Implementations provide the current time."""

    def now(self) -> datetime:
        raise NotImplementedError


class SystemClock(Clock):
    """Real wall-clock (used in production)."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class FakeClock(Clock):
    """Deterministic clock for tests. Call ``advance`` to move time forward."""

    def __init__(self, now: datetime | None = None) -> None:
        self._now = now or datetime(2026, 1, 1, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> None:
        self._now += timedelta(seconds=seconds)


# --------------------------------------------------------------------------- #
# Severity-to-permission table (AGENTS.md)
#
# Action types that may run automatically for a given severity. An action may
# only run automatically if *both* the severity allows it and the runbook lists
# it as a safe action. High and Critical allow nothing.
# --------------------------------------------------------------------------- #

SEVERITY_AUTO_ALLOWED: dict[Severity, set[ActionType]] = {
    Severity.LOW: {
        ActionType.RESTART_INSTANCE,
        ActionType.CLEAR_CACHE,
        ActionType.ROTATE_LOGS,
        ActionType.ARCHIVE_LOGS,
    },
    Severity.MEDIUM: {ActionType.RESTART_INSTANCE},
    Severity.HIGH: set(),
    Severity.CRITICAL: set(),
}


def may_auto_execute(severity: Severity, action_type: ActionType) -> bool:
    """True if *action_type* is allowed to run automatically for *severity*."""
    return action_type in SEVERITY_AUTO_ALLOWED.get(severity, set())


# --------------------------------------------------------------------------- #
# Runbook safe-action parsing
# --------------------------------------------------------------------------- #

def parse_safe_actions(runbook_content: str) -> list[ActionType]:
    """Extract the safe actions listed in a runbook's "Safe actions" section.

    Returns a list of ActionType enums. The runbook must list exact action IDs
    (e.g. "restart_instance") one per line or comma-separated. A runbook whose
    safe actions are "None" yields an empty list, meaning no action may run
    automatically from that runbook.

    Supports both single-line format:
      Safe actions: restart_instance, clear_cache
    And multi-line format:
      Safe actions:
      restart_instance
      clear_cache
    """
    actions: list[ActionType] = []
    in_safe_section = False
    for line in runbook_content.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if in_safe_section:
            # Check if we've moved to the next section
            if stripped.lower().startswith(("needs approval:", "likely causes:", "escalate to:", "symptoms:", "checks:")):
                break
            # Skip "None" or empty lines
            if stripped.lower().startswith("none"):
                return []
            # Try to match exact ActionType value
            part = stripped.strip(" .,-")
            if part:
                try:
                    actions.append(ActionType(part))
                except ValueError:
                    # Not a known action type - ignore
                    pass
            continue

        # Check for start of safe actions section
        if stripped.lower().startswith("safe actions"):
            in_safe_section = True
            _, _, rest = stripped.partition(":")
            rest = rest.strip()
            if rest and not rest.lower().startswith("none"):
                # Single-line format: parse the rest of this line
                parts = re.split(r"[,;]", rest)
                for part in parts:
                    part = part.strip(" .")
                    if part:
                        try:
                            actions.append(ActionType(part))
                        except ValueError:
                            pass
            # If rest is empty, the safe actions are on subsequent lines
            # which will be handled in the next iteration
    return actions


def is_action_safe(action_type: ActionType, runbook_content: str) -> bool:
    """True if the runbook lists *action_type* as a safe action.

    Requires exact match of the ActionType enum value in the runbook's
    safe-actions section.
    """
    safe_actions = parse_safe_actions(runbook_content)
    return action_type in safe_actions


def runbook_allows_auto(severity: Severity, action_type: ActionType, runbook_content: str) -> bool:
    """True if the action may run automatically: severity allows it and the
    runbook lists it as safe."""
    return may_auto_execute(severity, action_type) and is_action_safe(action_type, runbook_content)


# --------------------------------------------------------------------------- #
# Proposal / audit schemas
# --------------------------------------------------------------------------- #

class ProposalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXECUTED = "executed"
    DROPPED = "dropped"


class Proposal(BaseModel):
    """A proposed remediation action held (or executed) by the Approval Gate."""

    model_config = ConfigDict(extra="allow")

    proposal_id: str = Field(..., min_length=1, max_length=100)
    ticket_id: str = Field(..., min_length=1, max_length=100)
    trace_id: str = Field(..., min_length=1, max_length=100)
    action_type: ActionType = Field(...)
    target: str = Field(..., min_length=1, max_length=100)
    runbook_id: str = Field(..., min_length=1, max_length=100)
    risk_note: str = Field(default="", max_length=500)
    status: ProposalStatus = ProposalStatus.PENDING
    severity: Severity
    runbook_safe: bool = False
    created_at: str
    decided_at: str | None = None
    decided_by: str | None = None  # human approver identity
    decided_by_role: ApproverRole | None = None
    escalated: bool = False
    escalated_at: str | None = None
    unattended: bool = False
    unattended_at: str | None = None


class ApprovalAuditRecord(BaseModel):
    """Append-only audit record for one approval-gate event."""

    id: int | None = None
    timestamp: str
    trace_id: str
    proposal_id: str
    action: str  # proposed | auto_executed | approved | rejected | executed | escalated | unattended | execution_failed
    approver: str  # human name or "system"
    approver_role: ApproverRole | None = None
    detail: str = ""


# --------------------------------------------------------------------------- #
# Approver key store
# --------------------------------------------------------------------------- #

class ApproverKeyStore:
    """Manages API keys for approval endpoint using hmac.compare_digest.

    Keys are stored as hashes. The store is initialized from environment
    variables or a config file. No default key is provided - the application
    will refuse to start if no keys are configured.
    """

    def __init__(self) -> None:
        self._keys: dict[str, ApproverKey] = {}  # key_hash -> ApproverKey
        self._lock = threading.Lock()

    def add_key(self, raw_key: str, identity: str, role: ApproverRole) -> None:
        """Add an approver key. The key is hashed before storage."""
        import hashlib
        key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
        with self._lock:
            self._keys[key_hash] = ApproverKey(
                key_hash=key_hash, identity=identity, role=role
            )

    def verify_key(self, raw_key: str) -> ApproverKey | None:
        """Verify a raw key using constant-time comparison.

        Returns the ApproverKey if valid, None otherwise.
        """
        import hashlib
        key_hash = hashlib.sha256(raw_key.encode()).hexdigest()
        with self._lock:
            stored = self._keys.get(key_hash)
            if stored is None:
                return None
            # Use hmac.compare_digest for constant-time comparison
            if hmac.compare_digest(key_hash, stored.key_hash):
                return stored
        return None

    def get_keys(self) -> list[ApproverKey]:
        with self._lock:
            return list(self._keys.values())

    def has_keys(self) -> bool:
        with self._lock:
            return len(self._keys) > 0


# --------------------------------------------------------------------------- #
# Append-only proposal + audit store (SQLite). System code only; no agent uses
# this directly.
# --------------------------------------------------------------------------- #

class ApprovalStore:
    """SQLite-backed store for proposals and the append-only approval audit."""

    def __init__(self, db_path: str = ":memory:") -> None:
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
                CREATE TABLE IF NOT EXISTS approval_proposals (
                    proposal_id       TEXT PRIMARY KEY,
                    ticket_id         TEXT NOT NULL,
                    trace_id          TEXT NOT NULL,
                    action_type       TEXT NOT NULL,
                    target            TEXT NOT NULL,
                    runbook_id        TEXT NOT NULL,
                    risk_note         TEXT NOT NULL DEFAULT '',
                    status            TEXT NOT NULL,
                    severity          TEXT NOT NULL,
                    runbook_safe      INTEGER NOT NULL DEFAULT 0,
                    created_at        TEXT NOT NULL,
                    decided_at        TEXT,
                    decided_by        TEXT,
                    decided_by_role   TEXT,
                    escalated         INTEGER NOT NULL DEFAULT 0,
                    escalated_at      TEXT,
                    unattended        INTEGER NOT NULL DEFAULT 0,
                    unattended_at     TEXT
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS approval_audit (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp       TEXT NOT NULL,
                    trace_id        TEXT NOT NULL,
                    proposal_id     TEXT NOT NULL,
                    action          TEXT NOT NULL,
                    approver        TEXT NOT NULL,
                    approver_role   TEXT,
                    detail          TEXT NOT NULL DEFAULT ''
                )
                """
            )
            self._conn.commit()

    # ------------------------------------------------------------------ #
    # Proposals
    # ------------------------------------------------------------------ #

    def create_proposal(self, proposal: Proposal) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO approval_proposals
                (proposal_id, ticket_id, trace_id, action_type, target, runbook_id,
                 risk_note, status, severity, runbook_safe, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    proposal.proposal_id,
                    proposal.ticket_id,
                    proposal.trace_id,
                    proposal.action_type.value,
                    proposal.target,
                    proposal.runbook_id,
                    proposal.risk_note,
                    proposal.status.value,
                    proposal.severity.value,
                    int(proposal.runbook_safe),
                    proposal.created_at,
                ),
            )
            self._conn.commit()

    def get_proposal(self, proposal_id: str) -> Proposal | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM approval_proposals WHERE proposal_id = ?",
                (proposal_id,),
            ).fetchone()
        return self._row_to_proposal(row) if row else None

    def list_proposals(
        self,
        ticket_id: str | None = None,
        status: ProposalStatus | None = None,
    ) -> list[Proposal]:
        with self._lock:
            query = "SELECT * FROM approval_proposals"
            params: list[Any] = []
            clauses = []
            if ticket_id is not None:
                clauses.append("ticket_id = ?")
                params.append(ticket_id)
            if status is not None:
                clauses.append("status = ?")
                params.append(status.value)
            if clauses:
                query += " WHERE " + " AND ".join(clauses)
            query += " ORDER BY created_at"
            rows = self._conn.execute(query, params).fetchall()
        return [self._row_to_proposal(r) for r in rows]

    def _apply_updates(
        self, proposal_id: str, updates: dict[str, Any]
    ) -> Proposal | None:
        if not updates:
            return self.get_proposal(proposal_id)
        assignments = ", ".join(f"{k} = ?" for k in updates)
        values = [*updates.values(), proposal_id]
        with self._lock:
            self._conn.execute(
                f"UPDATE approval_proposals SET {assignments} WHERE proposal_id = ?",
                values,
            )
            self._conn.commit()
        return self.get_proposal(proposal_id)

    def decide_proposal(
        self,
        proposal_id: str,
        status: ProposalStatus,
        decided_by: str,
        decided_by_role: ApproverRole | None = None,
    ) -> Proposal | None:
        now = _now_iso()
        return self._apply_updates(
            proposal_id,
            {
                "status": status.value,
                "decided_at": now,
                "decided_by": decided_by,
                "decided_by_role": decided_by_role.value if decided_by_role else None,
            },
        )

    def mark_escalated(self, proposal_id: str) -> Proposal | None:
        now = _now_iso()
        return self._apply_updates(
            proposal_id,
            {
                "escalated": 1,
                "escalated_at": now,
            },
        )

    def mark_unattended(self, proposal_id: str) -> Proposal | None:
        now = _now_iso()
        return self._apply_updates(
            proposal_id,
            {
                "unattended": 1,
                "unattended_at": now,
            },
        )

    @staticmethod
    def _row_to_proposal(row: sqlite3.Row) -> Proposal:
        return Proposal(
            proposal_id=row["proposal_id"],
            ticket_id=row["ticket_id"],
            trace_id=row["trace_id"],
            action_type=ActionType(row["action_type"]),
            target=row["target"],
            runbook_id=row["runbook_id"],
            risk_note=row["risk_note"] or "",
            status=ProposalStatus(row["status"]),
            severity=Severity(row["severity"]),
            runbook_safe=bool(row["runbook_safe"]),
            created_at=row["created_at"],
            decided_at=row["decided_at"],
            decided_by=row["decided_by"],
            decided_by_role=ApproverRole(row["decided_by_role"]) if row["decided_by_role"] else None,
            escalated=bool(row["escalated"]),
            escalated_at=row["escalated_at"],
            unattended=bool(row["unattended"]),
            unattended_at=row["unattended_at"],
        )

    # ------------------------------------------------------------------ #
    # Append-only audit
    # ------------------------------------------------------------------ #

    def append_audit(
        self,
        *,
        trace_id: str,
        proposal_id: str,
        action: str,
        approver: str,
        approver_role: ApproverRole | None = None,
        detail: str = "",
    ) -> ApprovalAuditRecord:
        """Append a single audit record. Never modifies or removes existing
        records (append-only)."""
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """
                INSERT INTO approval_audit
                (timestamp, trace_id, proposal_id, action, approver, approver_role, detail)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (_now_iso(), trace_id, proposal_id, action, approver, approver_role.value if approver_role else None, detail),
            )
            self._conn.commit()
            record_id = cur.lastrowid
        return ApprovalAuditRecord(
            id=record_id,
            timestamp=_now_iso(),
            trace_id=trace_id,
            proposal_id=proposal_id,
            action=action,
            approver=approver,
            approver_role=approver_role,
            detail=detail,
        )

    def list_audit(self, proposal_id: str | None = None) -> list[ApprovalAuditRecord]:
        with self._lock:
            query = "SELECT * FROM approval_audit"
            params: list[Any] = []
            if proposal_id is not None:
                query += " WHERE proposal_id = ?"
                params.append(proposal_id)
            query += " ORDER BY id"
            rows = self._conn.execute(query, params).fetchall()
        return [
            ApprovalAuditRecord(
                id=r["id"],
                timestamp=r["timestamp"],
                trace_id=r["trace_id"],
                proposal_id=r["proposal_id"],
                action=r["action"],
                approver=r["approver"],
                approver_role=ApproverRole(r["approver_role"]) if r["approver_role"] else None,
                detail=r["detail"] or "",
            )
            for r in rows
        ]


# --------------------------------------------------------------------------- #
# Background sweeper for pending proposals
# --------------------------------------------------------------------------- #

class ApprovalSweeper:
    """Background task that checks pending proposals and applies timeout rules.

    Runs on a real clock in production. Testable with FakeClock by injecting
    the clock. Designed to be started as a background task.
    """

    def __init__(
        self,
        store: ApprovalStore,
        clock: Clock,
        gate: "ApprovalGate",
        interval_seconds: int = 30,
    ) -> None:
        self.store = store
        self.clock = clock
        self.gate = gate
        self.interval_seconds = interval_seconds
        self._running = False
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start the background sweeper thread."""
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the background sweeper thread."""
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    def _run(self) -> None:
        import time
        while self._running:
            try:
                self.gate.check_timeouts()
            except Exception:
                pass  # Log error in production
            time.sleep(self.interval_seconds)

    def run_once(self) -> list[Proposal]:
        """Run one iteration of timeout checking (for testing)."""
        return self.gate.check_timeouts()


# --------------------------------------------------------------------------- #
# Approval Gate
# --------------------------------------------------------------------------- #

PageFn = Callable[[str, str], dict[str, Any]]
ExecuteFn = Callable[..., dict[str, Any]]
TicketCheckFn = Callable[[str], bool]


class ApprovalGate:
    """Decides the fate of each proposed remediation action.

    * ``evaluate`` stores a new proposal as ``pending`` and auto-executes it
      immediately when the severity table and runbook both allow it.
    * ``approve`` / ``reject`` are human-driven (per-approver API keys with
      hmac.compare_digest). Critical tickets require a lead approver.
    * ``check_timeouts`` escalates unattended proposals to the lead and pages
      again, using the injectable clock.
    """

    def __init__(
        self,
        store: ApprovalStore,
        clock: Clock,
        *,
        default_lead: str = "on-call lead",
        execute_fn: ExecuteFn = execute_action,
        page_fn: PageFn | None = None,
        escalation_seconds: int = 600,
        unattended_seconds: int = 600,
        approver_keys: ApproverKeyStore | None = None,
        ticket_check_fn: TicketCheckFn | None = None,
    ) -> None:
        if approver_keys is None:
            approver_keys = ApproverKeyStore()
        if not approver_keys.has_keys():
            raise RuntimeError(
                "ApprovalGate requires at least one approver API key. "
                "Configure via APPROVER_KEYS environment variable or config."
            )

        self.store = store
        self.clock = clock
        self.default_lead = default_lead
        self.execute_fn = execute_fn
        self.page_fn = page_fn
        self.escalation_seconds = escalation_seconds
        self.unattended_seconds = unattended_seconds
        self.approver_keys = approver_keys
        self._ticket_check_fn = ticket_check_fn
        self._sweeper = ApprovalSweeper(store, clock, self)
        self._timeout_lock = threading.Lock()

    # ------------------------------------------------------------------ #
    # Proposal evaluation (auto-execution decision)
    # ------------------------------------------------------------------ #

    def evaluate(
        self,
        *,
        trace_id: str,
        ticket_id: str,
        action_type: ActionType,
        target: str,
        runbook_id: str,
        runbook_content: str = "",
        risk_note: str = "",
        severity: Severity,
    ) -> Proposal:
        """Store a new proposal as ``pending`` and auto-execute when allowed.

        Automatic execution requires *both* that the severity permits the
        action type and that the runbook lists it as safe. A pending proposal
        is never approved automatically -- it is either executed by the system
        (auto-execution) or held for a human.
        """
        import uuid

        with self._timeout_lock:
            # Validate ticket exists if check function is provided
            if self._ticket_check_fn is not None:
                if not self._ticket_check_fn(ticket_id):
                    raise ValueError(f"Ticket {ticket_id} does not exist")

            proposal_id = f"PROP-{uuid.uuid4().hex[:12]}"
            runbook_safe = is_action_safe(action_type, runbook_content)
            auto = runbook_allows_auto(severity, action_type, runbook_content)

            proposal = Proposal(
                proposal_id=proposal_id,
                ticket_id=ticket_id,
                trace_id=trace_id,
                action_type=action_type,
                target=target,
                runbook_id=runbook_id,
                risk_note=risk_note,
                status=ProposalStatus.PENDING,
                severity=severity,
                runbook_safe=runbook_safe,
                created_at=self.clock.now().isoformat(),
            )
            self.store.create_proposal(proposal)
            self.store.append_audit(
                trace_id=trace_id,
                proposal_id=proposal_id,
                action="proposed",
                approver="system",
                detail=f"severity={severity.value} runbook_safe={runbook_safe} auto={auto}",
            )

            if auto:
                return self._execute(proposal, approver="system", auto=True)

            return proposal

    def _execute(
        self,
        proposal: Proposal,
        *,
        approver: str,
        auto: bool = False,
    ) -> Proposal:
        """Execute the action against the mock environment and mark it done."""
        try:
            self.execute_fn(
                action_type=proposal.action_type.value,
                target=proposal.target,
                runbook_id=proposal.runbook_id,
            )
        except Exception as exc:  # noqa: BLE001 -- execution failure holds the proposal
            self.store.append_audit(
                trace_id=proposal.trace_id,
                proposal_id=proposal.proposal_id,
                action="execution_failed",
                approver=approver,
                detail=str(exc),
            )
            return self.store.decide_proposal(
                proposal.proposal_id, ProposalStatus.PENDING, "system"
            ) or proposal

        kind = "auto_executed" if auto else "executed"
        self.store.append_audit(
            trace_id=proposal.trace_id,
            proposal_id=proposal.proposal_id,
            action=kind,
            approver=approver,
            detail=proposal.action_type.value,
        )
        self.store.append_audit(
            trace_id=proposal.trace_id,
            proposal_id=proposal.proposal_id,
            action="executed",
            approver=approver,
            detail=f"{proposal.action_type.value} on {proposal.target}",
        )
        return (
            self.store.decide_proposal(
                proposal.proposal_id, ProposalStatus.EXECUTED, approver
            )
            or proposal
        )

    # ------------------------------------------------------------------ #
    # Human approval / rejection
    # ------------------------------------------------------------------ #

    def approve(self, proposal_id: str, raw_key: str) -> Proposal:
        """Human approves a pending proposal; the gate then executes it.

        Raises ``ValueError`` if the proposal is not pending, the API key is
        invalid, or a Critical ticket is approved by a non-lead.
        """
        approver_key = self.approver_keys.verify_key(raw_key)
        if approver_key is None:
            raise ValueError("Invalid approval API key")

        with self._timeout_lock:
            proposal = self.store.get_proposal(proposal_id)
            if proposal is None:
                raise ValueError(f"Unknown proposal: {proposal_id}")
            if proposal.status != ProposalStatus.PENDING:
                raise ValueError(
                    f"Proposal {proposal_id} is {proposal.status.value}, not pending"
                )

            # Critical tickets require a lead approver
            if proposal.severity == Severity.CRITICAL and approver_key.role != ApproverRole.LEAD:
                raise ValueError(
                    f"Critical severity proposals require a lead approver, "
                    f"got {approver_key.role.value}"
                )

            self.store.append_audit(
                trace_id=proposal.trace_id,
                proposal_id=proposal_id,
                action="approved",
                approver=approver_key.identity,
                approver_role=approver_key.role,
                detail=proposal.action_type.value,
            )
            return self._execute(proposal, approver=approver_key.identity, auto=False)

    def reject(self, proposal_id: str, raw_key: str) -> Proposal:
        """Human rejects a pending proposal. Never executes."""
        approver_key = self.approver_keys.verify_key(raw_key)
        if approver_key is None:
            raise ValueError("Invalid approval API key")

        with self._timeout_lock:
            proposal = self.store.get_proposal(proposal_id)
            if proposal is None:
                raise ValueError(f"Unknown proposal: {proposal_id}")
            if proposal.status != ProposalStatus.PENDING:
                raise ValueError(
                    f"Proposal {proposal_id} is {proposal.status.value}, not pending"
                )

            self.store.append_audit(
                trace_id=proposal.trace_id,
                proposal_id=proposal_id,
                action="rejected",
                approver=approver_key.identity,
                approver_role=approver_key.role,
                detail=proposal.action_type.value,
            )
            return self.store.decide_proposal(
                proposal.proposal_id, ProposalStatus.REJECTED,
                approver_key.identity, approver_key.role
            ) or proposal

    # ------------------------------------------------------------------ #
    # Timeouts (escalation / unattended)
    # ------------------------------------------------------------------ #

    def check_timeouts(self) -> list[Proposal]:
        """Escalate and flag unattended proposals whose time has passed.

        Returns the proposals whose state changed. Uses the injectable clock
        so tests can advance time instantly. Never auto-approves.
        """
        with self._timeout_lock:
            now = self.clock.now()
            changed: list[Proposal] = []
            for proposal in self.store.list_proposals(status=ProposalStatus.PENDING):
                created = datetime.fromisoformat(proposal.created_at)
                escalation_at = created + timedelta(seconds=self.escalation_seconds)
                unattended_at = escalation_at + timedelta(seconds=self.unattended_seconds)

                # Always work from fresh state so an escalation and an unattended
                # flag can both fire in a single call when time jumps past both.
                proposal = self.store.get_proposal(proposal.proposal_id) or proposal
                if proposal.status != ProposalStatus.PENDING:
                    continue

                if not proposal.escalated and now >= escalation_at:
                    self._escalate(proposal)
                    changed.append(self.store.get_proposal(proposal.proposal_id) or proposal)
                    proposal = self.store.get_proposal(proposal.proposal_id) or proposal

                if (
                    not proposal.unattended
                    and now >= unattended_at
                    and proposal.status == ProposalStatus.PENDING
                ):
                    self._flag_unattended(proposal)
                    changed.append(self.store.get_proposal(proposal.proposal_id) or proposal)

            return changed

    def _escalate(self, proposal: Proposal) -> None:
        """Escalate to the on-call lead and page once."""
        self.store.mark_escalated(proposal.proposal_id)
        self.store.append_audit(
            trace_id=proposal.trace_id,
            proposal_id=proposal.proposal_id,
            action="escalated",
            approver="system",
            detail=f"escalated to lead {self.default_lead} after "
            f"{self.escalation_seconds}s with no response",
        )
        self._page(self.default_lead, f"Escalated pending action {proposal.action_type.value} on {proposal.target}")

    def _flag_unattended(self, proposal: Proposal) -> None:
        """Flag the ticket as unattended and page the lead again."""
        self.store.mark_unattended(proposal.proposal_id)
        self.store.append_audit(
            trace_id=proposal.trace_id,
            proposal_id=proposal.proposal_id,
            action="unattended",
            approver="system",
            detail=f"flagged unattended after "
            f"{self.escalation_seconds + self.unattended_seconds}s with no response",
        )
        self._page(self.default_lead, f"Unattended pending action {proposal.action_type.value} on {proposal.target}")

    def _page(self, target: str, reason: str) -> None:
        if self.page_fn is not None:
            try:
                self.page_fn(target, reason)
            except Exception:  # noqa: BLE001 -- paging must not break timeout handling
                pass

    # ------------------------------------------------------------------ #
    # Sweeper control
    # ------------------------------------------------------------------ #

    def start_sweeper(self, interval_seconds: int = 30) -> None:
        """Start the background sweeper thread."""
        self._sweeper = ApprovalSweeper(self.store, self.clock, self, interval_seconds)
        self._sweeper.start()

    def stop_sweeper(self) -> None:
        """Stop the background sweeper thread."""
        if hasattr(self, '_sweeper') and self._sweeper:
            self._sweeper.stop()
