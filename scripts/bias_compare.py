"""Compare ADX-weighted bias gate threshold variants on 180d cached data.

Tests how the BTC 1h ADX threshold for direction-bias affects strategy PnL.

Variants:
  - No gate (always bias=both)
  - ADX >= 20  (very strict — bias kicks in often)
  - ADX >= 25  (current)
  - ADX >= 30  (loosened)
  - ADX >= 35  (very loose — bias rarely)

Reuses cached OHLCV from build_report.
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config.settings import settings
from core.backtest import _aggregate, SimTrade, _open_position, _check_sl_tp, _pnl
from core.rules import rule_signal, get_level
from core.strategy import precompute_indicators, metrics_at, compute_indicators

logging.basicConfig(level="WARNING", format="%(levelname)s %(message)s")
log = logging.getLogger(__name__)

CACHE_DIR = ROOT / "data" / "report_cache"

WARMUP_BARS = 50


def load_cache(symbol: str, lookback_days: int = 180, tf_min: int = 15) -> list | None:
    safe = symbol.replace("/", "_").replace(":", "")
    p = CACHE_DIR / f"{safe}_{lookback_days}d_{tf_min}m.json"
    if not p.exists():
        return None
    return json.loads(p.read_text())


BTC_1H_CACHE = ROOT / "data" / "report_cache" / "BTC_USDTUSDT_180d_1h.json"


def fetch_btc_1h() -> list:
    """Fetch 180d BTC at 1h timeframe, cache it."""
    if BTC_1H_CACHE.exists():
        return json.loads(BTC_1H_CACHE.read_text())
    from core.exchange import Exchange
    ex = Exchange(settings)
    target = 180 * 24  # ~4320 bars
    log.warning(f"Fetching {target} BTC 1h bars (one-time)...")
    ohlcv = ex.fetch_ohlcv_paginated("BTC/USDT:USDT", target=target, timeframe="1h")
    BTC_1H_CACHE.write_text(json.dumps(ohlcv))
    return ohlcv


def build_btc_bias_timeline(adx_threshold: float | None) -> dict[int, str]:
    """
    Returns {bar_ts_ms: bias_state}. Reads BTC 1h, computes ADX + trend,
    then maps each 1h bar's bias state forward in time.

    adx_threshold = None means no gate (bias always 'both')
    """
    if adx_threshold is None:
        return {}  # signal: no gating

    btc_1h = fetch_btc_1h()
    if not btc_1h or len(btc_1h) < 50:
        return {}

    # Compute indicators on 1h
    pre = precompute_indicators(btc_1h)
    timeline = {}
    for i in range(WARMUP_BARS, len(btc_1h)):
        try:
            m = metrics_at(pre, i)
            adx_v = m["adx"]
            trend = m["trend"]
            ts_ms = btc_1h[i][0]
            if adx_v <= adx_threshold:
                bias = "both"
            else:
                bias = "long" if trend == "up" else "short" if trend == "down" else "both"
            timeline[ts_ms] = bias
        except Exception:
            continue
    return timeline


def get_bias_at(timeline: dict[int, str], ts_ms: int) -> str:
    """Find the most recent bias state at or before ts_ms."""
    if not timeline:
        return "both"
    sorted_ts = sorted(timeline.keys())
    bias = "both"
    for t in sorted_ts:
        if t <= ts_ms:
            bias = timeline[t]
        else:
            break
    return bias


def simulate_with_bias(symbol: str, ohlcv: list, level: str, settings_obj, bias_timeline: dict) -> dict:
    """Bar-by-bar simulator with bias gating applied at each entry decision."""
    if len(ohlcv) < WARMUP_BARS + 10:
        return _aggregate(symbol, [], ohlcv)

    pre = precompute_indicators(ohlcv)
    trades = []
    open_pos = None
    open_trade = None

    # Build sorted bias timeline for fast lookup
    sorted_bias_ts = sorted(bias_timeline.keys()) if bias_timeline else []
    current_bias = "both"
    bias_idx = 0

    for i in range(WARMUP_BARS, len(ohlcv)):
        ts_ms = ohlcv[i][0]
        # Update bias state to latest known at this ts
        while bias_idx < len(sorted_bias_ts) and sorted_bias_ts[bias_idx] <= ts_ms:
            current_bias = bias_timeline[sorted_bias_ts[bias_idx]]
            bias_idx += 1

        high = ohlcv[i][2]
        low = ohlcv[i][3]
        close = ohlcv[i][4]

        if open_pos is not None:
            sl_hit, tp_hit = _check_sl_tp(open_pos, high, low)
            if sl_hit:
                open_trade.exit_idx = i
                open_trade.exit_ts_ms = ts_ms
                open_trade.exit_price = open_pos["sl"]
                open_trade.exit_reason = "SL"
                open_trade.pnl = _pnl(open_pos, open_pos["sl"])
                trades.append(open_trade)
                open_pos = None; open_trade = None
                continue
            if tp_hit:
                open_trade.exit_idx = i
                open_trade.exit_ts_ms = ts_ms
                open_trade.exit_price = open_pos["tp"]
                open_trade.exit_reason = "TP"
                open_trade.pnl = _pnl(open_pos, open_pos["tp"])
                trades.append(open_trade)
                open_pos = None; open_trade = None
                continue
            try:
                m = metrics_at(pre, i)
                from core.rules import rule_close
                close_reason = rule_close({"side": open_pos["side"]}, m)
            except Exception:
                close_reason = None
            if close_reason:
                open_trade.exit_idx = i
                open_trade.exit_ts_ms = ts_ms
                open_trade.exit_price = close
                open_trade.exit_reason = "momentum"
                open_trade.pnl = _pnl(open_pos, close)
                trades.append(open_trade)
                open_pos = None; open_trade = None
                continue

        if open_pos is None:
            try:
                m = metrics_at(pre, i)
            except Exception:
                continue
            d = rule_signal(m, level=level)
            # Apply bias gate
            if current_bias == "long" and d["action"] == "SELL":
                continue
            if current_bias == "short" and d["action"] == "BUY":
                continue
            if d["action"] == "BUY":
                open_pos = _open_position("long", close, settings_obj)
                open_trade = SimTrade(symbol=symbol, side="long", entry_idx=i, entry_ts_ms=ts_ms,
                                       entry_price=close, qty=open_pos["qty"])
            elif d["action"] == "SELL":
                open_pos = _open_position("short", close, settings_obj)
                open_trade = SimTrade(symbol=symbol, side="short", entry_idx=i, entry_ts_ms=ts_ms,
                                       entry_price=close, qty=open_pos["qty"])

    return _aggregate(symbol, trades, ohlcv)


def main():
    # Monkey-patch get_effective_bias to always return "both" (so we control bias purely from script)
    import core.rules
    core.rules._apply_direction_bias = lambda d: d  # disable runtime bias

    variants = [
        ("No gate (always both)", None),
        ("ADX ≥ 20 (strict)", 20),
        ("ADX ≥ 25 (current)", 25),
        ("ADX ≥ 30 (loose)", 30),
        ("ADX ≥ 35 (very loose)", 35),
    ]

    print("=== Bias-gate threshold comparison (180d, 36 symbols, scout) ===\n")

    # Pre-load all symbol caches
    symbol_data = {}
    for sym in settings.symbols:
        d = load_cache(sym)
        if d:
            symbol_data[sym] = d
    print(f"Loaded {len(symbol_data)}/{len(settings.symbols)} symbol caches\n")

    # Pre-build timeline for each variant
    timelines = {}
    for label, thr in variants:
        timelines[label] = build_btc_bias_timeline(thr)

    # Run each variant
    results_by_variant = {}
    for label, thr in variants:
        total_trades = 0
        total_wins = 0
        total_pnl = 0.0
        per_sym = []
        timeline = timelines[label]
        for sym, ohlcv in symbol_data.items():
            res = simulate_with_bias(sym, ohlcv, get_level(), settings, timeline)
            total_trades += res["trades"]
            total_wins += res["wins"]
            total_pnl += res["net_pnl"]
            per_sym.append((sym, res["trades"], res["wr"], res["net_pnl"]))
        wr = (total_wins / total_trades * 100) if total_trades else 0
        results_by_variant[label] = {
            "trades": total_trades,
            "wins": total_wins,
            "wr": wr,
            "net": total_pnl,
        }

    # Summary table
    print(f"{'Variant':<28s} {'Trades':>8s} {'WR':>7s} {'Net':>10s} {'Δ vs current':>14s}")
    print("-" * 75)
    baseline = results_by_variant.get("ADX ≥ 25 (current)", {}).get("net", 0)
    for label, _ in variants:
        r = results_by_variant[label]
        delta = r["net"] - baseline
        delta_str = f"+${delta:.0f}" if delta >= 0 else f"-${abs(delta):.0f}"
        print(f"{label:<28s} {r['trades']:>8d} {r['wr']:>6.1f}% ${r['net']:>+8.0f} {delta_str:>14s}")
    print()

    # Trade count by direction
    print("Δ trades vs no-gate (estimating how many entries were blocked):")
    nogate = results_by_variant["No gate (always both)"]["trades"]
    for label, _ in variants:
        if label == "No gate (always both)":
            continue
        blocked = nogate - results_by_variant[label]["trades"]
        print(f"  {label:<28s} blocked {blocked:>4d} entries  ({100*blocked/nogate:.1f}% of all signals)")


if __name__ == "__main__":
    main()
