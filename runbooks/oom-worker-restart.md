# Runbook: OOM worker restart
Symptoms: Worker container killed with exit code 137, OOMKilled, memory usage climbing gradually before the crash.
Checks:
1. get_metrics for worker_memory_pct and worker_restarts to confirm the growth trend.
2. get_logs for "out of memory" and exit code 137.
3. search_runbooks for this runbook and confirm the worker is an async task consumer.
Likely causes:
- Memory leak in the async task consumer.
- A burst of large tasks exceeding the container memory limit.
- Insufficient memory limit for the current workload.
Safe actions (may run automatically if severity allows): Restart a single worker instance.
Needs approval: Resizing the worker pool, changing memory limits, code changes to fix the leak.
Escalate to: Backend on-call engineer.
