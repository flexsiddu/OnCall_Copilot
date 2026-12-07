# Architecture Specification

## OnCall Copilot — System Architecture

**Version:** 1.0  
**Date:** 2026-12-05

---

## 1. Overview

OnCall Copilot follows a **pipeline architecture** with distinct stages, each implemented as a separate module. The system is built as a plain Python pipeline (no agent framework) with clear boundaries between components.

```
┌─────────────────────────────────────────────────────────────────────────────┐
│                           ONCALL COPILOT ARCHITECTURE                       │
├─────────────────────────────────────────────────────────────────────────────┤
│                                                                             │
│  ┌──────────┐    ┌──────────────┐    ┌────────────────┐    ┌────────────┐  │
│  │  Alert   │───▶│ Input Guard  │───▶│  Classifier    │───▶│ Diagnosis  │  │
│  │  Source  │    │ (validate,   │    │ (severity,     │    │  Agent     │  │
│  │          │    │  redact,     │    │  confidence)   │    │ (investi-  │  │
│  │          │    │  flag inj.)  │    │                │    │  gate)     │  │
│  └──────────┘    └──────────────┘    └────────────────┘    └─────┬──────┘  │
│                                                                     │        │
│                    ┌──────────────────────────────────────────────┘        │
│                    ▼                                                       │
│           ┌──────────────────┐     ┌──────────────────┐                   │
│           │  Ticket Creator  │     │  Approval Gate   │                   │
│           │  (assign, page)  │     │  (hold/approve/  │                   │
│           └────────┬─────────┘     │   execute)       │                   │
│                    │               └────────┬─────────┘                   │
│                    │                        │                             │
│                    ▼                        ▼                             │
│           ┌──────────────────────────────────────────┐                   │
│           │           Mock Environment               │                   │
│           │  (Monitoring, Roster, Ticketing, Runbooks)│                  │
│           └──────────────────────────────────────────┘                   │
│                                                                             │
│  ┌──────────────────────────────────────────────────────────────────────┐  │
│  │                    CROSS-CUTTING CONCERNS                            │  │
│  │  ┌─────────────┐  ┌─────────────────┐  ┌─────────────────────────┐  │  │
│  │  │ Langfuse    │  │ Local JSONL     │  │ Config (config.yaml)    │  │  │
│  │  │ Tracing     │  │ Audit Log       │  │ Model IDs, budgets,     │  │  │
│  │  │ (Phase 6)   │  │ (fallback)      │  │ timeouts, retention     │  │  │
│  │  └─────────────┘  └─────────────────┘  └─────────────────────────┘  │  │
│  └──────────────────────────────────────────────────────────────────────┘  │
│                                                                             │
└─────────────────────────────────────────────────────────────────────────────┘
```

---

## 2. Component Details

### 2.1 Input Guard (`app/guard.py`)
- **Type:** Pure Python (no model)
- **Responsibility:** First line of defense
- **Operations:**
  1. Schema validation (Pydantic)
  2. Size limit enforcement (10 KB)
  3. Prompt injection detection (regex patterns)
  4. Secret/PII redaction (API keys, tokens, emails, phones)
- **Output:** `GuardResult` with `sanitized_alert`, `rejected`, `reason`, `flags[]`

### 2.2 Alert Classifier (`app/agents/classifier.py`)
- **Type:** Single-call LLM agent
- **Model:** `config.yaml → models.classifier` (fast, small)
- **Tools:** None
- **Output:** `Classification` via forced `submit_classification` tool call
- **Validation:** Pydantic + retry once → escalate

### 2.3 Diagnosis Agent (`app/agents/diagnosis.py`)
- **Type:** Tool-calling LLM agent (ReAct pattern)
- **Model:** `config.yaml → models.diagnosis` (larger)
- **Tools (allowlisted):**
  - `get_logs`, `get_metrics`, `get_recent_deploys` (monitoring)
  - `search_runbooks` (knowledge)
  - `propose_action` (write, held at Approval Gate)
- **Constraints:** Max 6 tool calls, 30,000 token budget
- **Output:** `Diagnosis` via forced `submit_diagnosis` tool call
- **Runbook adherence:** Must cite `runbook_id`, follow checks

### 2.4 Ticket Creator (`app/agents/ticket_creator.py`)
- **Type:** Hybrid (rules + small model)
- **Model:** `config.yaml → models.ticket_summary` (small)
- **Tools (allowlisted):**
  - `get_oncall_roster` (read)
  - `create_ticket`, `page_oncall` (write)
- **Assignment logic:**
  1. Filter roster by required skill
  2. Select available, on-call member
  3. Fallback to `default_on_call_lead`
