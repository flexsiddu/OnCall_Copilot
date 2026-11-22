"""Read-only runbook search tool: search_runbooks.

Reads markdown runbook files from ``runbooks/`` and returns matches ranked by
keyword overlap with the query. This is a file read, not a database access.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent.parent


def search_runbooks(
    query: str,
    runbooks_dir: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Search runbooks for keywords from *query*, ranked by match count."""
    if runbooks_dir is None:
        runbooks_dir = ROOT / "runbooks"
    runbooks_dir = Path(runbooks_dir)

    keywords = [w.lower() for w in query.split() if len(w) > 2]
    results: list[dict[str, Any]] = []

    for path in sorted(runbooks_dir.glob("*.md")):
        content = path.read_text(encoding="utf-8")
        lowered = content.lower()
        score = sum(1 for kw in keywords if kw in lowered)
        if score == 0:
            continue

        # Extract title from the first heading line.
        title = ""
        for line in content.splitlines():
            line = line.strip()
            if line.startswith("# "):
                title = line[2:].strip()
                break
            if line.startswith("# Runbook:"):
                title = line.split(":", 1)[1].strip()
                break

        results.append(
            {
                "runbook_id": path.stem,
                "title": title,
                "score": score,
                "content": content[:2000],
            }
        )

    results.sort(key=lambda r: r["score"], reverse=True)
    return results
