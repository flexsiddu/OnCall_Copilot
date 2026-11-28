"""Append-only JSONL audit log for tool calls.

Every tool call is logged with ``trace_id``, agent, tool, inputs, outputs and
latency, after redaction. The log is append-only: records are never modified
or removed.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AuditLogger:
    """Append-only JSONL audit logger.

    Writes one JSON record per line. Thread-safe.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        # Ensure parent directory exists.
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def log(
        self,
        *,
        trace_id: str,
        agent: str,
        tool: str,
        inputs: dict[str, Any],
        outputs: Any,
        latency_ms: float,
        denied: bool = False,
        error: bool = False,
        guard_flags: list[str] | None = None,
    ) -> None:
        """Append a single audit record."""
        record: dict[str, Any] = {
            "timestamp": _now_iso(),
            "trace_id": trace_id,
            "agent": agent,
            "tool": tool,
            "inputs": inputs,
            "outputs": outputs,
            "latency_ms": round(latency_ms, 3),
            "denied": denied,
            "error": error,
        }
        if guard_flags:
            record["guard_flags"] = guard_flags
        line = json.dumps(record, separators=(",", ":"), sort_keys=True)
        with self._lock:
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(line)
                fh.write("\n")

    def read(self) -> list[dict[str, Any]]:
        """Read all audit records (for test inspection)."""
        if not self.path.exists():
            return []
        records: list[dict[str, Any]] = []
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    records.append(json.loads(line))
        return records
