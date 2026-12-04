# Runbook: DNS outage recovery
Symptoms: Internal network unreachable, multiple services returning 503, NXDOMAIN / lookup failures in service logs.
Checks:
1. get_metrics for dns_failure_count and service_availability_pct.
2. get_logs for "no such host", NXDOMAIN and the core-dns crash.
3. search_runbooks for this runbook and confirm the failure spans multiple services.
Likely causes:
- Core DNS service crash.
- DNS resolver misconfiguration or upstream resolver outage.
- Network partition isolating the internal resolver.
Safe actions (may run automatically if severity allows):
None
Needs approval: Every action; restarting core-dns, changing resolver configuration, rolling any service.
Escalate to: Infrastructure on-call engineer; on-call lead immediately (Critical); page the lead.
