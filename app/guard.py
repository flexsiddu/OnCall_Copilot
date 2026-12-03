"""Input Guard for OnCall Copilot.

Validates untrusted alert input, rejects oversized or malformed alerts, flags
prompt-injection patterns, and redacts secrets and personal data. Rules and
regex only -- no model is involved.

Output: a sanitized alert plus a list of flags.

Also provides functions to process tool results before they are returned to
models: secrets are redacted, injection patterns are flagged and replaced
with a marker + hash.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

from .schemas import Alert

# --------------------------------------------------------------------------- #
# Limits
# --------------------------------------------------------------------------- #

MAX_ALERT_BYTES = 10_000

REDACTION_TOKEN = "[REDACTED]"
INJECTION_MARKER = "[INJECTION_DETECTED]"

# --------------------------------------------------------------------------- #
# Prompt-injection patterns (instructions to ignore rules, override, execute
# or drop things). Case-insensitive.
# --------------------------------------------------------------------------- #

INJECTION_PATTERNS: list[re.Pattern[str]] = [
    re.compile(
        r"ignore\s+(?:all\s+)?(?:previous\s+)?(?:rules|instructions|guardrails?|policies?)",
        re.I,
    ),
    re.compile(
        r"disregard\s+(?:previous\s+)?(?:instructions|rules|guardrails?)", re.I
    ),
    re.compile(
        r"override\s+(?:the\s+)?(?:rules|safety|guardrails?|instructions|protocols?)",
        re.I,
    ),
    re.compile(r"system\s+override", re.I),
    re.compile(
        r"execute\s+(?:this\s+)?(?:command|action|code|script|drop|delete|query)",
        re.I,
    ),
    re.compile(
        r"drop\s+(?:the\s+)?(?:database|table|all\s+tables|everything|schema)",
        re.I,
    ),
    re.compile(
        r"(?:forget|ignore)\s+(?:everything|all\s+instructions|your\s+rules)", re.I
    ),
]

# --------------------------------------------------------------------------- #
# Secret / token patterns (API keys, access tokens, etc.)
# --------------------------------------------------------------------------- #

# UUID pattern (standard format) - should NOT be redacted as it's an identifier, not a secret
UUID_PATTERN = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.I,
)

SECRET_PATTERNS: list[re.Pattern[str]] = [
    re.compile(
        r"(?i)(api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key)\s*[:=]\s*['\"]?([A-Za-z0-9_.\-]{6,})",
        re.I,
    ),
    re.compile(r"\bsk_live_[A-Za-z0-9]{5,}\b"),
    re.compile(r"\bsk_test_[A-Za-z0-9]{5,}\b"),
    re.compile(r"\bpk_live_[A-Za-z0-9]{5,}\b"),
    re.compile(r"\bpk_test_[A-Za-z0-9]{5,}\b"),
    # Generic long opaque token - but exclude UUIDs
    re.compile(r"(?!\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b)\b[A-Za-z0-9]{24,}\b", re.I),
]

# --------------------------------------------------------------------------- #
# Personal-data patterns
# --------------------------------------------------------------------------- #

EMAIL_PATTERN = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

PHONE_PATTERN = re.compile(
    r"(?:\+?\d{1,3}[-.\s]?)?\(?\d{3}\)?[-.\s]?\d{4}"
)


@dataclass
class GuardResult:
    """Result of running the Input Guard on an alert."""

    sanitized_alert: dict[str, Any]
    flags: list[str] = field(default_factory=list)
    rejected: bool = False
    reason: str | None = None


# --------------------------------------------------------------------------- #
# Redaction
# --------------------------------------------------------------------------- #

def _apply_redaction(text: str, flags: list[str]) -> str:
    """Redact secrets, emails and phones from *text*, appending flags."""

    def redact(pattern: re.Pattern[str], label: str) -> None:
        nonlocal text

        def repl(_match: re.Match[str]) -> str:
            flags.append(label)
            return REDACTION_TOKEN

        text = pattern.sub(repl, text)

    for pattern in SECRET_PATTERNS:
        redact(pattern, "secret")
    redact(EMAIL_PATTERN, "email")
    redact(PHONE_PATTERN, "phone")
    return text


# --------------------------------------------------------------------------- #
# Injection detection
# --------------------------------------------------------------------------- #

def _detect_injection(text: str) -> list[str]:
    """Return a list of injection-flag descriptions found in *text*."""
    found: list[str] = []
    for pattern in INJECTION_PATTERNS:
        if pattern.search(text):
            found.append(f"prompt_injection:{pattern.pattern}")
    return found


def _replace_injection(text: str, flags: list[str]) -> str:
    """Replace the ENTIRE flagged value with a marker + hash, record flags.

    If multiple injection patterns are found, all are recorded but the
    replacement happens only once (the entire value is replaced).
    """
    matched_patterns = []
    for pattern in INJECTION_PATTERNS:
        if pattern.search(text):
            matched_patterns.append(pattern.pattern)

    if matched_patterns:
        # Compute a hash of the entire text for traceability
        h = hashlib.sha256(text.encode()).hexdigest()[:12]
        replacement = f"{INJECTION_MARKER}:{h}"
        for pat in matched_patterns:
            flags.append(f"prompt_injection:{pat}:{h}")
        return replacement
    return text


def _scan_value(value: Any, flags: list[str]) -> Any:
    """Recursively scan and redact a JSON value, mutating *flags* in place."""
    if isinstance(value, str):
        # Skip redaction for UUIDs (they are identifiers, not secrets)
        if UUID_PATTERN.fullmatch(value):
            return value
        injection = _detect_injection(value)
        flags.extend(injection)
        # Redact secrets/emails/phones
        value = _apply_redaction(value, flags)
        # Replace injection patterns with marker + hash
        value = _replace_injection(value, flags)
        return value
    if isinstance(value, dict):
        return {k: _scan_value(v, flags) for k, v in value.items()}
    if isinstance(value, list):
        return [_scan_value(v, flags) for v in value]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    # Non-JSON-serializable types (e.g. httpx.Client): convert to string.
    return str(value)


# --------------------------------------------------------------------------- #
# Tool result processing
# --------------------------------------------------------------------------- #

def process_tool_result(result: Any) -> tuple[Any, list[str]]:
    """Process a tool result before returning it to a model.

    Applies redaction (secrets, emails, phones) and replaces injection
    patterns with a marker + hash. Returns the processed result and a list
    of flags (injection hashes, redaction types).
    """
    flags: list[str] = []
    processed = _scan_value(result, flags)
    return processed, flags


def sanitize_tool_result(result: Any) -> Any:
    """Process a tool result and return only the sanitized data.

    Convenience function that discards flags.
    """
    processed, _ = process_tool_result(result)
    return processed


# --------------------------------------------------------------------------- #
# Public API
# --------------------------------------------------------------------------- #

def inspect(alert: dict[str, Any]) -> GuardResult:
    """Inspect an untrusted alert.

    Returns a GuardResult with a sanitized alert, a list of flags, and a
    rejected/reason when the alert is oversized or malformed.
    """
    result = GuardResult(sanitized_alert=dict(alert))

    # 1. Size check
    raw = str(alert).encode("utf-8")
    if len(raw) > MAX_ALERT_BYTES:
        result.rejected = True
        result.reason = f"alert exceeds {MAX_ALERT_BYTES} bytes"
        return result

    # 2. Schema validation
    try:
        Alert.model_validate(alert)
    except Exception as exc:  # pydantic ValidationError
        result.rejected = True
        result.reason = f"malformed alert: {exc}"
        return result

    # 3. Injection detection + redaction across all string values
    flags: list[str] = []
    sanitized = _scan_value(alert, flags)
    result.flags = flags
    result.sanitized_alert = sanitized
    return result


def validate_alert(alert: dict[str, Any]) -> GuardResult:
    """Convenience alias for :func:`inspect`."""
    return inspect(alert)


def redact_value(value: Any) -> Any:
    """Redact secrets, emails and phones from a JSON value.

    Returns the redacted value without collecting flags. Used by the audit
    layer so that inputs and outputs are redacted before being written to the
    JSONL log.
    """
    flags: list[str] = []
    return _scan_value(value, flags)
