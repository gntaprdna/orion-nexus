"""Walk-forward audit of candidate symbols vs current universe baseline.

Tests fresh candidates (not in universe) for inclusion. Uses current production
config (scout level, ADX 35 bias gate). Criteria:
  - Net positive over 180d
  - ≥4/6 windows positive (regime stability)
  - PF ≥ 1.2 aggregate
  - WR ≥ 55%
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config.settings import settings
from core.backtest import simulate
from core.exchange import Exchange
from core.rules import get_level

logging.basicConfig(level="WARNING", format="%(levelname)s %(message)s")
log = logging.getLogger(__name__)

CANDIDATES = [
    "WIF/USDT:USDT", "TRX/USDT:USDT", "TON/USDT:USDT",
    "EIGEN/USDT:USDT", "OP/USDT:USDT", "PENGU/USDT:USDT",
    "RENDER/USDT:USDT", "ARB/USDT:USDT",
    "INJ/USDT:USDT", "CRV/USDT:USDT", "APT/USDT:USDT",
]

CACHE_DIR = ROOT / "data" / "report_cache"
LOOKBACK_DAYS = 180
TF_MIN = 15
CANDLES = LOOKBACK_DAYS * 24 * (60 // TF_MIN)


def cache_path(symbol: str) -> Path:
    safe = symbol.replace("/", "_").replace(":", "")
    return CACHE_DIR / f"{safe}_{LOOKBACK_DAYS}d_{TF_MIN}m.json"


def fetch_with_cache(ex: Exchange, symbol: str) -> list | None:
    p = cache_path(symbol)
    if p.exists():
        try:
            d = json.loads(p.read_text())
            if d and len(d) >= CANDLES * 0.9:
                return d
        except Exception:
            pass
    log.warning(f"fetching {symbol}...")
    try:
        ohlcv = ex.fetch_ohlcv_paginated(symbol, target=CANDLES, timeframe=f"{TF_MIN}m")
        if ohlcv:
            p.write_text(json.dumps(ohlcv))
        return ohlcv
    except Exception as e:
        log.error(f"fetch failed {symbol}: {e}")
        return None


def walk_forward(symbol: str, ohlcv: list, n_windows: int = 6) -> list[dict]:
    if len(ohlcv) < 1000:
        return []
    chunk = len(ohlcv) // n_windows
    out = []
    for i in range(n_windows):
        start = i * chunk
        end = (i + 1) * chunk if i < n_windows - 1 else len(ohlcv)
        c = ohlcv[start:end]
        if len(c) < 200:
            continue
        try:
            r = simulate(symbol, c, level=get_level(), settings=settings)
            out.append({"w": i + 1, "trades": r["trades"], "wr": r["wr"], "net": r["net_pnl"], "pf": r["profit_factor"]})
        except Exception as e:
            log.warning(f"  WF window {i+1} {symbol}: {e}")
    return out


def main():
    print(f"=== Candidate walk-forward audit ===")
    print(f"Strategy: {get_level()} | TF: {TF_MIN}m | Lookback: {LOOKBACK_DAYS}d | Candidates: {len(CANDIDATES)}\n")

    ex = Exchange(settings)

    # Disable runtime bias (we use scout pure rules + ADX 35 done by signal_agent at runtime,
    # but backtest doesn't apply bias here)
    import core.rules
    core.rules._apply_direction_bias = lambda d: d

    # Phase 1: fetch
    print("Fetching 180d data...")
    data = {}
    for i, sym in enumerate(CANDIDATES, 1):
        ohlcv = fetch_with_cache(ex, sym)
        if ohlcv:
            data[sym] = ohlcv
            print(f"  [{i:2d}/{len(CANDIDATES)}] {sym:20s} {len(ohlcv)} bars")
        else:
            print(f"  [{i:2d}/{len(CANDIDATES)}] {sym:20s} FAILED")
    print()

    # Phase 2: full 180d backtest per symbol
    print("Phase 2: 180d full backtest")
    print(f"{'symbol':<14s} {'trades':>7s} {'WR':>7s} {'net':>9s} {'PF':>6s} {'maxDD':>9s}")
    print("-" * 60)
    full_results = {}
    for sym, ohlcv in data.items():
        try:
            r = simulate(sym, ohlcv, level=get_level(), settings=settings)
            full_results[sym] = r
            short = sym.replace("/USDT:USDT", "")
            pf = r["profit_factor"]
            pf_s = "∞" if pf == float("inf") else f"{pf:.2f}"
            print(f"{short:<14s} {r['trades']:>7d} {r['wr']:>6.1f}% ${r['net_pnl']:>+7.0f} {pf_s:>6s} ${r['max_dd']:>6.0f}")
        except Exception as e:
            log.error(f"backtest {sym}: {e}")
    print()

    # Phase 3: walk-forward 6×30d
    print("Phase 3: walk-forward 6×30d per-window")
    print(f"{'symbol':<14s} {'W1':>6s} {'W2':>6s} {'W3':>6s} {'W4':>6s} {'W5':>6s} {'W6':>6s} {'sum':>7s} {'pos':>5s}")
    print("-" * 75)
    wf_results = {}
    for sym, ohlcv in data.items():
        wf = walk_forward(sym, ohlcv, n_windows=6)
        wf_results[sym] = wf
        short = sym.replace("/USDT:USDT", "")
        row = ""
        total = 0.0
        pos = 0
        for i in range(6):
            w = next((w for w in wf if w["w"] == i + 1), None)
            if w:
                row += f" ${w['net']:>+5.0f}"
                total += w["net"]
                if w["net"] > 0:
                    pos += 1
            else:
                row += "     —"
        print(f"{short:<14s} {row} ${total:>+5.0f} {pos}/6")
    print()

    # Verdict
    print("=== VERDICT (criteria: net>0, ≥4/6 pos, PF≥1.2, WR≥55%) ===")
    print()
    pass_list = []
    fail_list = []
    for sym, r in full_results.items():
        wf = wf_results.get(sym, [])
        pos = sum(1 for w in wf if w["net"] > 0)
        pf = r["profit_factor"]
        pass_net = r["net_pnl"] > 0
        pass_wf = pos >= 4
        pass_pf = pf >= 1.2 if pf != float("inf") else True
        pass_wr = r["wr"] >= 55
        all_pass = pass_net and pass_wf and pass_pf and pass_wr
        short = sym.replace("/USDT:USDT", "")
        check_net = "✓" if pass_net else "✗"
        check_wf = "✓" if pass_wf else "✗"
        check_pf = "✓" if pass_pf else "✗"
        check_wr = "✓" if pass_wr else "✗"
        verdict = "✅ ADD" if all_pass else "❌ skip"
        print(f"  {short:<14s} net={check_net} wf={check_wf}({pos}/6) pf={check_pf}({pf:.2f}) wr={check_wr}({r['wr']:.0f}%)  → {verdict}")
        if all_pass:
            pass_list.append((short, r["net_pnl"], pos))
        else:
            fail_list.append(short)
    print()
    print(f"Passed: {len(pass_list)}/{len(full_results)}")
    if pass_list:
        print("RECOMMEND ADD:")
        for s, net, pos in sorted(pass_list, key=lambda x: -x[1]):
            print(f"  {s:<14s} net ${net:+.0f}  {pos}/6 windows")


if __name__ == "__main__":
    main()
