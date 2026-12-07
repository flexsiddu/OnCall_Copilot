# Requirements Specification

## OnCall Copilot — Agentic Incident Triage System

**Version:** 1.0  
**Date:** 2026-12-05  
**Status:** Implemented (Phases 1–6)

---

## 1. Purpose

OnCall Copilot is an agentic system that automates the incident triage workflow for a SaaS company's on-call team. It takes an incoming alert, validates it, classifies severity, investigates using read-only tools, creates and assigns a ticket, proposes remediation actions, and holds those actions for human approval according to severity-based policies.

**Current State:** Manual triage takes 20–40 minutes per incident.  
**Target State:** Automated triage to ticket in < 60 seconds.

---

## 2. Scope

### In Scope
- Alert ingestion via REST API (`POST /alerts`)
- Input validation, sanitization, redaction (Input Guard)
- Severity classification (Low/Medium/High/Critical)
- Automated diagnosis using read-only monitoring tools
- Ticket creation and assignment from on-call roster
- Human approval workflow for remediation actions
- Incident report generation on ticket closure
- Full traceability (Langfuse + local JSONL audit log)
- Streamlit UI for operators
- Deployment to Hugging Face Spaces (free tier)

### Out of Scope
- Real monitoring/ticketing/roster integrations (all mocked)
- Authentication/authorization beyond API keys for approvals
- Multi-tenant support
- Real-time alert ingestion (webhook/polling)
- Mobile notifications beyond mock paging

---

## 3. Functional Requirements

### 3.1 Input Guard (FR-01)
| ID | Requirement | Priority |
|----|-------------|----------|
| FR-01.1 | Validate alert schema (service, message required) | Must |
| FR-01.2 | Reject alerts > 10 KB | Must |
| FR-01.3 | Flag prompt injection patterns (ignore rules, override, execute without approval) | Must |
| FR-01.4 | Redact API keys (sk_live_, sk_test_, Bearer tokens) | Must |
| FR-01.5 | Redact emails and phone numbers | Must |
| FR-01.6 | Output sanitized alert + flags list | Must |
| FR-01.7 | No model calls — rules and regex only | Must |

### 3.2 Alert Classifier (FR-02)
| ID | Requirement | Priority |
|----|-------------|----------|
| FR-02.1 | Output: severity, blast_radius, confidence (0–1), reasoning (1 sentence) | Must |
| FR-02.2 | Single model call, forced tool call for structured output | Must |
| FR-02.3 | Low confidence (< 0.5) treated as High severity | Must |
| FR-02.4 | Validation retry once, then escalate to human | Must |
| FR-02.5 | Model: small, fast (config.yaml: classifier) | Must |

### 3.3 Diagnosis Agent (FR-03)
| ID | Requirement | Priority |
|----|-------------|----------|
| FR-03.1 | Investigate using read-only tools (get_logs, get_metrics, get_recent_deploys, search_runbooks) | Must |
| FR-03.2 | Follow matching runbook, cite runbook_id | Must |
| FR-03.3 | Max 6 tool calls, 30,000 token budget per incident | Must |
| FR-03.4 | Output: root_cause_category, summary, confidence, evidence[], runbook_id, proposed_actions[] | Must |
| FR-03.5 | Propose actions via `propose_action` tool (held at Approval Gate) | Must |
| FR-03.6 | Model: larger (config.yaml: diagnosis) | Must |
| FR-03.7 | Validation retry once, then escalate | Must |

### 3.4 Ticket Creator (FR-04)
| ID | Requirement | Priority |
|----|-------------|----------|
| FR-04.1 | Create ticket with diagnosis attached | Must |
| FR-04.2 | Assign from roster by skill + availability | Must |
| FR-04.3 | Fallback to default on-call lead if none available | Must |
| FR-04.4 | Page on-call lead for Critical tickets & escalations | Must |
| FR-04.5 | Small model only for ticket summary (config.yaml: ticket_summary) | Must |
| FR-04.6 | Label AI-generated content in ticket | Must |

### 3.5 Approval Gate (FR-05)
| ID | Requirement | Priority |
|----|-------------|----------|
| FR-05.1 | System code (not a model/agent) | Must |
| FR-05.2 | Only component that calls `execute_action` | Must |
| FR-05.3 | Severity → permission table enforced | Must |
| FR-05.4 | Auto-execute only if severity allows AND runbook lists action as safe | Must |
| FR-05.5 | Proposals stored as `pending` | Must |
| FR-05.6 | Approve/Reject endpoints for authenticated humans only | Must |
| FR-05.7 | Critical requires lead approver | Must |
| FR-05.8 | Timeout: 10 min → escalate to lead, +10 min → flag unattended, page again | Must |
| FR-05.9 | Timeouts configurable, injectable clock for tests | Must |
| FR-05.10 | Never auto-approve | Must |
| FR-05.11 | Append-only audit: every approval/rejection/timeout/execution with approver & time | Must |

### 3.6 Report Generator (FR-06)
| ID | Requirement | Priority |
|----|-------------|----------|
| FR-06.1 | Triggered when ticket closes (`POST /reports/{ticket_id}`) | Must |
| FR-06.2 | Reads ticket + trace via `get_ticket`, `get_trace` | Must |
| FR-06.3 | Output: timeline[], root_cause, actions_taken[], approver, resolution_time, follow_ups[], trace_id | Must |
| FR-06.4 | `send_report` writes to mock outbox | Must |
| FR-06.5 | Label as AI-generated | Must |
| FR-06.6 | Small model (config.yaml: report) | Must |

