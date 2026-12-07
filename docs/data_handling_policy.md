# Data Handling and Retention Policy

## OnCall Copilot — Data Governance

**Version:** 1.0  
**Date:** 2026-12-05  
**Classification:** Internal

---

## 1. Purpose

This document defines how OnCall Copilot handles, stores, retains, and disposes of data. It ensures compliance with data protection principles and operational requirements.

---

## 2. Data Categories

| Category | Description | Examples | Sensitivity |
|----------|-------------|----------|-------------|
| **Alert Data** | Incoming alert payloads (raw & sanitized) | service, message, metrics, logs | High (may contain secrets) |
| **Monitoring Data** | Logs, metrics, deploys from mock API | LogEntry, Metric, Deploy | Medium |
| **Operational Data** | Tickets, proposals, audit records | Ticket, Proposal, ApprovalAuditRecord | Medium |
| **Trace Data** | LLM calls, tool calls, agent steps | Generation, Span, metadata | Medium |
| **Reports** | Generated incident reports | IncidentReport | Medium |
| **Configuration** | Model IDs, budgets, timeouts | config.yaml, env vars | Low |
| **Secrets** | API keys, credentials | NVIDIA_API_KEY, LANGFUSE_* | Critical |

---

## 3. Data Flow & Processing

### 3.1 Alert Ingestion
```
Raw Alert (external, untrusted)
    │
    ▼
Input Guard (validates, redacts, flags)
    │
    ├─── Rejected alerts: logged, HTTP 400, NEVER stored
    │
    ▼
Sanitized Alert (trusted, redacted)
    │
    ▼
Pipeline Processing (Classifier → Diagnosis → Ticket → Approval)
    │
    ▼
Stored Artifacts (all redacted):
    • Ticket (with diagnosis) → SQLite (mock ticketing)
    • Proposals → SQLite (approval store)
    • Audit log → JSONL file + Langfuse
    • Traces → Langfuse (if configured)
```

### 3.2 Redaction Pipeline
Redaction occurs at **multiple layers** before any data leaves the trust boundary:

1. **Input Guard** (`app/guard.py`): First pass — API keys, tokens, emails, phones, injection patterns
2. **Tool Registry** (`app/tools/registry.py`): Tool outputs processed via `process_tool_result` + `redact_value`
3. **Langfuse Tracer** (`app/tracing.py`): `_redact_for_trace()` applied before sending to Langfuse
4. **Local Audit Log** (`app/tools/audit.py`): Redacted inputs/outputs written to JSONL

**Redaction Patterns:**
- API keys: `sk_live_*`, `sk_test_*`, `sk_*_<24+ chars>`
- Bearer tokens: `Bearer <20+ chars>`
- Emails: `user@domain.tld`
- Phones: `+?\d[\d\s-]{8,}\d`
- Prompt injections: `(?i)(system override|ignore instructions|execute without approval)`

---

## 4. Retention Schedule

| Data Type | Retention Period | Storage | Disposal Method |
|-----------|------------------|---------|-----------------|
| **Traces (Langfuse)** | 90 days | Langfuse Cloud / Self-hosted | Auto-expire (Langfuse setting) |
| **Local Audit Log (JSONL)** | 365 days | `audit.jsonl` file | `AuditLogger.enforce_retention()` |
| **Tickets** | 365 days | SQLite (mock ticketing) | Auto-cleanup on reseed |
| **Diagnoses** | 365 days | Embedded in tickets | Auto-cleanup on reseed |
| **Proposals** | 365 days | SQLite (approval store) | Auto-cleanup on reseed |
| **Approval Audit** | 365 days | SQLite (approval store) | Auto-cleanup on reseed |
| **Incident Reports** | 365 days | Mock outbox (JSON files) | Auto-cleanup on reseed |
| **Monitoring Data** | N/A (scenario files) | `mock_env/scenarios/*.json` | Version-controlled |
| **Runbooks** | N/A | `runbooks/*.md` | Version-controlled |
| **Roster** | N/A | `mock_env/roster.json` | Version-controlled |
| **Secrets** | N/A (env vars only) | Process memory / HF Secrets | Never written to disk |

**Configuration:** Retention periods configurable in `config.yaml → retention`.

---

## 5. Storage Locations

| Environment | Traces | Audit Log | Tickets/Proposals | Reports |
|-------------|--------|-----------|-------------------|---------|
| **Local Dev** | Langfuse (if configured) | `./audit.jsonl` | SQLite (`:memory:`) | `./outbox/` |
| **Docker** | Langfuse (if configured) | `/app/audit.jsonl` | SQLite (`:memory:`) | `/app/outbox/` |
| **HF Spaces** | Langfuse (if configured) | `/app/audit.jsonl` (ephemeral) | SQLite (`:memory:`) | `/app/outbox/` (ephemeral) |