- **Paging:** Automatic for Critical severity and escalations

### 2.5 Approval Gate (`app/approval.py`)
- **Type:** System code (no model, no agent)
- **Key principle:** Only component calling `execute_action`
- **Decision logic:**
  ```python
  auto_execute = severity_allows(severity, action_type) AND runbook_lists_safe(action_type, runbook)
  ```
- **State machine:** `pending` → `approved`/`rejected` → `executed` (or `dropped`)
- **Timeouts:** Configurable, injectable `Clock` (tests use `FakeClock`)
- **Audit:** Append-only SQLite table with approver, role, timestamp

### 2.6 Report Generator (`app/agents/report_generator.py`)
- **Type:** Single-call LLM agent
- **Model:** `config.yaml → models.report` (small)
- **Tools (allowlisted):**
  - `get_ticket`, `get_trace` (read)
  - `send_report` (write to mock outbox)
- **Trigger:** `POST /reports/{ticket_id}` when ticket closes
- **Output:** `IncidentReport` via forced `submit_report` tool call

### 2.7 Langfuse Tracer (`app/tracing.py`)
- **Type:** Wrapper around Langfuse SDK
- **Scope:** One trace per incident (`trace_id`)
- **Observations:**
  - Generations: model calls (tokens, latency, fallback)
  - Spans: tool calls (inputs, outputs, latency, guard flags)
  - Spans: agent steps (pipeline stages)
- **Fallback:** Local JSONL audit log (`audit.jsonl`) always active
- **Redaction:** Applied before sending to Langfuse

---

## 3. Data Flow

### 3.1 Alert Triage Pipeline
```
Alert (untrusted)
    │
    ▼
Input Guard
    │  ├─ validates schema
    │  ├─ checks size
    │  ├─ flags prompt injection
    │  └─ redacts secrets/PII
    ▼
Sanitized Alert + Flags
    │
    ▼
Classifier (1 LLM call)
    │  ├─ outputs severity, blast_radius, confidence, reasoning
    │  └─ low confidence → High severity
    ▼
Classification
    │
    ▼
Diagnosis Agent (≤6 tool calls)
    │  ├─ get_metrics, get_logs, get_recent_deploys
    │  ├─ search_runbooks (cites runbook_id)
    │  └─ propose_action (held at Approval Gate)
    ▼
Diagnosis + Proposals
    │
    ▼
Ticket Creator
    │  ├─ get_oncall_roster → assign by skill/availability
    │  ├─ create_ticket (with diagnosis attached)
    │  └─ page_oncall if Critical
    ▼
Ticket
    │
    ▼
Approval Gate (per proposal)
    │  ├─ check severity table
    │  ├─ check runbook safe actions
    │  ├─ if both allow → execute_action (auto)
    │  └─ else → store pending, notify approvers
    ▼
Executed Actions + Pending Proposals
    │
    ▼
(On ticket close) Report Generator
    │  ├─ get_ticket, get_trace
    │  └─ send_report to mock outbox
    ▼
Incident Report
```

---

## 4. Tool Registry & Permissions

| Tool | Agent | Access | Approval Required |
|------|-------|--------|-------------------|
| `get_logs` | Diagnosis Agent | Read | No |
| `get_metrics` | Diagnosis Agent | Read | No |
| `get_recent_deploys` | Diagnosis Agent | Read | No |
| `search_runbooks` | Diagnosis Agent | Read | No |
| `get_oncall_roster` | Ticket Creator | Read | No |
| `create_ticket` | Ticket Creator | Write (ticketing only) | No |
| `page_oncall` | Ticket Creator | Write (notify only) | No (auto for Critical) |
| `propose_action` | Diagnosis Agent | Write (proposal only) | Held at Gate |
| `execute_action` | **Approval Gate only** | Write (system changes) | Yes (unless severity+runbook allow) |
| `send_report` | Report Generator | Write (email only) | No |
| `get_ticket` | Report Generator | Read | No |
| `get_trace` | Report Generator | Read | No |

**Enforcement:** `ToolRegistry.call(trace_id, agent, name, **inputs)` raises `PermissionError` if agent not allowlisted. `execute_action` registered with `agent=None` — no agent can call it via registry.

---

## 5. Severity → Permission Matrix

| Severity | Auto-Execute (if runbook allows) | Requires Human Approval |
|----------|-----------------------------------|-------------------------|
| Low | `restart_instance`, `clear_cache`, `rotate_logs`, `archive_logs` | Everything else |
| Medium | `restart_instance` | Rollback, scaling, config changes, etc. |
| High | *(none)* | Every action |
| Critical | *(none)* | Every action + lead paged |

