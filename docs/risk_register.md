# Risk Register

## OnCall Copilot — Risk Assessment

**Version:** 1.0  
**Date:** 2026-12-05  
**Review Cycle:** Per release

---

## Risk Scoring

| Likelihood | Impact | Score |
|------------|--------|-------|
| Very High (5) | Critical (5) | 25 |
| High (4) | High (4) | 16 |
| Medium (3) | Medium (3) | 9 |
| Low (2) | Low (2) | 4 |
| Very Low (1) | Negligible (1) | 1 |

**Risk Rating:** Score ≥ 15 = High | 8–14 = Medium | ≤ 7 = Low

---

## Identified Risks

| ID | Risk | Likelihood | Impact | Score | Rating | Mitigation | Owner | Status |
|----|------|------------|--------|-------|--------|------------|-------|--------|
| R-01 | **Model hallucination** causes incorrect diagnosis or unsafe action proposal | Medium (3) | High (4) | 12 | Medium | • Forced tool calls for structured output<br>• Pydantic validation with retry<br>• Approval Gate holds all High/Critical actions<br>• Runbook citation required | Eng | Mitigated |
| R-02 | **Prompt injection** in alert payload bypasses Guard | Low (2) | Critical (5) | 10 | Medium | • Regex-based detection in Input Guard<br>• Injection flagged alerts drop all proposals<br>• Redaction before any model call<br>• EVAL-010 tests this path | Eng | Mitigated |
| R-03 | **Secrets/PII leak** into model calls, traces, or tickets | Low (2) | Critical (5) | 10 | Medium | • Redaction in Input Guard (before model)<br>• Second redaction layer in tracer<br>• Audit log redacts before write<br>• EVAL-006 tests this path | Eng | Mitigated |
| R-04 | **Model rate limit (429)** causes pipeline failure | High (4) | Medium (3) | 12 | Medium | • Tenacity exponential backoff<br>• Fallback model on primary exhaustion<br>• Fault injection for testing (EVAL-005)<br>• Global rate limiter (30 RPM) | Eng | Mitigated |
| R-05 | **Token budget exceeded** mid-incident | Low (2) | High (4) | 8 | Medium | • Per-incident budget (30k tokens)<br>• Pre-call estimation<br>• Hard stop with escalation ticket<br>• Token tracking in LLMClient | Eng | Mitigated |
| R-06 | **Approval Gate timeout** leaves incident unattended | Medium (3) | High (4) | 12 | Medium | • 10 min escalation to lead + page<br>• +10 min unattended flag + page again<br>• Configurable timeouts<br>• FakeClock for instant test verification | Eng | Mitigated |
| R-07 | **Mock environment data mismatch** causes false eval results | Low (2) | Medium (3) | 4 | Low | • Scenario files versioned with code<br>• Reseed at startup from files<br>• Tests verify scenario loading | Eng | Accepted |
| R-08 | **Langfuse unavailable** loses traceability | Medium (3) | Low (2) | 6 | Low | • Local JSONL audit log always active<br>• Graceful degradation in tracer<br>• Dual-write architecture | Eng | Mitigated |
| R-09 | **Nvidia NIM API key rotation** breaks production | Low (2) | High (4) | 8 | Medium | • Key in env var only (never in code)<br>• HF Space secrets management<br>• Clear error on missing key | Ops | Mitigated |
| R-10 | **Concurrent alert processing** causes trace pollution | Medium (3) | Medium (3) | 9 | Medium | • Per-request trace_id (UUID)<br>• Thread-local trace context<br>• Rate limiter on /alerts (10 concurrent, 30 RPM/IP) | Eng | Mitigated |
| R-11 | **Database (SQLite) corruption** on HF Spaces ephemeral disk | Low (2) | Medium (3) | 4 | Low | • In-memory DB for approvals<br>• Ticketing reseeded from files at startup<br>• No persistent state required | Eng | Accepted |
| R-12 | **Model output validation failure** causes silent drop | Very Low (1) | Critical (5) | 5 | Low | • Retry once, then escalation ticket<br>• Escalation ticket always created<br>• "Never silently drop" principle in code | Eng | Mitigated |
| R-13 | **Unauthorized approval API access** | Low (2) | High (4) | 8 | Medium | • HMAC-SHA256 key verification<br>• Per-approver keys with roles<br>• Critical requires lead role<br>• No agent access to approval endpoints | Eng | Mitigated |
| R-14 | **Action executed without approval** | Very Low (1) | Critical (5) | 5 | Low | • `execute_action` only callable by Approval Gate<br>• Registry blocks all agents (agent=None)<br>• Auto-execute only if severity+runbook allow<br>• Audit trail for every execution | Eng | Mitigated |
| R-15 | **Eval pass rate drops below 90%** | Medium (3) | High (4) | 12 | Medium | • CI runs evals on every change<br>• --replay mode for fast iteration<br>• 20 test cases (10 base + 10 variants)<br>• Explicit pass/fail criteria | Eng | Monitored |

---

## Risk Treatment Summary

| Treatment | Risks Addressed |
|-----------|-----------------|
| **Defense in depth** (Guard + tracer redaction) | R-02, R-03 |
| **Structured output enforcement** (forced tool calls) | R-01 |
| **Human-in-the-loop** (Approval Gate) | R-01, R-06, R-14 |
| **Graceful degradation** (fallback model, JSONL fallback) | R-04, R-08 |
| **Configuration over code** (config.yaml, env vars) | R-05, R-06, R-09 |
| **Test coverage** (evals, fault injection, unit tests) | R-01, R-02, R-03, R-04, R-05, R-06, R-15 |

---

## Residual Risks (Accepted)

| ID | Risk | Reason for Acceptance |
|----|------|----------------------|
| R-07 | Mock data mismatch | Low impact; scenarios versioned with code; tests catch drift |
| R-11 | SQLite corruption | Ephemeral disk by design; reseed at startup; no persistence needed |
| R-12 | Validation silent drop | Very low likelihood; "never silently drop" enforced in multiple layers |

---

## Monitoring & Review

| Activity | Frequency | Owner |
|----------|-----------|-------|
| Eval suite pass rate | Every commit (CI) | Eng |
| Langfuse trace completeness | Daily (if enabled) | Eng |
| Audit log retention enforcement | Weekly | Ops |
| API key rotation | Quarterly | Ops |
| Risk register review | Per release | PM/Eng |

---

## Incident Response Playbook

| Scenario | Detection | Response |
|----------|-----------|----------|
| Unsafe action executed | Audit log review / eval failure | 1. Block deploy<br>2. Root cause analysis<br>3. Fix approval logic<br>4. Add test case |
| Secrets in trace | Langfuse audit / log scan | 1. Revoke affected keys<br>2. Fix redaction regex<br>3. Purge trace data<br>4. Add regression test |
| Model API down | Health check / alert | 1. Fallback model auto-activates<br>2. Alert on-call<br>3. Manual triage if both fail |
| Approval timeout storm | Sweeper logs | 1. Check lead availability<br>2. Adjust timeout config<br>3. Manual approval if needed |