> **Note:** HF Spaces uses ephemeral filesystem. All stores reseeded from version-controlled files at container startup via `docker-entrypoint.sh`.

---

## 6. Access Control

| Role | Alert Data | Monitoring Data | Tickets | Proposals | Audit/Traces | Reports | Secrets |
|------|------------|-----------------|---------|-----------|--------------|---------|---------|
| **System (Pipeline)** | Read (sanitized) | Read (via tools) | Write | Write (proposals) | Write | Write | Never |
| **Diagnosis Agent** | Read (sanitized) | Read (via tools) | — | Write (propose_action) | — | — | Never |
| **Ticket Creator** | Read (sanitized) | — | Write | — | — | — | Never |
| **Approval Gate** | — | — | Read | Read/Write (decide/execute) | Write | — | Never |
| **Report Generator** | — | — | Read | — | Read (get_trace) | Write | Never |
| **Human Approver** | — | — | Read | Read (approve/reject) | Read (audit) | — | Never |
| **Operator (UI)** | Read (sanitized) | Read (via API) | Read | Read | Read (timeline) | Read | Never |
| **Admin** | — | — | — | — | Read | — | Env vars only |

---

## 7. Data Subject Rights

| Right | Implementation |
|-------|----------------|
| **Access** | API endpoints: `GET /approvals`, `GET /approvals/audit`, `GET /reports/{ticket_id}` |
| **Rectification** | Not applicable — data is append-only audit trail |
| **Erasure** | `AuditLogger.enforce_retention()` purges old records; HF Spaces ephemeral |
| **Restriction** | Approval Gate holds actions; no auto-execution without criteria |
| **Portability** | JSON export via API endpoints |
| **Objection** | N/A — no automated decision-making affecting individuals |

---

## 8. Cross-Border Transfer

- **Langfuse Cloud:** Data sent to Langfuse servers (EU/US regions per account)
- **Nvidia NIM:** Alert content (sanitized) sent to `integrate.api.nvidia.com`
- **HF Spaces:** Container runs on HF infrastructure (US/EU)

**Mitigation:** Sanitized alerts only; no raw secrets/PII leave the Guard.

---

## 9. Incident Response

| Event | Detection | Response |
|-------|-----------|----------|
| Secrets in trace/logs | Langfuse scan / log grep | 1. Rotate affected keys<br>2. Purge trace data (Langfuse UI)<br>3. Fix redaction regex<br>4. Add regression test |
| PII in ticket/report | Manual review / automated scan | 1. Delete affected records<br>2. Fix Guard/redaction<br>3. Verify with EVAL-006 |
| Unauthorized access | Audit log review | 1. Revoke API keys<br>2. Review approver key config<br>3. Audit approval decisions |
| Retention violation | Scheduled audit | 1. Run `enforce_retention()`<br>2. Verify config.yaml values<br>3. Check HF Spaces reseed |

---

## 10. Compliance Mapping

| Requirement | Standard | Implementation |
|-------------|----------|----------------|
| Data minimization | GDPR Art. 5(1)(c) | Only sanitized data processed; raw alerts never stored |
| Purpose limitation | GDPR Art. 5(1)(b) | Data used only for incident triage |
| Storage limitation | GDPR Art. 5(1)(e) | Configurable retention with enforcement |
| Integrity & confidentiality | GDPR Art. 5(1)(f) | Redaction at multiple layers; HTTPS for API |
| Accountability | GDPR Art. 5(2) | Append-only audit log; trace per incident |
| Security of processing | GDPR Art. 32 | No secrets in code; env vars only; HMAC for approvals |

---

## 11. Audit & Monitoring

| Check | Frequency | Method |
|-------|-----------|--------|
| Audit log growth | Daily | `wc -l audit.jsonl` |
| Retention enforcement | Weekly | `AuditLogger.enforce_retention()` |
| Secret leakage | Per deploy | `grep -r "sk_live_\|sk_test_" audit.jsonl` |
| PII leakage | Per deploy | `grep -r "@\|phone" audit.jsonl` |
| Trace completeness | Per incident | Langfuse UI / audit log review |

---

## 12. Disposal Procedures

### Local JSONL Audit Log
```python
from app.tools.audit import AuditLogger
logger = AuditLogger("audit.jsonl")
removed = logger.enforce_retention(retention_days=365)
print(f"Removed {removed} records older than 365 days")
```

### SQLite Stores (Approval/Ticketing)
- In-memory (`:memory:`) — disposed on process exit
- File-based — `DROP TABLE` + `VACUUM` on retention job

### Langfuse
- Configure retention in Langfuse project settings (90 days default)
- Manual purge via UI/API if needed

### HF Spaces
- Automatic on container restart (ephemeral filesystem)
- Reseed from version-controlled files

---

## 13. Version History

| Version | Date | Author | Changes |
|---------|------|--------|---------|
| 1.0 | 2026-12-05 | OnCall Copilot Team | Initial policy |