"""Aggregate win/loss stats from closed-trade lessons."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from core.timez import LOCAL_TZ, now_local
from memory.lessons import load_lessons


def _pnl_of(lesson: dict[str, Any]) -> float | None:
    pos = (lesson.get("context") or {}).get("position") or {}
    pnl = pos.get("unrealizedPnl")
    if pnl is None:
        return None
    try:
        return float(pnl)
    except (TypeError, ValueError):
        return None


def _summarize(pnls: list[tuple[float, dict[str, Any]]]) -> dict[str, Any]:
    total = len(pnls)
    if total == 0:
        return {
            "total": 0, "wins": 0, "losses": 0, "wr": 0.0,
            "total_pnl": 0.0, "best": None, "worst": None,
        }
    wins = sum(1 for p, _ in pnls if p > 0)
    best_p, best_l = max(pnls, key=lambda x: x[0])
    worst_p, worst_l = min(pnls, key=lambda x: x[0])

    def _label(l: dict[str, Any]) -> str:
        pos = (l.get("context") or {}).get("position") or {}
        sym = (pos.get("symbol") or "").split("/")[0] or "?"
        side = pos.get("side") or "?"
        return f"{sym} {side}"

    return {
        "total": total,
        "wins": wins,
        "losses": total - wins,
        "wr": (wins / total) * 100,
        "total_pnl": sum(p for p, _ in pnls),
        "best": {"pnl": best_p, "label": _label(best_l)},
        "worst": {"pnl": worst_p, "label": _label(worst_l)},
    }


def today_stats() -> dict[str, Any]:
    """Stats over closed trades from 00:00 WIB today onward."""
    start = now_local().replace(hour=0, minute=0, second=0, microsecond=0)
    lessons = load_lessons(limit=500)
    pnls: list[tuple[float, dict[str, Any]]] = []
    for l in lessons:
        try:
            ts = datetime.fromisoformat(l.get("timestamp", "").replace("Z", "+00:00"))
        except Exception:
            continue
        if ts < start:
            continue
        pnl = _pnl_of(l)
        if pnl is None:
            continue
        pnls.append((pnl, l))
    return _summarize(pnls)


def trade_stats(window: int = 50) -> dict[str, Any]:
    """Stats over the last `window` closed trades that have a recorded PnL."""
    lessons = load_lessons(limit=window)
    pnls = [(p, l) for l in lessons if (p := _pnl_of(l)) is not None]
    return _summarize(pnls)


def current_streak(rows: list[dict[str, Any]] | None = None) -> tuple[int, str | None]:
    """Compute current win/loss streak from list of trade rows (or load from lessons).
    Returns (count, type) where type is 'W' or 'L'. (0, None) if no trades.

    Each row should have a 'pnl' field and optionally 'ts_ms' (will sort by ts_ms desc).
    """
    if rows is None:
        # Load from lessons
        lessons = load_lessons(limit=20)
        rows = []
        for l in lessons:
            pnl = _pnl_of(l)
            if pnl is None:
                continue
            try:
                ts_ms = int(datetime.fromisoformat(
                    l.get("timestamp", "").replace("Z", "+00:00")
                ).timestamp() * 1000)
            except Exception:
                ts_ms = 0
            rows.append({"pnl": pnl, "ts_ms": ts_ms})

    if not rows:
        return 0, None
    sorted_rows = sorted(rows, key=lambda r: r.get("ts_ms", 0), reverse=True)
    last_pnl = sorted_rows[0].get("pnl", 0)
    if last_pnl > 0:
        streak_type = "W"
    elif last_pnl < 0:
        streak_type = "L"
    else:
        return 0, None

    count = 0
    for r in sorted_rows:
        p = r.get("pnl", 0)
        if streak_type == "W" and p > 0:
            count += 1
        elif streak_type == "L" and p < 0:
            count += 1
        else:
            break
    return count, streak_type


def _window_summary(rows: list[dict[str, Any]], since_ms: int | None) -> dict[str, Any]:
    if since_ms is not None:
        rows = [r for r in rows if r.get("ts_ms", 0) >= since_ms]
    wins = [r for r in rows if r["pnl"] > 0]
    losses = [r for r in rows if r["pnl"] < 0]
    decided = len(wins) + len(losses)
    total_pnl = sum(r["pnl"] for r in rows)

    def _label(r: dict[str, Any]) -> str:
        sym = (r.get("symbol") or "?").replace("USDT", "")
        return f"{sym} {r.get('side', '?')}"

    best = None
    if wins:
        b = max(wins, key=lambda x: x["pnl"])
        best = {"pnl": b["pnl"], "label": _label(b)}
    worst = None
    if losses:
        w = min(losses, key=lambda x: x["pnl"])
        worst = {"pnl": w["pnl"], "label": _label(w)}

    return {
        "total": decided,
        "wins": len(wins),
        "losses": len(losses),
        "wr": (len(wins) / decided * 100) if decided else 0.0,
        "net": total_pnl,
        "total_pnl": total_pnl,
        "best": best,
        "worst": worst,
    }


def multi_period_stats(closed: list[dict[str, Any]]) -> dict[str, Any]:
    """closed: most-recent-first list from Exchange.fetch_closed_pnl()."""
    local_now = now_local()
    today_start_local = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    today_start_ms = int(today_start_local.timestamp() * 1000)
    week_ago_ms = int(local_now.timestamp() * 1000) - 7 * 86400 * 1000

    wins_pnl = [r["pnl"] for r in closed if r["pnl"] > 0]
    losses_pnl = [r["pnl"] for r in closed if r["pnl"] < 0]
    avg_win = (sum(wins_pnl) / len(wins_pnl)) if wins_pnl else 0.0
    avg_loss = (sum(losses_pnl) / len(losses_pnl)) if losses_pnl else 0.0
    sum_wins = sum(wins_pnl)
    sum_losses_abs = abs(sum(losses_pnl))
    if sum_losses_abs > 0:
        profit_factor = sum_wins / sum_losses_abs
    elif sum_wins > 0:
        profit_factor = float("inf")
    else:
        profit_factor = 0.0

    current = 0
    current_kind = "none"
    if closed:
        first = closed[0]["pnl"]
        current_kind = "win" if first > 0 else "loss" if first < 0 else "none"
        for r in closed:
            kind = "win" if r["pnl"] > 0 else "loss" if r["pnl"] < 0 else "none"
            if kind == current_kind:
                current += 1
            else:
                break

    best_win, worst_loss = 0, 0
    cur_w, cur_l = 0, 0
    for r in reversed(closed):
        if r["pnl"] > 0:
            cur_w += 1
            cur_l = 0
            best_win = max(best_win, cur_w)
        elif r["pnl"] < 0:
            cur_l += 1
            cur_w = 0
            worst_loss = max(worst_loss, cur_l)
        else:
            cur_w = cur_l = 0

    return {
        "today": _window_summary(closed, today_start_ms),
        "week": _window_summary(closed, week_ago_ms),
        "all": _window_summary(closed, None),
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "profit_factor": profit_factor,
        "streaks": {
            "current": current,
            "current_kind": current_kind,
            "best_win": best_win,
            "worst_loss": worst_loss,
        },
    }
