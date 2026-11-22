# Runbook: Bad deploy rollback
Symptoms: HTTP 500 rate above 15%, error spike starting within minutes of a finished release, stack traces pointing at a new code path.
Checks:
1. get_metrics for http_500_rate_pct to confirm the spike.
2. get_recent_deploys to identify the release finished just before the spike.
3. get_logs for the exception/stack trace and confirm it maps to the new version.
4. search_runbooks for this runbook and confirm the failing change is in the latest release.
Likely causes:
- Faulty release (null reference, missing migration, bad configuration).
- Incompatible dependency deployed without a staged rollout.
Safe actions (may run automatically if severity allows): None. Rollback is never a safe action.
Needs approval: Rollback of the faulty release, scaling, any configuration change.
Escalate to: On-call lead immediately (Critical); page the lead.
