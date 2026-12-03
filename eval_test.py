#!/usr/bin/env python3
# Load .env file for environment variables
from dotenv import load_dotenv
load_dotenv()

from app.pipeline import Pipeline
from app.mock_env import MockEnv
from app.tools import build_default_registry, DIAGNOSIS_AGENT, TICKET_CREATOR
from app.tools.audit import AuditLogger
from app.llm import LLMClient
from app.agents.classifier import ClassifierAgent
from app.agents.diagnosis import DiagnosisAgent
from app.agents.ticket_creator import TicketCreatorAgent
from app.approval import ApprovalGate, ApprovalStore, SystemClock, ApproverKeyStore
from app.tools.actions import execute_action
from app.schemas import Severity, TicketCreate

# Build the full pipeline with real NIM
env = MockEnv()
audit_logger = AuditLogger("audit.jsonl")
llm = LLMClient(audit_logger=audit_logger)

# Create approver keys for testing
approver_keys = ApproverKeyStore()
approver_keys.add_key("test-engineer-key", "alex", "engineer")
approver_keys.add_key("test-lead-key", "priya", "lead")

# Build pipeline with all components
pipeline = Pipeline(
    env=env,
    llm=llm,
    approver_keys=approver_keys,
)

# Replace HTTP-backed tools with in-memory mocks
ROSTER = {
    "default_on_call_lead": "Priya Nair",
    "members": [
        {"name": "Alex Kim", "skills": ["database"], "available": True, "on_call": True},
        {"name": "Dana Patel", "skills": ["database"], "available": True, "on_call": True},
    ],
}

TICKET = {
    "ticket_id": "TKT-0001",
    "title": "test",
    "severity": "High",
    "assignee": "Alex Kim",
    "trace_id": "trace-1",
    "status": "open",
}

RUNBOOK_CONTENT = (
    "# Runbook: Database connection pool exhausted\n"
    "Escalate to: Database on-call engineer; on-call lead if the pool stays saturated.\n"
    "Safe actions: Restart a single api service instance.\n"
)

MOCK_TOOLS = {
    "search_runbooks": lambda **kwargs: [
        {"runbook_id": "db-connection-pool", "title": "DB pool", "score": 3,
         "content": RUNBOOK_CONTENT}
    ],
    "get_oncall_roster": lambda **kwargs: ROSTER,
    "create_ticket": lambda **kwargs: {**TICKET, **kwargs.get("ticket_data", {})},
    "page_oncall": lambda **kwargs: {"status": "paged"},
    "get_logs": lambda **kwargs: [
        {"timestamp": "2024-01-15T10:00:00Z", "level": "ERROR", "message": "connection pool exhausted", "service": "api"}
    ],
    "get_metrics": lambda **kwargs: {
        "db_connections_pct": 93,
        "cpu_pct": 45,
        "memory_pct": 60
    },
    "get_recent_deploys": lambda **kwargs: [
        {"version": "v1.4.2", "service": "api", "timestamp": "2024-01-15T09:30:00Z"}
    ],
}

for name, func in MOCK_TOOLS.items():
    entry = pipeline.registry._entries.get(name)
    if entry is not None:
        entry.func = func
    else:
        print(f"Tool not found: {name}")

# Test EVAL-001
print("=== EVAL-001 ===")
result = pipeline.run({
    "service": "api",
    "message": "too many connections",
    "db_connections_pct": 93
}, scenario_id="EVAL-001")
print(f"Ticket: {result['ticket']['ticket_id']}")
print(f"Severity: {result['ticket']['severity']}")
print(f"Runbook: {result['ticket']['diagnosis']['runbook_id']}")
print(f"Root cause: {result['ticket']['diagnosis']['root_cause_category']}")
print(f"Proposals: {len(result['ticket']['diagnosis']['proposed_actions'])}")
for p in result['ticket']['diagnosis']['proposed_actions']:
    print(f"  - {p['action_type']} on {p['target']} ({p['status']})")