**Additional Rule:** Action must be listed in runbook's "Safe actions" section to auto-execute.

---

## 6. Mock Environment

All external systems are mocked for portability and free-tier deployment:

| Mock Service | Implementation | Data Source |
|--------------|----------------|-------------|
| Monitoring API | FastAPI routes (`/logs`, `/metrics`, `/deploys`) | `mock_env/scenarios/*.json` |
| On-Call Roster | FastAPI route (`/roster`) | `mock_env/roster.json` |
| Ticketing API | FastAPI routes (`/tickets` CRUD) | SQLite (in-memory, reseeded) |
| Runbooks | `search_runbooks` tool | `runbooks/*.md` files |

**Reseed at Startup:** All stores rebuilt from files on container/app start.

---

## 7. Configuration Management

All tunable parameters in `config.yaml`:

```yaml
models:              # Model IDs (never hard-coded)
  primary: ...
  fallback: ...
  classifier: ...
  diagnosis: ...
  ticket_summary: ...
  report: ...

nim:
  base_url: "https://integrate.api.nvidia.com/v1"

budgets:
  token_budget_per_incident: 30000
  max_tool_calls_per_incident: 6

llm:
  max_tokens: {classifier: 1000, ticket_summary: 800, report: 1200, diagnosis: 1500}
  rate_limit_rpm: 30
  retries: 2

timeouts:
  guard_seconds: 1
  classifier_seconds: 15
  diagnosis_per_call: 30
  diagnosis_total: 45
  ticket_and_paging_seconds: 10
  approval_escalation_seconds: 600
  approval_unattended_seconds: 600

retention:
  traces_days: 90
  tickets_days: 365
  diagnoses_days: 365
  audit_days: 365
  reports_days: 365
```

---

## 8. Deployment Architecture (Hugging Face Spaces)

```
┌─────────────────────────────────────────────────────────────┐
│                    HUGGING FACE SPACE                       │
│  ┌─────────────────────────────────────────────────────┐   │
│  │                  DOCKER CONTAINER                    │   │
│  │  ┌──────────────┐  ┌────────────────────────────┐  │   │
│  │  │  FastAPI     │  │  Streamlit (port 7860)     │  │   │
│  │  │  (port 8000) │  │  ──▶ UI calls FastAPI      │  │   │
│  │  └──────────────┘  └────────────────────────────┘  │   │
│  │         │                    │                     │   │
│  │         ▼                    ▼                     │   │
│  │  ┌──────────────────────────────────────────────┐  │   │
│  │  │           Mock Environment (in-process)       │  │   │
│  │  │  Monitoring │ Roster │ Ticketing │ Runbooks  │  │   │
│  │  └──────────────────────────────────────────────┘  │   │
│  └─────────────────────────────────────────────────────┘   │
│                                                             │
│  Secrets (Space Settings, never in repo):                   │
│  NVIDIA_API_KEY, LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY, │
│  APPROVER_KEY_ALEX, APPROVER_KEY_PRIYA                      │
└─────────────────────────────────────────────────────────────┘
```

**Startup Sequence:**
1. Container starts → `docker-entrypoint.sh`
2. Reseed mock environment from files
3. Start FastAPI (background, port 8000)
4. Wait for `/health` endpoint
5. Start Streamlit (foreground, port 7860) — HF Spaces requirement

---

## 9. Security Boundaries

```
┌────────────────────────────────────────────────────────────┐
│                     TRUST BOUNDARIES                       │
├────────────────────────────────────────────────────────────┤
│                                                            │
│  UNTRUSTED                                                 │
│  ────────                                                  │
│  • Raw alert input (external)                              │
│  • Tool outputs from mock APIs (treated as untrusted)      │
│                                                            │
│  TRUSTED (after Input Guard)                               │
│  ─────────────────────                                     │
│  • Sanitized alert                                         │
│  • Classification (validated)                              │
│  • Diagnosis (validated)                                   │
│                                                            │
│  SYSTEM CODE (fully trusted)                               │
│  ─────────────────────                                     │
│  • Input Guard (rules/regex)                               │
│  • Approval Gate (no model)                                │
│  • Tool Registry (permission enforcement)                  │
│  • Pipeline orchestration                                  │
│                                                            │
│  MODEL CALLS (sandboxed)                                   │
│  ─────────────────                                         │
│  • Only via LLMClient with forced tool calls               │
│  • Token budget enforced per trace_id                      │
│  • Outputs validated against Pydantic schemas              │
│  • Fallback model on primary failure                       │
│                                                            │
└────────────────────────────────────────────────────────────┘
```

