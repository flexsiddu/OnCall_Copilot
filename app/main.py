"""OnCall Copilot FastAPI application.

Phase 1 wires up the mock environment (monitoring, roster, ticketing). Later
phases add POST /alerts, tickets, approvals and the pipeline. Run with:

    uvicorn app.main:app --reload
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Query

from . import mock_env
from .pipeline import Pipeline


def create_app(env: mock_env.MockEnv | None = None) -> FastAPI:
    """Build the FastAPI app, seeding the mock environment from files."""
    if env is None:
        env = mock_env.MockEnv()

    app = FastAPI(
        title="OnCall Copilot",
        description="Agentic incident-triage system. Phase 1: mock environment.",
        version="0.1.0",
    )
    app.include_router(mock_env.build_router(env))

    @app.get("/health", tags=["system"])
    def health() -> dict[str, object]:
        return {
            "status": "ok",
            "scenarios": len(env.scenarios),
            "roster_members": len(env.roster.get("members", [])),
        }

    pipeline = Pipeline(env=env)

    @app.post("/alerts", tags=["triage"])
    def post_alert(alert: dict[str, Any], scenario_id: str | None = Query(default=None)):
        """Run the triage pipeline for an alert and return the ticket + trace_id."""
        return pipeline.run(alert, scenario_id=scenario_id)

    return app


app = create_app()
