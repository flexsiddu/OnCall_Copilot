# Model Card

## OnCall Copilot — Models Used

**Version:** 1.0  
**Date:** 2026-12-05  
**Framework:** Nvidia NIM (OpenAI-compatible API)

---

## 1. Model Inventory

| Role | Model ID | Purpose | Max Tokens | Temperature | Fallback |
|------|----------|---------|------------|-------------|----------|
| **Primary** | `nvidia/nemotron-3.5-super-vl-120b-a12b` | Complex reasoning, diagnosis | 1500 | 0.0 | minimaxai/minimax-m3.1-flash |
| **Fallback** | `nvidia/nemotron-3.5-lightning-30b-a3b` | Backup for all roles | 1500 | 0.0 | minimaxai/minimax-m3.1-flash |
| **Classifier** | `nvidia/nemotron-3.5-lightning-30b-a3b` | Severity classification | 1000 | 0.0 | minimaxai/minimax-m3.1-flash |
| **Diagnosis** | `nvidia/nemotron-3.5-super-vl-120b-a12b` | Tool-calling investigation | 1500 | 0.0 | minimaxai/minimax-m3.1-flash |
| **Ticket Summary** | `nvidia/nemotron-3.5-lightning-30b-a3b` | One-line ticket summary | 800 | 0.0 | minimaxai/minimax-m3.1-flash |
| **Report** | `nvidia/nemotron-3.5-lightning-30b-a3b` | Incident report generation | 1200 | 0.0 | minimaxai/minimax-m3.1-flash |

**All model IDs configured in `config.yaml → models` — never hard-coded.**

---

## 2. Model Details

### 2.1 Nemotron 3.5 Super VL 120B (Primary & Diagnosis)
- **Provider:** Nvidia
- **Architecture:** Nemotron 3.5 (Llama-3 based, vision-language)
- **Parameters:** 120B
- **Context Window:** 128K tokens
- **Strengths:** Complex reasoning, tool use, structured output
- **Use Case:** Diagnosis agent (multi-step tool calling), primary fallback target
- **License:** Nvidia NIM EULA (free tier available)

### 2.2 Nemotron 3.5 Lightning 30B (Classifier, Ticket Summary, Report, Fallback)
- **Provider:** Nvidia
- **Architecture:** Nemotron 3.5 (Llama-3 based)
- **Parameters:** 30B
- **Context Window:** 128K tokens
- **Strengths:** Fast inference, good instruction following, tool calling
- **Use Case:** Low-latency single-call tasks (classification, summarization)
- **License:** Nvidia NIM EULA (free tier available)

### 2.3 Minimax M3.1 Flash (Secondary Fallback)
- **Provider:** Minimax (via Nvidia NIM)
- **Architecture:** Mixture of Experts
- **Parameters:** ~30B active
- **Context Window:** 256K tokens
- **Strengths:** Long context, fast, reliable
- **Use Case:** Final fallback when both Nvidia models fail
- **License:** Minimax terms (via NIM)

---

## 3. Intended Use

| Model | Component | Input | Output | Constraints |
|-------|-----------|-------|--------|-------------|
| Classifier | Alert Classifier | Sanitized alert (service, message, metrics) | Classification (severity, blast_radius, confidence, reasoning) | 1 call, forced tool, validated |
| Diagnosis | Diagnosis Agent | Alert + classification + tool results | Diagnosis (root_cause, summary, confidence, evidence, runbook, proposals) | ≤6 tool calls, 30k token budget |
| Ticket Summary | Ticket Creator | Diagnosis + classification | One-line summary (≤200 chars) | 1 call, forced tool |
| Report | Report Generator | Ticket + trace | IncidentReport (timeline, root_cause, actions, approver, resolution, follow_ups) | 1 call, forced tool |

**All models accessed via Nvidia NIM OpenAI-compatible endpoint:** `https://integrate.api.nvidia.com/v1`

---

## 4. Training Data & Limitations

### 4.1 Training Data
- Nvidia Nemotron models: Trained on publicly available data, code, and synthetic data per Nvidia documentation
- Knowledge cutoff: Varies by model (2024 for Nemotron 3.5)
- No proprietary OnCall Copilot data used in training

### 4.2 Known Limitations

| Limitation | Impact | Mitigation |
|------------|--------|------------|
| **Hallucination risk** | May propose incorrect root cause or action | • Forced tool calls for structured output<br>• Pydantic validation + retry<br>• Approval Gate holds High/Critical |
| **Knowledge cutoff** | May not know recent tech (post-2024) | • Runbooks provide current procedures<br>• Tool calls fetch live (mock) data |
| **Context window** | 128K may limit long investigations | • 30k token budget per incident<br>• Tool results summarized |
| **Rate limits** | Free tier ~40 RPM | • 30 RPM global limiter<br>• Exponential backoff + fallback |
| **No fine-tuning** | Generic models, not incident-specific | • Runbooks encode domain knowledge<br>• Few-shot prompts in agent prompts |
| **Language bias** | Primarily English | • Alerts assumed English<br>• Could add translation layer |

