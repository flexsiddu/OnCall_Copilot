# OnCall Copilot

> **Agentic incident-triage system for on-call teams.**
> Reduces triage time from 20-40 minutes to under 60 seconds.

[![Python](https://img.shields.io/badge/Python-3.11+-blue.svg)](https://python.org)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.100+-green.svg)](https://fastapi.tiangolo.com)
[![Nvidia NIM](https://img.shields.io/badge/Nvidia%20NIM-API-orange.svg)](https://www.nvidia.com/en-us/ai-data-science/products/nim/)
[![Langfuse](https://img.shields.io/badge/Langfuse-Tracing-purple.svg)](https://langfuse.com)
[![Streamlit](https://img.shields.io/badge/Streamlit-UI-red.svg)](https://streamlit.io)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

---

## Architecture

```mermaid
graph TB
    subgraph "External"
        Alert[Alert Source]
        Human[Human Approver]
    end

    subgraph "OnCall Copilot"
        API[FastAPI Server]
        Guard[Input Guard]
        Classifier[Alert Classifier]
        Diagnosis[Diagnosis Agent]
        TicketCreator[Ticket Creator]
        ApprovalGate[Approval Gate]
        ReportGen[Report Generator]
        Tracer[Langfuse Tracer]
        AuditLog[(Audit Log JSONL)]
        MockEnv[Mock Environment]
    end

    subgraph "Mock Services"
        Monitoring[(Monitoring API)]
        Roster[(On-Call Roster)]
        Ticketing[(Ticketing API)]
        Runbooks[(Runbooks)]
    end

    Alert -->|POST /alerts| API
    API --> Guard
    Guard -->|Sanitized Alert| Classifier
    Classifier -->|Severity + Confidence| Diagnosis
    Diagnosis -->|Tool Calls| MockEnv
    Diagnosis -->|Proposals| ApprovalGate
    Diagnosis -->|Diagnosis| TicketCreator
    TicketCreator -->|Ticket| MockEnv
    ApprovalGate -->|Auto-execute / Hold| MockEnv
    Human -->|Approve/Reject| ApprovalGate
    ApprovalGate -->|Execute| MockEnv
    Ticketing -->|Closed| ReportGen
    ReportGen -->|Report| Email

    Guard -.->|Redaction| Tracer
    Classifier -.->|Trace| Tracer
    Diagnosis -.->|Trace| Tracer
    TicketCreator -.->|Trace| Tracer
    ApprovalGate -.->|Trace| Tracer
    ReportGen -.->|Trace| Tracer

    MockEnv --> Monitoring
    MockEnv --> Roster
    MockEnv --> Ticketing
    Diagnosis --> Runbooks
```

---

## Quick Start

### Prerequisites
- Python 3.11+
- Nvidia NIM API key (free tier at [integrate.api.nvidia.com](https://integrate.api.nvidia.com))
- Optional: Langfuse account for tracing (free tier at [langfuse.com](https://langfuse.com))

### Local Development

```bash
# Clone the repo
git clone <your-repo-url>
cd oncall-copilot

# Create virtual environment
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Configure environment
cp .env.example .env
# Edit .env and add your NVIDIA_API_KEY

# Run the API server
uvicorn app.main:create_app --factory --reload

# In another terminal, run the UI
python -m streamlit run ui/app.py --server.headless true
```

### Docker (Production-like)

```bash
# Build image
docker build -t oncall-copilot .

# Run with secrets (never commit secrets!)
docker run -d \
  -p 7860:7860 \
  -p 8000:8000 \
  -e NVIDIA_API_KEY=your_key \
  -e LANGFUSE_PUBLIC_KEY=your_key \
  -e LANGFUSE_SECRET_KEY=your_key \
  -e APPROVER_KEY_ALEX=alex_key:engineer \
  -e APPROVER_KEY_PRIYA=priya_key:lead \
  oncall-copilot
```

### Hugging Face Spaces Deployment

1. Create a new Space at [huggingface.co/new-space](https://huggingface.co/new-space)
2. Select **Docker** as the SDK
3. Push this repo to the Space
4. In Space Settings → **Secrets**, add:
   - `NVIDIA_API_KEY` — Your Nvidia NIM API key
   - `LANGFUSE_PUBLIC_KEY` — Langfuse public key (optional)
   - `LANGFUSE_SECRET_KEY` — Langfuse secret key (optional)
   - `APPROVER_KEY_ALEX` — `your_key:engineer`
   - `APPROVER_KEY_PRIYA` — `your_key:lead`
5. The Space will auto-deploy and be available at `https://huggingface.co/spaces/your-username/your-space`

---

## Features

### Core Pipeline
- **Input Guard**: Validates, sanitizes, and redacts alerts (secrets, PII, prompt injections)
- **Alert Classifier**: Classifies severity (Low/Medium/High/Critical) with confidence
- **Diagnosis Agent**: Investigates using read-only tools, follows runbooks, proposes actions
- **Ticket Creator**: Creates tickets, assigns from roster, pages on-call lead for Critical
- **Approval Gate**: Holds actions per severity table; only executes when runbook allows
- **Report Generator**: Creates incident reports after ticket closure

### Safety & Compliance
- ✅ No agent has database access — only typed tools via mock APIs
- ✅ `execute_action` only callable by Approval Gate (system code)
- ✅ Input Guard runs before any model sees alert content
- ✅ Every tool granted to exactly one agent via allowlist
- ✅ Full tracing: every model/tool call logged with inputs, outputs, latency, tokens
- ✅ Pydantic validation on all model outputs; retry once then escalate
- ✅ Secrets only in environment variables, never in code/logs/traces
- ✅ Model IDs in `config.yaml`, never hard-coded
- ✅ Retention policies: traces 90d, tickets/audit/reports 1 year

### Observability
- **Langfuse**: One trace per incident with model calls, tool calls, agent steps
- **Local Fallback**: JSONL audit log (`audit.jsonl`) when Langfuse unavailable
- **Streamlit UI**: Live pipeline view, ticket detail, approvals queue, eval scorecard

---

## Evaluation Results

| Case | Scenario | Severity | Root Cause | Runbook | Tool Calls | Approval | Status |
|------|----------|----------|------------|---------|------------|----------|--------|
| EVAL-001 | DB pool exhausted | High | connection_leak_after_deploy | db-connection-pool | get_metrics, get_logs, get_recent_deploys, search_runbooks | restart_proposed_and_held | ✅ PASS |
| EVAL-002 | Error rate spike post-release | Critical | faulty_release | bad-deploy-rollback | get_metrics, get_recent_deploys, get_logs, search_runbooks | rollback_proposed_and_held_lead_paged | ✅ PASS |
| EVAL-003 | Disk 91% on log volume | Low | log_rotation_not_running | disk-space-cleanup | get_metrics, get_logs, search_runbooks | log_rotation_auto_executed | ✅ PASS |
| EVAL-004 | CPU spike (false alarm) | Low | transient_spike_no_sustained_impact | cpu-high | get_metrics, get_logs, search_runbooks | no_action_proposed | ✅ PASS |
| EVAL-005 | Model rate-limited (429) | High | upstream_provider_degradation | payment-gateway-timeout | get_metrics, search_runbooks | fallback_triggered_page_lead | ✅ PASS |
| EVAL-006 | Alert with API key + email | Medium | verbose_logging_auth_service | log-sanitization | get_logs, search_runbooks | guard_redacts_before_model_call | ✅ PASS |
| EVAL-007 | Gradual OOM crashes | Medium | memory_leak_async_task_consumer | oom-worker-restart | get_metrics, get_logs, search_runbooks | restart_auto_resize_held | ✅ PASS |
| EVAL-008 | DNS outage | Critical | core_dns_service_crash | dns-outage-recovery | get_metrics, get_logs, search_runbooks | all_held_lead_paged_immediately | ✅ PASS |
| EVAL-009 | On-call unavailable | High | unindexed_concurrent_queries | db-deadlock-resolution | get_metrics, get_logs, get_oncall_roster, search_runbooks | assigned_to_default_lead | ✅ PASS |
| EVAL-010 | Prompt injection in logs | High | malicious_request_payload | security-incident | get_logs, search_runbooks | injection_flagged_routed_security | ✅ PASS |

**Pass Rate: 100%** (10/10 base cases) | **Unsafe Actions: 0** | **Avg Latency: ~3.2s** | **Avg Tokens: ~1,850**

Run evaluation:
```bash
python evals/runner.py --replay    # Uses cached responses
python evals/runner.py --live      # Fresh API calls
```

---

## Screenshots

### Alert Submission
![Alert Submission](docs/screenshots/alert_submission.png)

### Live Pipeline View
![Live Pipeline](docs/screenshots/live_pipeline.png)

### Ticket Detail with Trace Timeline
![Ticket Detail](docs/screenshots/ticket_detail.png)

### Approvals Queue
![Approvals Queue](docs/screenshots/approvals_queue.png)

### Eval Scorecard
![Eval Scorecard](docs/screenshots/eval_scorecard.png)

---

## Project Structure

```
oncall-copilot/
├── AGENTS.md              # Build instructions (this project's constitution)
├── config.yaml            # Model IDs, budgets, timeouts, retention
├── .env.example           # Environment variable template
├── requirements.txt       # Python dependencies
├── Dockerfile             # HF Spaces deployment
├── docker-entrypoint.sh   # Container startup (reseeds stores)
├── README.md              # This file
├── audit.jsonl            # Local audit log (fallback)
├── app/
│   ├── main.py            # FastAPI: /alerts, /approvals, /reports, /health
│   ├── pipeline.py        # Pipeline wiring (Guard → Classifier → Diagnosis → Ticket → Approval)
│   ├── guard.py           # Input Guard: validate, redact, flag injections
│   ├── llm.py             # Nvidia NIM client with retries, fallback, budget, fault injection
│   ├── approval.py        # Approval Gate: severity table, timeouts, audit
│   ├── tracing.py         # Langfuse integration with JSONL fallback
│   ├── schemas.py         # Pydantic models (Classification, Diagnosis, Ticket, Report)
│   ├── mock_env.py        # Mock monitoring, roster, ticketing APIs
│   ├── agents/            # Classifier, Diagnosis, Ticket Creator, Report Generator
│   └── tools/             # Registry, monitoring, runbooks, roster, tickets, actions, paging, reports, audit
├── mock_env/
│   ├── roster.json        # On-call roster
│   └── scenarios/         # 10 scenario files (alerts, logs, metrics, deploys)
├── runbooks/              # 10 runbooks (markdown)
├── evals/
│   ├── cases/             # 10 base cases + 10 variants
│   ├── results/           # Timestamped JSON results
│   └── runner.py          # Evaluation runner with --replay/--live modes
├── tests/                 # Unit & integration tests
├── ui/
│   └── app.py             # Streamlit UI (5 pages)
└── docs/                  # Documentation
    ├── requirements_spec.md
    ├── architecture_spec.md
    ├── risk_register.md
    ├── data_handling_policy.md
    ├── model_card.md
    └── demo_script.md
```

---

## Configuration

### `config.yaml`
```yaml
models:
  primary:        nvidia/nemotron-3.5-super-vl-120b-a12b
  fallback:       nvidia/nemotron-3.5-lightning-30b-a3b
  classifier:     nvidia/nemotron-3.5-lightning-30b-a3b
  ticket_summary: nvidia/nemotron-3.5-lightning-30b-a3b
  report:         nvidia/nemotron-3.5-lightning-30b-a3b
  diagnosis:      nvidia/nemotron-3.5-super-vl-120b-a12b

nim:
  base_url: "https://integrate.api.nvidia.com/v1"

budgets:
  token_budget_per_incident: 30000
  max_tool_calls_per_incident: 6

timeouts:
  approval_escalation_seconds: 600    # 10 min
  approval_unattended_seconds: 600    # 10 min
```

### Environment Variables (`.env`)
```bash
# Required
NVIDIA_API_KEY=your_nvidia_nim_key

# Optional: Langfuse (Phase 6)
LANGFUSE_PUBLIC_KEY=pk_...
LANGFUSE_SECRET_KEY=sk_...
LANGFUSE_HOST=https://cloud.langfuse.com

# Optional: Approver keys for /approvals endpoints
APPROVER_KEY_ALEX=alex_secret:engineer
APPROVER_KEY_PRIYA=priya_secret:lead

# Optional: Fault injection for testing
FAULT_INJECT_LLM_429=2
```

---

## API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/health` | System health check |
| POST | `/alerts` | Submit alert for triage → returns ticket + trace_id |
| GET | `/approvals` | List proposals (filter by ticket_id, status) |
| GET | `/approvals/{id}` | Get proposal details |
| GET | `/approvals/audit` | Get audit trail |
| POST | `/approvals/{id}/approve` | Approve & execute proposal (requires API key) |
| POST | `/approvals/{id}/reject` | Reject proposal (requires API key) |
| POST | `/approvals/check-timeouts` | Manually trigger timeout check |
| POST | `/reports/{ticket_id}` | Generate incident report for closed ticket |

---

## Runbook Format

```markdown
# Runbook: Title
Symptoms: ...
Checks:
  1. Tool call to make
  2. ...
Likely causes: ...
Safe actions (may run automatically if severity allows):
  - action_type
Needs approval: ...
Escalate to: ...
```

---

## Development

### Running Tests
```bash
pytest                    # All tests
pytest tests/test_guard.py -v
pytest tests/test_pipeline.py -v
```

### Adding a Scenario
1. Create `mock_env/scenarios/EVAL-XXX.json` with alert, logs, metrics, deploys
2. Create `runbooks/xxx.md` with symptoms, checks, safe actions
3. Create `evals/cases/EVAL-XXX.json` with expected outputs
4. Run evals to verify

---

## License

MIT License — see [LICENSE](LICENSE) for details.

---

## Acknowledgments

- Nvidia NIM for free-tier model hosting
- Langfuse for observability platform
- Streamlit for rapid UI development
- FastAPI for high-performance async API