---

## 10. Observability Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                     TRACE PER INCIDENT                       │
│  trace_id: uuid                                             │
│  ─────────────────────────────────────────────────────      │
│  │  Input Guard (span)                                      │
│  │  ├─ input: raw alert                                     │
│  │  └─ output: sanitized_alert, flags[]                     │
│  │                                                           │
│  │  Classifier (generation)                                 │
│  │  ├─ model: classifier model                              │
│  │  ├─ tokens: prompt/completion/reasoning/total            │
│  │  ├─ latency_ms                                           │
│  │  └─ output: Classification                               │
│  │                                                           │
│  │  Diagnosis Agent (multiple spans + generations)          │
│  │  ├─ step: start                                          │
│  │  ├─ tool: get_metrics (span)                             │
│  │  ├─ tool: get_logs (span)                                │
│  │  ├─ tool: get_recent_deploys (span)                      │
│  │  ├─ tool: search_runbooks (span)                         │
│  │  ├─ tool: propose_action (span)                          │
│  │  ├─ generation: submit_diagnosis                         │
│  │  └─ step: complete                                       │
│  │                                                           │
│  │  Ticket Creator (spans + generation)                     │
│  │  ├─ step: start                                          │
│  │  ├─ tool: get_oncall_roster (span)                       │
│  │  ├─ tool: create_ticket (span)                           │
│  │  ├─ tool: page_oncall (span, if Critical)                │
│  │  ├─ generation: submit_ticket_summary                    │
│  │  └─ step: complete                                       │
│  │                                                           │
│  │  Approval Gate (spans)                                   │
│  │  ├─ evaluate: auto-execute decision                      │
│  │  ├─ execute_action (span, if auto)                       │
│  │  ├─ timeout check (span, periodic)                       │
│  │  └─ approve/reject (span, human)                         │
│  │                                                           │
│  │  Report Generator (spans + generation)                   │
│  │  ├─ tool: get_ticket (span)                              │
│  │  ├─ tool: get_trace (span)                               │
│  │  ├─ generation: submit_report                            │
│  │  └─ tool: send_report (span)                             │
│  │                                                           │
│  └─────────────────────────────────────────────────────      │
└─────────────────────────────────────────────────────────────┘
```

**Dual Write:** Every observation written to both Langfuse (if configured) and local JSONL (`audit.jsonl`).

---

## 11. Failure Modes & Handling

| Failure Point | Detection | Handling |
|---------------|-----------|----------|
| Input Guard rejects | `GuardResult.rejected` | HTTP 400, no further processing |
| Classifier validation fail | Pydantic error | Retry once → escalation ticket |
| Classifier model error | LLMClient exception | Retry with backoff → fallback model → escalation |
| Diagnosis tool call fail | Tool exception | Logged, agent continues with other tools |
| Diagnosis validation fail | Pydantic error | Retry once → escalation ticket |
| Diagnosis budget exceeded | TokenBudgetExceeded | Escalation ticket |
| Ticket Creator fail | Exception | Escalation ticket |
| Approval Gate timeout | Sweeper + FakeClock | Escalate → page lead → flag unattended |
| Report Generator fail | Exception | Logged, HTTP 500, never drops silently |
| Langfuse unavailable | Import/connection error | Graceful degradation to JSONL only |

---

## 12. Testing Strategy

| Layer | Tool | Coverage |
|-------|------|----------|
| Unit | pytest + stubs | Guard, Registry, Approval logic, Schemas |
| Integration | pytest + MockEnv | Full pipeline, tool calls, approval flow |
| Contract | pytest | API endpoints, Pydantic schemas |
| Evaluation | `evals/runner.py` | 10 base cases + 10 variants, pass criteria |
| Fault Injection | `FAULT_INJECT_LLM_429=N` | 429 retry/fallback path (EVAL-005) |

---

## 13. Future Extensibility Points

| Extension Point | Current Implementation | Future Options |
|-----------------|------------------------|----------------|
| Monitoring | Mock API | Datadog, Prometheus, CloudWatch |
| Ticketing | SQLite + FastAPI | Jira, Linear, GitHub Issues |
| Roster | JSON file | PagerDuty, Opsgenie, custom |
| LLM Provider | Nvidia NIM (OpenAI-compatible) | Any OpenAI-compatible endpoint |
| Tracing | Langfuse + JSONL | OTel, custom |
| UI | Streamlit | React, custom dashboard |
| Deployment | HF Spaces (Docker) | K8s, Cloud Run, Fly.io |