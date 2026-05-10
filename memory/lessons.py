"""Persist lessons learned from closed trades."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent.parent
LESSONS_FILE = ROOT / "data" / "lessons.json"


def _ensure() -> None:
    LESSONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    if not LESSONS_FILE.exists():
        LESSONS_FILE.write_text("[]")


def save_lesson(summary: str, context: dict[str, Any]) -> None:
    _ensure()
    data = json.loads(LESSONS_FILE.read_text())
    data.append({
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "summary": summary,
        "context": context,
    })
    LESSONS_FILE.write_text(json.dumps(data, indent=2))


def load_lessons(limit: int = 20) -> list[dict[str, Any]]:
    _ensure()
    data = json.loads(LESSONS_FILE.read_text())
    return data[-limit:]


def lessons_for_prompt(limit: int = 10) -> str:
    items = load_lessons(limit)
    if not items:
        return "(no past lessons)"
    return "\n".join(f"- {x['summary']}" for x in items)
