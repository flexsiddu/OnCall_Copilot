# Runbook: Payment gateway timeout
Symptoms: Payment gateway latency above 5000ms, processor timeouts, payment success rate dropping.
Checks:
1. get_metrics for payment_gateway_latency_ms and payment_success_rate.
2. search_runbooks for this runbook and confirm the failure is on the upstream provider side.
Likely causes:
- Upstream provider degradation.
- Network path issue between the gateway and the processor.
- Provider-side rate limiting affecting our requests.
Safe actions (may run automatically if severity allows): None.
Needs approval: Scaling the payments service, changing routing/configuration, enabling a fallback processor.
Escalate to: Payments on-call engineer; page the on-call lead for escalation.
