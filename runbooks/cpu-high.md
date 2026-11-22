# Runbook: CPU high
Symptoms: CPU above 95% for a short window, then returning to baseline; no matching error rate increase.
Checks:
1. get_metrics for cpu_pct and cpu_load_1m to see whether the spike was sustained.
2. get_logs for a batch job or reindex that coincides with the spike.
3. search_runbooks for this runbook and compare current load against the baseline.
Likely causes:
- Transient spike (batch job, reindex, cache warm-up) with no sustained impact.
- A single noisy neighbor process.
- Underlying capacity issue only if the spike does not return to baseline.
Safe actions (may run automatically if severity allows): None. No remediation is needed for a transient spike.
Needs approval: Any action; investigate before changing anything.
Escalate to: Backend on-call engineer if the spike is sustained or repeats.
