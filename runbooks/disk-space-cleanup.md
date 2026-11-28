# Runbook: Disk space cleanup
Symptoms: Disk usage above 90% on a log volume, log-shipper warnings, free space decreasing steadily.
Checks:
1. get_metrics for disk_usage_pct and disk_free_gb to confirm the trend.
2. get_logs for "logrotate" failures or missing cron scheduling.
3. search_runbooks for this runbook and confirm the volume is a log volume.
Likely causes:
- Log rotation not running (cron missing or logrotate failing).
- A log-producing service writing faster than rotation can archive.
- Retained logs never archived or deleted.
Safe actions (may run automatically if severity allows):
rotate_logs
archive_logs
Needs approval: Deleting log files, resizing the volume, changing retention configuration.
Escalate to: Infrastructure on-call engineer.
