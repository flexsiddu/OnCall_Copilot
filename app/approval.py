"""Approval Gate for OnCall Copilot.

Implements the severity-to-permission table from AGENTS.md plus the rule that
automatic execution also requires the matching runbook to list the action as a
safe action. Proposals are stored as ``pending``.

The Approval Gate is *system code*, not a model and not an agent:
- only it may call ``execute_action``,
- it exposes approve/reject REST endpoints for authenticated humans
  (simple API key), and
- agents have no route to those endpoints.

Timeouts are configurable and use an injectable clock so tests run instantly:
a pending proposal is escalated to the on-call lead after
``escalation_seconds`` (default 10 minutes) with no response, and flagged
unattended and paged again ``unattended_seconds`` later. A pending proposal is
never approved automatically.

Every approval, rejection, timeout and execution is written to an append-only
audit table with approver and time.
"""

from __future__ import annotations

import re
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field

from .schemas import Severity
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

SEVERITY_AUTO_ALLOWED: dict[Severity, set[str]] = {
    Severity.LOW: {
        "restart_instance",
        "clear_cache",
        "rotate_logs",
        "archive_logs",
    },
    Severity.MEDIUM: {"restart_instance"},
    Severity.HIGH: set(),
    Severity.CRITICAL: set(),
}


def may_auto_execute(severity: Severity, action_type: str) -> bool:
    """True if *action_type* is allowed to run automatically for *severity*."""
    return action_type in SEVERITY_AUTO_ALLOWED.get(severity, set())


# --------------------------------------------------------------------------- #
# Runbook safe-action parsing
# --------------------------------------------------------------------------- #

def parse_safe_actions(runbook_content: str) -> list[str]:
    """Extract the safe actions listed in a runbook's "Safe actions" section.

    Returns a list of short phrases (e.g. ["Restart a single worker instance"]).
    A runbook whose safe actions are "None" yields an empty list, meaning no
    action may run automatically from that runbook.
    """
    for line in runbook_content.splitlines():
        stripped = line.strip()
        if not stripped.lower().startswith("safe actions"):
            continue
        _, _, rest = stripped.partition(":")
        rest = rest.strip()
        if not rest or rest.lower().startswith("none"):
            return []
        # Split on commas and semicolons into phrases (keep "and"/"or" inside
        # phrases so "Restart a single worker instance" stays intact).
        phrases = re.split(r"[,;]", rest)
        return [p.strip(" .") for p in phrases if p.strip()]
    return []


# Keep the helper private but also expose strip of trailing sentence punctuation.
def _clean_phrase(phrase: str) -> str:
    return phrase.strip(" .;:")


def is_action_safe(action_type: str, runbook_content: str) -> bool:
    """True if the runbook lists *action_type* as a safe action.

    Matches by requiring every underscored word of *action_type* (e.g.
    "restart_instance" -> "restart", "instance") to appear as a whole word in
    the runbook's safe-actions text. Using all-words (not any-word) avoids
    false positives such as ``delete_logs`` matching ``archive logs`` just
    because the word ``logs`` appears.
    """
    safe_text = " ".join(parse_safe_actions(runbook_content)).lower()
    if not safe_text:
        return False
    safe_words = set(w for w in re.split(r"[_\W]+", safe_text) if w)
    words = [w for w in re.split(r"[_\W]+", action_type.lower()) if w]
    if not words:
        return False
    return all(word in safe_words for word in words)


def runbook_allows_auto(severity: Severity, action_type: str, runbook_content: str) -> bool:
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


