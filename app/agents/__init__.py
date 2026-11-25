"""Agents for OnCall Copilot.

Each agent is a small, focused class that uses the :class:`app.llm.LLMClient`
and produces a validated Pydantic output. Agents never touch the database --
they reach data only through the tool registry.
"""

from __future__ import annotations

class AgentEscalation(Exception):
    """Raised by an agent when it cannot produce a valid output and the
    incident must be escalated to a human (an escalated ticket is created
    by the pipeline)."""
