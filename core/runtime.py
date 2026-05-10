"""Mutable runtime state — pause flag + stats reset checkpoint.

Paused = signal_agent runs and decides as usual but skips order placement.
order_agent keeps managing existing positions (SL/TP, momentum-reversal close).

stats_start_ts_ms: lessons-reconciliation skips Bybit closes older than this
checkpoint. Lets the user "start fresh" without losing real Bybit trade history.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
RUNTIME_FILE = ROOT / "data" / "runtime.json"
LESSONS_FILE = ROOT / "data" / "lessons.json"


def _load() -> dict:
    try:
        return json.loads(RUNTIME_FILE.read_text())
    except Exception:
        return {}


def _save(state: dict) -> None:
    RUNTIME_FILE.parent.mkdir(parents=True, exist_ok=True)
    RUNTIME_FILE.write_text(json.dumps(state, indent=2))


def is_paused() -> bool:
    return bool(_load().get("paused"))


def pause(reason: str = "manual") -> None:
    state = _load()
    state["paused"] = True
    state["paused_at"] = datetime.now(timezone.utc).isoformat()
    state["pause_reason"] = reason
    _save(state)


def resume() -> None:
    state = _load()
    state["paused"] = False
    state["resumed_at"] = datetime.now(timezone.utc).isoformat()
    _save(state)


DIRECTION_BIAS = ("both", "long", "short", "auto")


def get_direction_bias() -> str:
    val = _load().get("direction_bias", "both")
    return val if val in DIRECTION_BIAS else "both"


def get_effective_bias() -> str:
    """Resolves the effective bias: 'auto' → cached auto value, else the manual setting."""
    state = _load()
    bias = state.get("direction_bias", "both")
    if bias == "auto":
        return state.get("auto_bias_effective", "both")
    return bias if bias in ("long", "short", "both") else "both"


def set_direction_bias(value: str, reason: str = "") -> None:
    if value not in DIRECTION_BIAS:
        raise ValueError(f"unknown direction bias: {value}")
    state = _load()
    state["direction_bias"] = value
    state["direction_bias_reason"] = reason
    state["direction_bias_at"] = datetime.now(timezone.utc).isoformat()
    _save(state)


def set_auto_bias_effective(value: str) -> None:
    if value not in ("long", "short", "both"):
        return
    state = _load()
    state["auto_bias_effective"] = value
    state["auto_bias_at"] = datetime.now(timezone.utc).isoformat()
    _save(state)


def get_stats_start_ts_ms() -> int:
    return int(_load().get("stats_start_ts_ms") or 0)


def is_quiet() -> bool:
    return bool(_load().get("quiet"))


def set_quiet(value: bool) -> None:
    state = _load()
    state["quiet"] = bool(value)
    state["quiet_at"] = datetime.now(timezone.utc).isoformat()
    _save(state)


def reset_stats() -> int:
    """Mark a fresh-start checkpoint. /monitor /stats /today only count
    closes after this point. Bybit history (/history) is unaffected."""
    ts_ms = int(time.time() * 1000)
    state = _load()
    state["stats_start_ts_ms"] = ts_ms
    state["stats_reset_at"] = datetime.now(timezone.utc).isoformat()
    _save(state)
    LESSONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    LESSONS_FILE.write_text("[]")
    return ts_ms