class Proposal(BaseModel):
    """A proposed remediation action held (or executed) by the Approval Gate."""

    model_config = ConfigDict(extra="allow")

    proposal_id: str = Field(..., min_length=1, max_length=100)
    ticket_id: str = Field(..., min_length=1, max_length=100)
    trace_id: str = Field(..., min_length=1, max_length=100)
    action_type: str = Field(..., min_length=1, max_length=100)
    target: str = Field(..., min_length=1, max_length=100)
    runbook_id: str = Field(..., min_length=1, max_length=100)
    risk_note: str = Field(default="", max_length=500)
    status: ProposalStatus = ProposalStatus.PENDING
    severity: str = Field(..., max_length=20)
    runbook_safe: bool = False
    created_at: str
    decided_at: str | None = None
    decided_by: str | None = None  # human approver or "system"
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
    approver: str  # human name, "system" or "lead"
    detail: str = ""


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
                    proposal_id   TEXT PRIMARY KEY,
                    ticket_id     TEXT NOT NULL,
                    trace_id      TEXT NOT NULL,
                    action_type   TEXT NOT NULL,
                    target        TEXT NOT NULL,
                    runbook_id    TEXT NOT NULL,
                    risk_note     TEXT NOT NULL DEFAULT '',
                    status        TEXT NOT NULL,
                    severity      TEXT NOT NULL,
                    runbook_safe  INTEGER NOT NULL DEFAULT 0,
                    created_at    TEXT NOT NULL,
                    decided_at    TEXT,
                    decided_by    TEXT,
                    escalated     INTEGER NOT NULL DEFAULT 0,
                    escalated_at  TEXT,
                    unattended    INTEGER NOT NULL DEFAULT 0,
                    unattended_at TEXT
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS approval_audit (
                    id         INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp  TEXT NOT NULL,
                    trace_id   TEXT NOT NULL,
                    proposal_id TEXT NOT NULL,
                    action     TEXT NOT NULL,
                    approver   TEXT NOT NULL,
                    detail     TEXT NOT NULL DEFAULT ''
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
                    proposal.action_type,
                    proposal.target,
                    proposal.runbook_id,
                    proposal.risk_note,
                    proposal.status.value,
                    proposal.severity,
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
    ) -> Proposal | None:
        now = _now_iso()
        return self._apply_updates(
            proposal_id,
            {
                "status": status.value,
                "decided_at": now,
                "decided_by": decided_by,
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
            action_type=row["action_type"],
            target=row["target"],
            runbook_id=row["runbook_id"],
            risk_note=row["risk_note"] or "",
            status=ProposalStatus(row["status"]),
            severity=row["severity"],
            runbook_safe=bool(row["runbook_safe"]),
            created_at=row["created_at"],
            decided_at=row["decided_at"],
            decided_by=row["decided_by"],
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
        detail: str = "",
    ) -> ApprovalAuditRecord:
        """Append a single audit record. Never modifies or removes existing
        records (append-only)."""
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """
                INSERT INTO approval_audit
                (timestamp, trace_id, proposal_id, action, approver, detail)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (_now_iso(), trace_id, proposal_id, action, approver, detail),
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
                detail=r["detail"] or "",
            )
            for r in rows
        ]


# --------------------------------------------------------------------------- #
# Approval Gate
# --------------------------------------------------------------------------- #

PageFn = Callable[[str, str], dict[str, Any]]
ExecuteFn = Callable[..., dict[str, Any]]


class ApprovalGate:
    """Decides the fate of each proposed remediation action.

    * ``evaluate`` stores a new proposal as ``pending`` and auto-executes it
      immediately when the severity table and runbook both allow it.
    * ``approve`` / ``reject`` are human-driven (API key authenticated).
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
        api_key: str | None = None,
    ) -> None:
        self.store = store
        self.clock = clock
        self.default_lead = default_lead
        self.execute_fn = execute_fn
        self.page_fn = page_fn
        self.escalation_seconds = escalation_seconds
        self.unattended_seconds = unattended_seconds
        self.api_key = api_key or "dev-approval-key-change-me"

    # ------------------------------------------------------------------ #
    # Proposal evaluation (auto-execution decision)
    # ------------------------------------------------------------------ #

    def evaluate(
        self,
        *,
        trace_id: str,
        ticket_id: str,
        action_type: str,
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
            severity=severity.value,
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
                action_type=proposal.action_type,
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
            detail=proposal.action_type,
        )
        self.store.append_audit(
            trace_id=proposal.trace_id,
            proposal_id=proposal.proposal_id,
            action="executed",
            approver=approver,
            detail=f"{proposal.action_type} on {proposal.target}",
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

    def approve(self, proposal_id: str, approver: str, api_key: str) -> Proposal:
        """Human approves a pending proposal; the gate then executes it.

        Raises ``ValueError`` if the proposal is not pending or the API key is
        invalid.
        """
        self._check_api_key(api_key)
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
            action="approved",
            approver=approver,
            detail=proposal.action_type,
        )
        return self._execute(proposal, approver=approver, auto=False)

    def reject(self, proposal_id: str, approver: str, api_key: str) -> Proposal:
        """Human rejects a pending proposal. Never executes."""
        self._check_api_key(api_key)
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
            approver=approver,
            detail=proposal.action_type,
        )
        return self.store.decide_proposal(
            proposal.proposal_id, ProposalStatus.REJECTED, approver
        ) or proposal

    def _check_api_key(self, api_key: str) -> None:
        if api_key != self.api_key:
            raise ValueError("Invalid approval API key")

    # ------------------------------------------------------------------ #
    # Timeouts (escalation / unattended)
    # ------------------------------------------------------------------ #

    def check_timeouts(self) -> list[Proposal]:
        """Escalate and flag unattended proposals whose time has passed.

        Returns the proposals whose state changed. Uses the injectable clock
        so tests can advance time instantly. Never auto-approves.
        """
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
        self._page(self.default_lead, f"Escalated pending action {proposal.action_type} on {proposal.target}")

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
        self._page(self.default_lead, f"Unattended pending action {proposal.action_type} on {proposal.target}")

    def _page(self, target: str, reason: str) -> None:
        if self.page_fn is not None:
            try:
                self.page_fn(target, reason)
            except Exception:  # noqa: BLE001 -- paging must not break timeout handling
                pass
