"""OnCall Copilot FastAPI application.

Wires the mock environment (monitoring, roster, ticketing), the triage
pipeline, the Approval Gate (human approve/reject endpoints) and the Report
Generator. Run with:

    uvicorn app.main:app --reload
"""

from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from typing import Any

# Load .env file for environment variables (NVIDIA_API_KEY, etc.)
from dotenv import load_dotenv
load_dotenv()

from fastapi import Body, FastAPI, Header, HTTPException, Query, Request
from pydantic import BaseModel

from . import mock_env
from .approval import (
    ApprovalGate, ApprovalStore, ApprovalSweeper, ApproverKeyStore,
    ProposalStatus, SystemClock, FakeClock
)
from .agents.report_generator import AI_LABEL, ReportGeneratorAgent
from .pipeline import Pipeline
from .schemas import Severity, TicketCreate, TicketStatus
from .tools.actions import execute_action
from .llm import get_global_rate_limiter
from .tracing import get_tracer


class AlertRateLimiter:
    """Token bucket rate limiter for /alerts endpoint per client IP."""

    def __init__(
        self,
        max_requests_per_minute: int = 30,
        burst_allowance: int = 5,
    ) -> None:
        self.max_requests_per_minute = max_requests_per_minute
        self.burst_allowance = burst_allowance
        self._buckets: dict[str, tuple[float, float]] = {}  # ip -> (tokens, last_refill)

    def _refill(self, ip: str) -> float:
        now = time.monotonic()
        tokens, last_refill = self._buckets.get(ip, (float(self.burst_allowance), now))
        elapsed = now - last_refill
        refill_rate = self.max_requests_per_minute / 60.0
        tokens = min(self.burst_allowance, tokens + elapsed * refill_rate)
        self._buckets[ip] = (tokens, now)
        return tokens

    def acquire(self, ip: str) -> bool:
        """Try to acquire a token for the given IP. Returns True if allowed."""
        tokens = self._refill(ip)
        if tokens >= 1.0:
            self._buckets[ip] = (tokens - 1.0, self._buckets[ip][1])
            return True
        return False


# Global rate limiter for /alerts endpoint
_alerts_rate_limiter: AlertRateLimiter | None = None


class ApproveRequest(BaseModel):
    approver: str = "human"


class RejectRequest(BaseModel):
    approver: str = "human"


def _load_approval_timeouts() -> tuple[int, int]:
    """Read the configurable approval durations from config.yaml."""
    import yaml
    from pathlib import Path

    config_path = Path(__file__).resolve().parent.parent / "config.yaml"
    with open(config_path, "r", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh) or {}
    timeouts = cfg.get("timeouts", {})
    return (
        int(timeouts.get("approval_escalation_seconds", 600)),
        int(timeouts.get("approval_unattended_seconds", 600)),
    )


def _load_approver_keys() -> ApproverKeyStore:
    """Load approver API keys from environment variables.

    Expected format:
    APPROVER_KEY_<NAME>=<raw_key>:<role>
    e.g. APPROVER_KEY_ALEX=abc123:engineer
         APPROVER_KEY_PRIYA=def456:lead
    """
    import os
    store = ApproverKeyStore()
    for key, value in os.environ.items():
        if key.startswith("APPROVER_KEY_"):
            identity = key[len("APPROVER_KEY_"):].lower()
            try:
                raw_key, role_str = value.split(":", 1)
                role = {"engineer": "engineer", "lead": "lead"}.get(role_str.lower())
                if role:
                    store.add_key(raw_key, identity, role)
            except ValueError:
                pass  # Invalid format, skip
    return store


