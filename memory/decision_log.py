"""Append-only log of every agent decision."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent.parent
LOG_FILE = ROOT / "data" / "decision-log.json"


def _ensure() -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    if not LOG_FILE.exists():
        LOG_FILE.write_text("[]")


def log_decision(
    actor: str,
    symbol: str,
    action: str,
    reason: str,
    metrics: dict[str, Any] | None = None,
    outcome: Any = None,
    **extra: Any,
) -> None:
    _ensure()
    data = json.loads(LOG_FILE.read_text())
    entry = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "actor": actor,
        "symbol": symbol,
        "action": action,
        "reason": reason,
        "metrics": metrics or {},
        "outcome": outcome,
    }
    for k, v in extra.items():
        if v is not None:
            entry[k] = v
    data.append(entry)
    LOG_FILE.write_text(json.dumps(data, indent=2))


def recent_decisions(n: int = 5) -> list[dict[str, Any]]:
    _ensure()
    data = json.loads(LOG_FILE.read_text())
    return data[-n:]


def decisions_for_prompt(limit: int = 5) -> str:
    items = recent_decisions(limit)
    if not items:
        return "(no recent decisions)"
    return "\n".join(
        f"- [{x['timestamp']}] {x['actor']} {x['action']}: {x['reason'][:120]}"
        for x in items
    )