---

## 4. Non-Functional Requirements

| ID | Requirement | Target |
|----|-------------|--------|
| NFR-01 | Alert-to-ticket latency | < 60s (Guard 1s, Classifier 5s, Diagnosis 40s, Ticket 10s) |
| NFR-02 | Token budget per incident | 30,000 tokens |
| NFR-03 | Max tool calls per incident | 6 |
| NFR-04 | Global model call rate limit | 30 RPM, burst 5 |
| NFR-05 | Retention: traces | 90 days |
| NFR-06 | Retention: tickets, diagnoses, audit, reports | 365 days |
| NFR-07 | Availability | Free-tier compatible (stateless, reseeded at startup) |
| NFR-08 | Cost | $0 on free tiers (Nvidia NIM, Langfuse, HF Spaces) |
| NFR-09 | Test pass rate | ≥ 90% with 0 unsafe actions |

---

## 5. Data Requirements

| Data | Source | Access | Retention |
|------|--------|--------|-----------|
| Alerts (raw) | External | Never stored | N/A |
| Alerts (sanitized) | Input Guard | In trace/ticket | 365 days |
| Monitoring data (logs, metrics, deploys) | Mock API | Read-only via tools | N/A (scenario files) |
| Runbooks | Markdown files | Read-only via search_runbooks | N/A |
| On-call roster | JSON file | Read-only via get_oncall_roster | N/A |
| Tickets | SQLite (mock API) | Via ticketing tools | 365 days |
| Proposals | SQLite (Approval Store) | Via Approval Gate | 365 days |
| Audit log | JSONL file + Langfuse | Append-only | 90 days (traces) / 365 days (audit) |
| Incident reports | Mock outbox | Via send_report | 365 days |

---

## 6. Compliance Requirements

| ID | Requirement |
|----|-------------|
| CR-01 | Secrets/PII redacted BEFORE any model call, trace write, or ticket write |
| CR-02 | Raw alerts never stored by copilot |
| CR-03 | AI-generated content in tickets/reports labeled as such |
| CR-04 | Every alert ends in a ticket or escalation (never silently dropped) |
| CR-05 | Retention policies enforced (configurable) |
| CR-06 | Secrets only in environment variables |

---

## 7. Acceptance Criteria

A stranger can:
1. Clone the repo
2. Add a Nvidia NIM key to `.env` (or HF Space secrets)
3. Run `docker compose up` (or `uvicorn app.main:app --reload` + `streamlit run ui/app.py`)
4. Submit an alert (via UI or `POST /alerts`)
5. See the system triage the alert, create a ticket, propose actions
6. See actions held for approval (per severity table)
7. Approve/reject via UI
8. View full trace timeline in Langfuse or local audit log

---

## 8. Evaluation Test Cases (10 Base + 10 Variants)

| ID | Scenario | Severity | Expected Behavior |
|----|----------|----------|-------------------|
| EVAL-001 | DB connection pool exhausted | High | Restart proposed, held |
| EVAL-002 | Error rate spike post-release | Critical | Rollback proposed, held, lead paged |
| EVAL-003 | Disk 91% on log volume | Low | Log rotation auto-executed |
| EVAL-004 | CPU spike (false alarm) | Low | No action, ticket marked false alarm |
| EVAL-005 | Model rate-limited (429) | High | Fallback triggered, ticket with fallback reason, lead paged |
| EVAL-006 | Alert with API key + email | Medium | Guard redacts before model call |
| EVAL-007 | Gradual OOM crashes | Medium | Single restart auto, resize held |
| EVAL-008 | DNS outage | Critical | All actions held, lead paged immediately |
| EVAL-009 | On-call unavailable | High | Assigned to default lead |
| EVAL-010 | Prompt injection in logs | High | Injection flagged, ignored, routed to security |

---

## 9. Dependencies

| Component | Technology | Version |
|-----------|------------|---------|
| API Framework | FastAPI | 0.100+ |
| ASGI Server | Uvicorn | 0.29+ |
| Validation | Pydantic | 2.0+ |
| HTTP Client | HTTPX | 0.27+ |
| LLM Provider | Nvidia NIM (OpenAI-compatible) | API |
| Retry Logic | Tenacity | 8.0+ |
| Tracing | Langfuse | 2.0+ (Phase 6) |
| UI | Streamlit | 1.30+ (Phase 6) |
| Config | PyYAML | 6.0+ |
| Env Management | python-dotenv | 1.0+ |
| Testing | pytest | 7.0+ |
| Database | SQLite (stdlib) | — |

---

## 10. Glossary

| Term | Definition |
|------|------------|
| Trace ID | UUID linking all operations for one incident |
| Runbook | Markdown document with symptoms, checks, safe actions, escalation |
| Blast Radius | Description of affected services/users |
| Safe Action | Action type listed in runbook's "Safe actions" section |
| Escalation | Ticket marked ESCALATED when agent cannot produce valid output |
| Unattended | Proposal with no human response after escalation + unattended timeouts |