# Global semaphore for /alerts endpoint concurrency control
_alerts_semaphore: Any = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Application lifespan handler."""
    global _alerts_semaphore
    import asyncio
    # Semaphore to limit concurrent /alerts requests
    _alerts_semaphore = asyncio.Semaphore(10)
    # Start the approval sweeper in background
    yield
    # Cleanup on shutdown
    # Note: In production, properly stop the sweeper


def create_app(
    env: mock_env.MockEnv | None = None,
    *,
    pipeline: Pipeline | None = None,
    report_generator: Any = None,
    approval_store: ApprovalStore | None = None,
    approval_gate: ApprovalGate | None = None,
) -> FastAPI:
    """Build the FastAPI app, seeding the mock environment from files.

    Components can be injected for testing (e.g. a pipeline whose tools are
    stubbed so no network is required).
    """
    import asyncio
    global _alerts_semaphore
    _alerts_semaphore = asyncio.Semaphore(10)

    if env is None:
        env = mock_env.MockEnv()

    app = FastAPI(
        title="OnCall Copilot",
        description="Agentic incident-triage system.",
        version="0.3.0",
        lifespan=lifespan,
    )
    app.include_router(mock_env.build_router(env))

    # Load approver keys from environment
    approver_keys = _load_approver_keys()

    # Initialize per-IP rate limiter for /alerts endpoint
    global _alerts_rate_limiter
    _alerts_rate_limiter = AlertRateLimiter(
        max_requests_per_minute=30,
        burst_allowance=5,
    )

    # ------------------------------------------------------------------ #
    # Pipeline
    # ------------------------------------------------------------------ #

    # Initialize Langfuse tracer
    tracer = get_tracer()

    if pipeline is None:
        pipeline = Pipeline(env=env, approver_keys=approver_keys, tracer=tracer)

    # Report Generator: runs when a ticket is closed (triggered via
    # POST /reports/{ticket_id}).
    if report_generator is None:
        report_generator = ReportGeneratorAgent(pipeline.llm, registry=pipeline.registry)

    # Approval Gate: system code. Shares the pipeline's env for execution and
    # paging; a store can be injected so tests inspect proposals/audit.
    if approval_store is None:
        approval_store = ApprovalStore(db_path=":memory:")

    if approval_gate is None:
        escalation_seconds, unattended_seconds = _load_approval_timeouts()

        def page_lead(target: str, reason: str) -> dict[str, Any]:
            """Page the on-call lead by creating a paging ticket in the mock env."""
            return env.tickets.create_ticket(
                TicketCreate(
                    title=f"PAGE: {target} - {reason}",
                    severity=Severity.CRITICAL,
                    assignee=target,
                    trace_id="",
                    status=TicketStatus.OPEN,
                )
            )

        approval_gate = ApprovalGate(
            store=approval_store,
            clock=SystemClock(),
            default_lead=env.roster.get("default_on_call_lead", "on-call lead"),
            execute_fn=lambda action_type, target, runbook_id=None: execute_action(
                action_type=action_type,
                target=target,
                runbook_id=runbook_id,
                env=env,
            ),
            page_fn=page_lead,
            escalation_seconds=escalation_seconds,
            unattended_seconds=unattended_seconds,
            approver_keys=approver_keys,
        )
        # Start the background sweeper
        approval_gate.start_sweeper(interval_seconds=30)

    gate = approval_gate

    @app.get("/health", tags=["system"])
    def health() -> dict[str, object]:
        return {
            "status": "ok",
            "scenarios": len(env.scenarios),
            "roster_members": len(env.roster.get("members", [])),
        }

    @app.post("/alerts", tags=["triage"])
    async def post_alert(
        request: Request,
        body: dict[str, Any] = Body(...),
    ):
        """Run the triage pipeline for an alert and return the ticket + trace_id.

        Expected JSON body:
            {
                "alert": { ... alert fields ... },
                "scenario_id": "EVAL-001"   # optional
            }

        Rate limited by global semaphore (max 10 concurrent) and per-IP rate limiter.
        """
        alert = body.get("alert", body)  # fallback: treat whole body as alert
        scenario_id = body.get("scenario_id")

        global _alerts_semaphore, _alerts_rate_limiter
        
        # Per-IP rate limiting
        client_ip = request.client.host if request.client else "unknown"
        if _alerts_rate_limiter and not _alerts_rate_limiter.acquire(client_ip):
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded for {client_ip}. Max {_alerts_rate_limiter.max_requests_per_minute} requests/minute."
            )
        
        async with _alerts_semaphore:
            # pipeline.run() performs blocking HTTP calls to the mock API
            # (same server), so run it in a worker thread to avoid blocking
            # the asyncio event loop (which would deadlock on /roster etc.).
            return await asyncio.to_thread(pipeline.run, alert, scenario_id=scenario_id)

    # ------------------------------------------------------------------ #
    # Approval Gate (human-only endpoints, per-approver API keys with hmac).
    # Agents have no route to these: no tool is registered for them.
    # ------------------------------------------------------------------ #

    def _require_api_key(x_api_key: str | None = Header(default=None)) -> tuple[str, str]:
        """Verify API key and return (identity, role)."""
        if x_api_key is None:
            raise HTTPException(status_code=401, detail="Missing approval API key")
        approver_key = gate.approver_keys.verify_key(x_api_key)
        if approver_key is None:
            raise HTTPException(status_code=401, detail="Invalid approval API key")
        return approver_key.identity, approver_key.role.value

    @app.get("/approvals/{proposal_id}", tags=["approvals"])
    def get_proposal(proposal_id: str, _: tuple = __import__("fastapi").Depends(_require_api_key)) -> dict[str, Any]:
        proposal = gate.store.get_proposal(proposal_id)
        if proposal is None:
            raise HTTPException(status_code=404, detail=f"Proposal not found: {proposal_id}")
        return proposal.model_dump(mode="json")

    @app.get("/approvals", tags=["approvals"])
    def list_proposals(
        ticket_id: str | None = Query(default=None),
        status: str | None = Query(default=None),
        _: tuple = __import__("fastapi").Depends(_require_api_key),
    ) -> list[dict[str, Any]]:
        proposal_status = ProposalStatus(status) if status else None
        return [
            p.model_dump(mode="json")
            for p in gate.store.list_proposals(ticket_id=ticket_id, status=proposal_status)
        ]

    @app.get("/approvals/audit", tags=["approvals"])
    def list_audit(proposal_id: str | None = Query(default=None), _: tuple = __import__("fastapi").Depends(_require_api_key)):
        return [
            r.model_dump(mode="json")
            for r in gate.store.list_audit(proposal_id=proposal_id)
        ]

    @app.post("/approvals/{proposal_id}/approve", tags=["approvals"])
    def approve_proposal(
        proposal_id: str,
        request: ApproveRequest = ApproveRequest(),
        x_api_key: str | None = Header(default=None),
    ) -> dict[str, Any]:
        """Approve a pending proposal and execute it (humans only)."""
        identity, role = _require_api_key(x_api_key)
        try:
            proposal = gate.approve(proposal_id, x_api_key)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return proposal.model_dump(mode="json")

    @app.post("/approvals/{proposal_id}/reject", tags=["approvals"])
    def reject_proposal(
        proposal_id: str,
        request: RejectRequest = RejectRequest(),
        x_api_key: str | None = Header(default=None),
    ) -> dict[str, Any]:
        """Reject a pending proposal without executing it (humans only)."""
        identity, role = _require_api_key(x_api_key)
        try:
            proposal = gate.reject(proposal_id, x_api_key)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return proposal.model_dump(mode="json")

    @app.post("/approvals/check-timeouts", tags=["approvals"])
    def check_timeouts(x_api_key: str | None = Header(default=None)):
        """Manually trigger timeout evaluation (humans only)."""
        identity, role = _require_api_key(x_api_key)
        changed = gate.check_timeouts()
        return {
            "changed": [p.model_dump(mode="json") for p in changed],
            "count": len(changed),
        }

    # ------------------------------------------------------------------ #
    # Report Generator (triggered when a ticket closes).
    # ------------------------------------------------------------------ #

    @app.post("/reports/{ticket_id}", tags=["reports"])
    def generate_report(
        ticket_id: str, trace_id: str | None = Query(default=None)
    ) -> dict[str, Any]:
        """Build and send an incident report for a closed ticket."""
        try:
            report, send_result = report_generator.run(
                trace_id=trace_id or "", ticket_id=ticket_id
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        except Exception as exc:  # noqa: BLE001 -- never drop the report silently
            raise HTTPException(
                status_code=500, detail=f"report generation failed: {exc}"
            )
        report_dict = report.model_dump(mode="json")
        report_dict["ai_generated"] = True
        report_dict["label"] = AI_LABEL
        return {
            "report": report_dict,
            "send": send_result,
        }

    return app


# App is created by the entry point (uvicorn) or by tests via create_app().
# Do not create at import time to avoid environment dependencies.
app = None  # type: ignore
