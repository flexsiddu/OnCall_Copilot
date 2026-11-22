# Runbook: Database connection pool exhausted
Symptoms: Service reports "too many connections", DB connection utilization above 90%, requests failing to acquire pooled connections.
Checks:
1. get_metrics for db_connections_pct and db_active_connections to confirm pool saturation.
2. get_logs for "connection pool exhausted", "too many connections" and leak warnings.
3. get_recent_deploys to correlate the saturation with a recent service deploy.
4. search_runbooks for this runbook and confirm the connection lifecycle changed in the latest release.
Likely causes:
- Connection leak introduced by the latest deploy (connections acquired but never released).
- Insufficient pool size after a traffic increase.
- Slow queries holding connections longer than the pool timeout.
Safe actions (may run automatically if severity allows): Restart a single api service instance (rolling) to shed leaked connections.
Needs approval: Full rolling restart of all api pods, connection pool configuration changes, code rollback.
Escalate to: Database on-call engineer; on-call lead if the pool stays saturated.
