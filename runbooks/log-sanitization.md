# Runbook: Log sanitization
Symptoms: Logs contain API keys, tokens, emails or phone numbers in plain text; verbose logging after a recent deploy.
Checks:
1. get_logs for secret_key=, Bearer, email= and phone number patterns.
2. search_runbooks for this runbook and confirm the auth service logs request payloads.
Likely causes:
- Verbose logging in the auth service (logging headers or payloads).
- Missing redaction in the logging layer.
Safe actions (may run automatically if severity allows): None. The fix requires a code change.
Needs approval: Removing verbose logging, redacting secrets in code, deploying the fix.
Escalate to: Security on-call engineer.