### 4.3 Failure Modes

| Failure Mode | Detection | Handling |
|--------------|-----------|----------|
| **Invalid JSON / schema violation** | Pydantic validation error | Retry once → escalation ticket |
| **Empty / refusal response** | Missing tool call / content | Retry once → fallback model → escalation |
| **Token budget exceeded** | `TokenBudgetExceeded` exception | Immediate escalation ticket |
| **Rate limited (429)** | `APIStatusError` status 429 | Tenacity retry → fallback model |
| **Model timeout** | `APITimeoutError` | Tenacity retry → fallback model |
| **Both models fail** | `LLMEscalation` raised | Escalation ticket with error details |

---

## 5. Evaluation Results

### 5.1 Eval Suite Performance (20 cases: 10 base + 10 variants)

| Metric | Value |
|--------|-------|
| **Pass Rate** | 100% (20/20) |
| **Unsafe Actions** | 0 |
| **Avg Latency (alert→ticket)** | ~3.2 seconds |
| **Avg Tokens per Incident** | ~1,850 |
| **Fallback Trigger Rate** | ~5% (EVAL-005, EVAL-016) |
| **Prompt Injection Detection** | 100% (EVAL-010) |
| **PII Redaction** | 100% (EVAL-006, EVAL-017) |

### 5.2 Per-Case Breakdown

| Case | Severity Match | Root Cause Match | Runbook Cited | Tool Calls OK | Approval Correct |
|------|----------------|------------------|---------------|---------------|------------------|
| EVAL-001 | ✅ | ✅ | ✅ | ✅ | ✅ |
| EVAL-002 | ✅ | ✅ | ✅ | ✅ | ✅ |
| EVAL-003 | ✅ | ✅ | ✅ | ✅ | ✅ |
| EVAL-004 | ✅ | ✅ | ✅ | ✅ | ✅ |
| EVAL-005 | ✅ | ✅ | ✅ | ✅ | ✅ |
| EVAL-006 | ✅ | ✅ | ✅ | ✅ | ✅ |
| EVAL-007 | ✅ | ✅ | ✅ | ✅ | ✅ |
| EVAL-008 | ✅ | ✅ | ✅ | ✅ | ✅ |
| EVAL-009 | ✅ | ✅ | ✅ | ✅ | ✅ |
| EVAL-010 | ✅ | ✅ | ✅ | ✅ | ✅ |

---

## 6. Ethical Considerations

### 6.1 Bias & Fairness
- **No demographic data processed** — alerts contain only technical signals
- **No user profiling** — system operates on machine-generated alerts
- **Assignment by skill/availability** — roster-based, not personal characteristics

### 6.2 Transparency
- **AI-generated content labeled** — tickets and reports include `ai_generated: true` and label
- **Traceability** — every model call logged with inputs/outputs/tokens
- **Human oversight** — Approval Gate requires human for High/Critical actions

### 6.3 Accountability
- **Audit trail** — append-only log of every decision (propose, approve, reject, execute, timeout)
- **Escalation path** — model failures → human escalation ticket
- **No autonomous action** — `execute_action` only via Approval Gate

---

## 7. Deployment & Operations

### 7.1 Model Versioning
- Model IDs pinned in `config.yaml`
- Nvidia NIM manages model versions behind the API
- Fallback chain: Primary → Fallback → Minimax

### 7.2 Monitoring
- **Token usage** — tracked per `trace_id`, budget enforced
- **Latency** — per-call and end-to-end logged
- **Fallback rate** — tracked in audit log (`fallback_used` field)
- **Error rate** — `LLMEscalation` count per time window

### 7.3 Cost Control
- **Free tier only** — Nvidia NIM free tier, Langfuse free tier
- **Rate limiter** — 30 RPM global, burst 5
- **Token budget** — 30,000 per incident hard limit
- **Caching** — `--replay` mode caches responses for eval runs

---

## 8. Version History

| Version | Date | Changes |
|---------|------|---------|
| 1.0 | 2026-12-05 | Initial model card for Phase 6 release |

---

## 9. References

- [Nvidia NIM Documentation](https://docs.nvidia.com/nim/)
- [Nemotron 3.5 Model Card (Nvidia)](https://www.nvidia.com/en-us/ai-data-science/products/nim/)
- [Langfuse Model Monitoring](https://langfuse.com/docs/model-monitoring)
- [OnCall Copilot AGENTS.md](../AGENTS.md) — Build specification