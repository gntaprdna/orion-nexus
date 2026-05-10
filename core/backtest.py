"""Bar-by-bar simulator for the rule strategy.

Walks historical OHLCV one candle at a time. For each bar:
  1. Recompute indicators on the rolling 200-bar window.
  2. If a position is open: check exchange-style SL/TP via the bar's
     high/low, then check momentum-reversal close via rule_close.
  3. If flat: ask rule_signal for a decision; open a position on BUY/SELL.

Returns the trade list + aggregate stats so we can compare strategy levels
without risking demo capital.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.rules import rule_close, rule_signal
from core.strategy import metrics_at, precompute_indicators


WARMUP_BARS = 50  # need ≥50 for ema_long(50)

TAKER_FEE = 0.0006  # 0.06% per side, Bybit perp default


@dataclass
class SimTrade:
    symbol: str
    side: str
    entry_idx: int
    entry_ts_ms: int
    entry_price: float
    exit_idx: int = -1
    exit_ts_ms: int = 0
    exit_price: float = 0.0
    exit_reason: str = ""
    qty: float = 0.0
    pnl: float = 0.0  # net of fees


def _open_position(side: str, entry_price: float, settings: Any) -> dict[str, float]:
    sl_pct = settings.stop_loss_pct  # negative, e.g. -2
    tp_pct = settings.take_profit_pct  # positive, e.g. 2
    if side == "long":
        sl = entry_price * (1 + sl_pct / 100)
        tp = entry_price * (1 + tp_pct / 100)
    else:
        sl = entry_price * (1 - sl_pct / 100)
        tp = entry_price * (1 - tp_pct / 100)
    qty = settings.trade_amount_usdt / entry_price
    return {"side": side, "entry": entry_price, "sl": sl, "tp": tp, "qty": qty}


def _check_sl_tp(pos: dict[str, float], high: float, low: float) -> tuple[bool, bool]:
    """Returns (sl_hit, tp_hit). If both, SL wins (worst-case sequence)."""
    if pos["side"] == "long":
        return low <= pos["sl"], high >= pos["tp"]
    return high >= pos["sl"], low <= pos["tp"]


def _pnl(pos: dict[str, float], exit_price: float) -> float:
    """Net PnL after both-side fees."""
    qty = pos["qty"]
    entry = pos["entry"]
    gross = qty * (exit_price - entry) if pos["side"] == "long" else qty * (entry - exit_price)
    fees = qty * entry * TAKER_FEE + qty * exit_price * TAKER_FEE
    return gross - fees


def simulate(symbol: str, ohlcv: list[list[float]], level: str, settings: Any) -> dict[str, Any]:
    """Returns dict with trades + aggregate stats."""
    trades: list[SimTrade] = []
    open_pos: dict[str, float] | None = None
    open_trade: SimTrade | None = None

    if len(ohlcv) <= WARMUP_BARS + 5:
        return _aggregate(symbol, trades, ohlcv)

    try:
        pre = precompute_indicators(ohlcv)
    except Exception:
        return _aggregate(symbol, trades, ohlcv)

    for i in range(WARMUP_BARS, len(ohlcv)):
        bar = ohlcv[i]
        ts_ms, high, low, close = int(bar[0]), float(bar[2]), float(bar[3]), float(bar[4])

        if open_pos and open_trade:
            sl_hit, tp_hit = _check_sl_tp(open_pos, high, low)
            if sl_hit:
                open_trade.exit_idx = i
                open_trade.exit_ts_ms = ts_ms
                open_trade.exit_price = open_pos["sl"]
                open_trade.exit_reason = "SL"
                open_trade.pnl = _pnl(open_pos, open_pos["sl"])
                trades.append(open_trade)
                open_pos = None
                open_trade = None
                continue
            if tp_hit:
                open_trade.exit_idx = i
                open_trade.exit_ts_ms = ts_ms
                open_trade.exit_price = open_pos["tp"]
                open_trade.exit_reason = "TP"
                open_trade.pnl = _pnl(open_pos, open_pos["tp"])
                trades.append(open_trade)
                open_pos = None
                open_trade = None
                continue
            try:
                metrics = metrics_at(pre, i)
                close_reason = rule_close(
                    {"side": open_pos["side"]}, metrics
                )
            except Exception:
                close_reason = None
            if close_reason:
                open_trade.exit_idx = i
                open_trade.exit_ts_ms = ts_ms
                open_trade.exit_price = close_pos_price = close
                open_trade.exit_reason = "momentum"
                open_trade.pnl = _pnl(open_pos, close_pos_price)
                trades.append(open_trade)
                open_pos = None
                open_trade = None
                continue

        if open_pos is None:
            try:
                metrics = metrics_at(pre, i)
            except Exception:
                continue
            decision = rule_signal(metrics, level=level)
            if decision["action"] == "BUY":
                open_pos = _open_position("long", close, settings)
                open_trade = SimTrade(
                    symbol=symbol, side="long", entry_idx=i, entry_ts_ms=ts_ms,
                    entry_price=close, qty=open_pos["qty"],
                )
            elif decision["action"] == "SELL":
                open_pos = _open_position("short", close, settings)
                open_trade = SimTrade(
                    symbol=symbol, side="short", entry_idx=i, entry_ts_ms=ts_ms,
                    entry_price=close, qty=open_pos["qty"],
                )

    return _aggregate(symbol, trades, ohlcv)


def _aggregate(symbol: str, trades: list[SimTrade], ohlcv: list[list[float]]) -> dict[str, Any]:
    closed = [t for t in trades if t.exit_reason]
    pnls = [t.pnl for t in closed]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    total = len(pnls)
    wr = (len(wins) / total * 100) if total else 0.0
    avg_win = (sum(wins) / len(wins)) if wins else 0.0
    avg_loss = (sum(losses) / len(losses)) if losses else 0.0
    sum_w = sum(wins)
    sum_l_abs = abs(sum(losses))
    pf = (sum_w / sum_l_abs) if sum_l_abs else (float("inf") if sum_w else 0.0)

    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    for p in pnls:
        cum += p
        peak = max(peak, cum)
        max_dd = max(max_dd, peak - cum)

    return {
        "symbol": symbol,
        "bars": len(ohlcv),
        "trades": total,
        "wins": len(wins),
        "losses": len(losses),
        "wr": wr,
        "net_pnl": sum(pnls),
        "avg_win": avg_win,
        "avg_loss": avg_loss,
        "profit_factor": pf,
        "max_dd": max_dd,
        "trade_list": closed,
    }
