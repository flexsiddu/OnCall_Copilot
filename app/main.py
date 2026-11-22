"""OnCall Copilot FastAPI application.

Phase 1 wires up the mock environment (monitoring, roster, ticketing). Later
phases add POST /alerts, tickets, approvals and the pipeline. Run with:

    uvicorn app.main:app --reload
"""

from __future__ import annotations

from fastapi import FastAPI

from . import mock_env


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

    return app


app = create_app()
