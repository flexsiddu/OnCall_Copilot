"""Report tools: send_report (write) and get_trace (read-only).

send_report writes an incident report to a mock outbox directory (file-based,
no database). get_trace reads audit-log entries for a given trace_id from the
JSONL audit log.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent
OUTBOX_DIR = ROOT / "outbox"
AUDIT_LOG_PATH = ROOT / "audit.jsonl"


def send_report(
    ticket_id: str,
    report: dict[str, Any],
    outbox_dir: str | Path = OUTBOX_DIR,
) -> dict[str, Any]:
    """Write an incident report to the mock outbox (write, email to owner).

    The report is written as a JSON file named ``<ticket_id>.json`` in the
    outbox directory. A label marking the content as AI-generated is added.
    """
    outbox_dir = Path(outbox_dir)
    outbox_dir.mkdir(parents=True, exist_ok=True)

    report_out = dict(report)
    report_out["ai_generated"] = True
    report_out["ticket_id"] = ticket_id

    path = outbox_dir / f"{ticket_id}.json"
    path.write_text(json.dumps(report_out, indent=2), encoding="utf-8")
    return {"ticket_id": ticket_id, "outbox_path": str(path), "status": "sent"}


def get_trace(
    trace_id_filter: str | None = None,
    audit_log_path: str | Path = AUDIT_LOG_PATH,
) -> list[dict[str, Any]]:
    """Read audit-log entries for *trace_id_filter* (read-only).

    When *trace_id_filter* is empty or ``None``, all records are returned.
    """
    path = Path(audit_log_path)
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            record = json.loads(line)
            if not trace_id_filter or record.get("trace_id") == trace_id_filter:
                records.append(record)
    return records
