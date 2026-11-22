# Runbook: DB deadlock resolution
Symptoms: High rate of database deadlocks, transactions aborted, lock waits between concurrent processes.
Checks:
1. get_metrics for db_deadlocks_per_min and db_transactions_aborted.
2. get_logs for "deadlock detected" and lock-wait details.
3. get_oncall_roster to find an available database engineer to assign.
4. search_runbooks for this runbook and confirm the concurrent queries collide.
5. create_ticket and assign from the roster (default on-call lead if nobody is available).
Likely causes:
- Unindexed concurrent queries (table scans holding row locks).
- Conflicting transaction ordering.
- A missing index introduced by a schema change.
Safe actions (may run automatically if severity allows): None.
Needs approval: Creating indexes, changing query patterns, terminating long-running transactions.
Escalate to: Database on-call engineer; default on-call lead if the database engineers are unavailable.
