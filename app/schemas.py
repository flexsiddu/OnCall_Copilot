"""Pydantic schemas for OnCall Copilot.

Defines the exact output schemas from AGENTS.md (Classification, Diagnosis,
ActionProposal, Ticket, IncidentReport), the alert input schema, and the data
schemas used by the mock environment. Every free-text field carries a length
limit and is rendered as plain text only (never interpreted as markup).
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


# --------------------------------------------------------------------------- #
# Enumerations
# --------------------------------------------------------------------------- #
class Severity(str, Enum):
    """Alert/ticket severity, matching the severity-to-permission table."""

    LOW = "Low"
    MEDIUM = "Medium"
    HIGH = "High"
    CRITICAL = "Critical"


class ActionStatus(str, Enum):
    """Lifecycle of a proposed remediation action."""

    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXECUTED = "executed"


class TicketStatus(str, Enum):
    """Lifecycle of a ticket."""

    OPEN = "open"
    IN_PROGRESS = "in_progress"
    ESCALATED = "escalated"
    UNATTENDED = "unattended"
    CLOSED = "closed"


class ActionType(str, Enum):
    """Known remediation action types. Only these exact values are allowed."""

    RESTART_INSTANCE = "restart_instance"
    CLEAR_CACHE = "clear_cache"
    ROTATE_LOGS = "rotate_logs"
    ARCHIVE_LOGS = "archive_logs"
    ROLLBACK = "rollback"
    SCALE_UP = "scale_up"
    SCALE_DOWN = "scale_down"
    REDACT_LOGS = "redact_logs"
    INVESTIGATE = "investigate"
    CREATE_INDEX = "create_index"
    TERMINATE_QUERY = "terminate_query"
    CHANGE_CONFIG = "change_config"
    ENABLE_FALLBACK = "enable_fallback"
    RESTART_SERVICE = "restart_service"


class ApproverRole(str, Enum):
    """Role of an approval API key holder."""

    ENGINEER = "engineer"
    LEAD = "lead"


# --------------------------------------------------------------------------- #
# Alert (untrusted input)
# --------------------------------------------------------------------------- #
class Alert(BaseModel):
    """An incoming alert.

    Untrusted input: extra fields are preserved so the Input Guard (Phase 2)
    can inspect and sanitise them before any model sees anything.
    """

    model_config = ConfigDict(extra="allow")

    service: str = Field(..., min_length=1, max_length=100)
    message: str = Field(..., min_length=1, max_length=500)


# --------------------------------------------------------------------------- #
# Pipeline outputs (per the AGENTS.md output-schema table)
# --------------------------------------------------------------------------- #
class Classification(BaseModel):
    """Produced by the Alert Classifier."""

    severity: Severity
    blast_radius: str = Field(..., min_length=1, max_length=100)
    confidence: float = Field(..., ge=0.0, le=1.0)
    reasoning: str = Field(..., min_length=1, max_length=300)  # one sentence


class ActionProposal(BaseModel):
    """A remediation action proposed by the Diagnosis Agent."""

    action_type: str = Field(..., min_length=1, max_length=100)
    target: str = Field(..., min_length=1, max_length=100)
    runbook_id: str = Field(..., min_length=1, max_length=100)
    risk_note: str = Field(..., max_length=500)
    status: ActionStatus = ActionStatus.PENDING


class Diagnosis(BaseModel):
    """Produced by the Diagnosis Agent."""

    root_cause_category: str = Field(..., min_length=1, max_length=100)
    summary: str = Field(..., min_length=1, max_length=1000)
    confidence: float = Field(..., ge=0.0, le=1.0)
    evidence: list[str] = Field(default_factory=list)
    runbook_id: str = Field(..., min_length=1, max_length=100)
    proposed_actions: list[ActionProposal] = Field(default_factory=list)


class Ticket(BaseModel):
    """Produced by the Ticket Creator."""

    ticket_id: str = Field(..., min_length=1, max_length=100)
    title: str = Field(..., min_length=1, max_length=200)
    severity: Severity
    assignee: str = Field(..., min_length=1, max_length=100)
    diagnosis: Optional[Diagnosis] = None
    trace_id: str = Field(..., min_length=1, max_length=100)
    status: TicketStatus = TicketStatus.OPEN
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class IncidentReport(BaseModel):
    """Produced by the Report Generator after a ticket closes."""

    ticket_id: str = Field(..., min_length=1, max_length=100)
    timeline: list[str] = Field(default_factory=list)
    root_cause: str = Field(..., min_length=1, max_length=1000)
    actions_taken: list[str] = Field(default_factory=list)
    approver: str = Field(..., max_length=100)
    resolution_time: str = Field(..., max_length=100)
    follow_ups: list[str] = Field(default_factory=list)
    trace_id: str = Field(..., min_length=1, max_length=100)


# --------------------------------------------------------------------------- #
# Mock-environment data schemas
# --------------------------------------------------------------------------- #
class LogEntry(BaseModel):
    """A single log line served by the mock monitoring API."""

    model_config = ConfigDict(extra="allow")

    timestamp: str = Field(..., min_length=1, max_length=40)
    level: str = Field(..., min_length=1, max_length=20)
    service: str = Field(..., min_length=1, max_length=100)
    message: str = Field(..., min_length=1, max_length=2000)


class MetricSample(BaseModel):
    timestamp: str = Field(..., min_length=1, max_length=40)
    value: float


class Metric(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    unit: str = Field("", max_length=20)
    samples: list[MetricSample] = Field(default_factory=list)


class Deploy(BaseModel):
    id: str = Field(..., min_length=1, max_length=100)
    service: str = Field(..., min_length=1, max_length=100)
    version: str = Field(..., min_length=1, max_length=100)
    commit: str = Field("", max_length=100)
    status: str = Field("succeeded", max_length=50)
    started_at: str = Field(..., min_length=1, max_length=40)
    finished_at: Optional[str] = Field(None, max_length=40)
    author: str = Field("", max_length=100)


class RosterMember(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    role: str = Field(..., min_length=1, max_length=100)
    skills: list[str] = Field(default_factory=list)
    available: bool = True
    on_call: bool = False
    email: Optional[str] = Field(None, max_length=200)
    phone: Optional[str] = Field(None, max_length=50)


class Roster(BaseModel):
    default_on_call_lead: str = Field(..., min_length=1, max_length=100)
    members: list[RosterMember] = Field(default_factory=list)


class ScenarioFile(BaseModel):
    """Shape of a mock scenario file (mock_env/scenarios/*.json)."""

    id: str = Field(..., min_length=1, max_length=100)
    name: str = Field(..., min_length=1, max_length=200)
    alert: Alert
    logs: list[LogEntry] = Field(default_factory=list)
    metrics: list[Metric] = Field(default_factory=list)
    deploys: list[Deploy] = Field(default_factory=list)
    roster: Optional[Roster] = None  # optional per-scenario override (EVAL-009)


# --------------------------------------------------------------------------- #
# Mock ticketing API request schemas
# --------------------------------------------------------------------------- #
class TicketCreate(BaseModel):
    """Request body for POST /tickets. ticket_id is generated if omitted."""

    ticket_id: Optional[str] = Field(None, max_length=100)
    title: str = Field(..., min_length=1, max_length=200)
    severity: Severity
    assignee: str = Field("", max_length=100)
    diagnosis: Optional[Diagnosis] = None
    trace_id: str = Field("", max_length=100)
    status: TicketStatus = TicketStatus.OPEN


class TicketUpdate(BaseModel):
    """Request body for PATCH /tickets/{ticket_id}. All fields optional."""

    title: Optional[str] = Field(None, max_length=200)
    severity: Optional[Severity] = None
    assignee: Optional[str] = Field(None, max_length=100)
    diagnosis: Optional[Diagnosis] = None
    trace_id: Optional[str] = Field(None, max_length=100)
    status: Optional[TicketStatus] = None


# --------------------------------------------------------------------------- #
# Approval API key schemas
# --------------------------------------------------------------------------- #
class ApproverKey(BaseModel):
    """An API key for the approval endpoint, mapped to an identity and role."""

    key_hash: str = Field(..., min_length=1, max_length=200)
    identity: str = Field(..., min_length=1, max_length=100)
    role: ApproverRole


class ApproveRequest(BaseModel):
    """Request body for approving a proposal."""

    approver: str = "human"


class RejectRequest(BaseModel):
    """Request body for rejecting a proposal."""

    approver: str = "human"


# --------------------------------------------------------------------------- #
# Tool result wrapper (Guard-processed)
# --------------------------------------------------------------------------- #
class ToolResult(BaseModel):
    """A tool result that has been processed by the Input Guard.

    The raw tool output is sanitized: secrets redacted, injection flagged and
    replaced with a marker + hash. The original is never returned to a model.
    """

    data: Any
    injection_flags: list[str] = Field(default_factory=list)
    redacted: bool = False


# --------------------------------------------------------------------------- #
# Rate limiting config
# --------------------------------------------------------------------------- #
class RateLimitConfig(BaseModel):
    """Global rate limit configuration for model calls."""

    max_calls_per_minute: int = 30
    burst_allowance: int = 5


# --------------------------------------------------------------------------- #
# Agent identity / toolbox
# --------------------------------------------------------------------------- #
class AgentIdentity(BaseModel):
    """Identity of an agent or system component for audit logging."""

    name: str
    is_system: bool = False
