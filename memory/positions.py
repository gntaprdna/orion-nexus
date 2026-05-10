"""Track open positions locally — `data/positions.json`.

Bybit's CCXT `position.timestamp` field is unreliable (often returns
stale or first-ever-trade time, not current-position open time). This
module records the actual open time when the bot places an order, so
the stale-check in order_agent gets accurate position age.

Schema: { "<symbol>": {"ts_ms": int, "side": str, "qty": float, "entry": float} }
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent.parent
POSITIONS_FILE = ROOT / "data" / "positions.json"
MANUAL_CLOSES_FILE = ROOT / "data" / "manual-closes.json"


def _load() -> dict[str, Any]:
    try:
        return json.loads(POSITIONS_FILE.read_text())
    except Exception:
        return {}


def _save(state: dict[str, Any]) -> None:
    POSITIONS_FILE.parent.mkdir(parents=True, exist_ok=True)
    POSITIONS_FILE.write_text(json.dumps(state, indent=2))


def record_open(symbol: str, side: str, qty: float, entry: float | None = None) -> None:
    """Record a new position opening — call right after a successful order."""
    state = _load()
    state[symbol] = {
        "ts_ms": int(time.time() * 1000),
        "side": side,
        "qty": float(qty),
        "entry": float(entry) if entry else 0.0,
        "be_locked": False,
    }
    _save(state)


def is_be_locked(symbol: str) -> bool:
    """Check if SL has already been moved to break-even for this position."""
    rec = _load().get(symbol)
    return bool(rec and rec.get("be_locked"))


def mark_be_locked(symbol: str) -> None:
    """Mark position as having had SL moved to break-even."""
    state = _load()
    if symbol in state:
        state[symbol]["be_locked"] = True
        _save(state)


def record_close(symbol: str) -> None:
    """Remove a position entry — call after close (bot or Bybit-side)."""
    state = _load()
    state.pop(symbol, None)
    _save(state)


def get_open_time(symbol: str) -> int | None:
    """Local open timestamp (ms) for a symbol, or None if untracked."""
    state = _load()
    rec = state.get(symbol)
    if not rec:
        return None
    ts = rec.get("ts_ms")
    return int(ts) if ts else None


def all_tracked() -> dict[str, Any]:
    """Snapshot of all currently-tracked positions."""
    return _load()


def _load_manual() -> dict[str, int]:
    try:
        return json.loads(MANUAL_CLOSES_FILE.read_text())
    except Exception:
        return {}


def _save_manual(state: dict[str, int]) -> None:
    MANUAL_CLOSES_FILE.parent.mkdir(parents=True, exist_ok=True)
    MANUAL_CLOSES_FILE.write_text(json.dumps(state, indent=2))


def mark_manual_close(symbol: str) -> None:
    """Mark a symbol as manually closed via /close. Suppresses one upcoming
    reconcile notification (still adds the lesson). Cleared after consume."""
    state = _load_manual()
    state[symbol] = int(time.time() * 1000)
    _save_manual(state)


def consume_manual_close(symbol: str, max_age_min: int = 30) -> bool:
    """If symbol was recently manually closed, return True AND remove marker.
    Used by reconcile to skip duplicate Telegram notif. Markers older than
    `max_age_min` are also cleared (stale)."""
    state = _load_manual()
    ts = state.get(symbol)
    if not ts:
        return False
    age_min = (int(time.time() * 1000) - ts) / 60000
    state.pop(symbol, None)
    _save_manual(state)
    return age_min <= max_age_min


def reconcile(open_symbols: set[str]) -> int:
    """Drop tracked entries whose symbols are no longer open on the exchange.

    Returns count of dropped entries. Run on startup + periodically to
    keep local state in sync with reality (catches manual closes etc.)."""
    state = _load()
    stale = [s for s in state if s not in open_symbols]
    for s in stale:
        del state[s]
    if stale:
        _save(state)
    return len(stale)
