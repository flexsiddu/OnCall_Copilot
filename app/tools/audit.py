"""Append-only JSONL audit log for tool calls and model calls.

Every tool call is logged with ``trace_id``, agent, tool, inputs, outputs and
latency, after redaction. The log is append-only: records are never modified
or removed.

Model calls are also logged with agent, model, prompt/completion/reasoning tokens,
latency, and whether fallback was used.

Retention enforcement: records older than the configured retention period can
be purged by calling :meth:`AuditLogger.enforce_retention`.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta, timezone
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
        """Append a single tool call audit record."""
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

    def log_model_call(
        self,
        *,
        trace_id: str,
        agent: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        reasoning_tokens: int,
        total_tokens: int,
        latency_ms: float,
        fallback_used: bool = False,
        prompt_preview: str = "",
        completion_preview: str = "",
    ) -> None:
        """Append a model call audit record."""
        record: dict[str, Any] = {
            "timestamp": _now_iso(),
            "trace_id": trace_id,
            "agent": agent,
            "type": "model_call",
            "model": model,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "reasoning_tokens": reasoning_tokens,
            "total_tokens": total_tokens,
            "latency_ms": round(latency_ms, 3),
            "fallback_used": fallback_used,
            "prompt_preview": prompt_preview[:200],
            "completion_preview": completion_preview[:200],
        }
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

    def enforce_retention(self, retention_days: int = 365) -> int:
        """Remove audit records older than *retention_days*.

        Returns the number of records removed. This is not a typical operation
        for an append-only log but is provided for retention policy compliance.
        In production, Langfuse (Phase 6) handles retention automatically.
        """
        if not self.path.exists():
            return 0

        cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)
        kept_records: list[dict[str, Any]] = []
        removed_count = 0

        with self._lock:
            # Read and filter
            with self.path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    record = json.loads(line)
                    ts_str = record.get("timestamp", "")
                    try:
                        ts = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                        if ts >= cutoff:
                            kept_records.append(record)
                        else:
                            removed_count += 1
                    except ValueError:
                        # Keep records with invalid timestamps
                        kept_records.append(record)

            # Rewrite file with only kept records
            with self.path.open("w", encoding="utf-8") as fh:
                for record in kept_records:
                    line = json.dumps(record, separators=(",", ":"), sort_keys=True)
                    fh.write(line)
                    fh.write("\n")

        return removed_count
