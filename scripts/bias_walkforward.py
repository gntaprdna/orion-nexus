"""Walk-forward (6 × 30d) per-window comparison of bias-gate thresholds.

For each 30d window, runs all 5 bias variants on the universe and reports
per-window net PnL. Shows whether ADX 35 / no-gate / current are
consistently better, or just lucky in a single window.
"""
from __future__ import annotations

import json
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config.settings import settings
from core.rules import get_level

logging.basicConfig(level="WARNING", format="%(levelname)s %(message)s")
log = logging.getLogger(__name__)

# Reuse helpers from bias_compare
sys.path.insert(0, str(ROOT / "scripts"))
from bias_compare import (
    load_cache, fetch_btc_1h, build_btc_bias_timeline,
    simulate_with_bias,
)

# Disable runtime bias (we control it from script)
import core.rules
core.rules._apply_direction_bias = lambda d: d


VARIANTS = [
    ("No gate", None),
    ("ADX≥20", 20),
    ("ADX≥25", 25),
    ("ADX≥30", 30),
    ("ADX≥35", 35),
]


def main():
    n_windows = 6
    print(f"=== Bias-gate walk-forward (6 × 30d, scout) ===\n")

    # Load all caches once
    symbol_data = {}
    for sym in settings.symbols:
        d = load_cache(sym)
        if d:
            symbol_data[sym] = d
    if not symbol_data:
        print("No cached data — run build_report.py first")
        return

    # Pick reference symbol length for window sizing
    ref_len = len(next(iter(symbol_data.values())))
    chunk = ref_len // n_windows
    print(f"Reference window size: {chunk} bars ≈ {chunk * 15 / (60*24):.0f} days\n")

    # Pre-build bias timelines (once for full 180d, then slice per window via ts)
    timelines = {label: build_btc_bias_timeline(thr) for label, thr in VARIANTS}

    # Run each variant per window
    # Storage: results[label][window_idx] = {trades, wr, net}
    results = {label: [] for label, _ in VARIANTS}

    for w in range(n_windows):
        start = w * chunk
        end = (w + 1) * chunk if w < n_windows - 1 else ref_len

        # Slice each symbol to this window
        for label, _ in VARIANTS:
            total_trades = 0
            total_wins = 0
            total_pnl = 0.0
            for sym, ohlcv in symbol_data.items():
                if len(ohlcv) < end:
                    continue
                window_ohlcv = ohlcv[start:end]
                if len(window_ohlcv) < 100:
                    continue
                res = simulate_with_bias(sym, window_ohlcv, get_level(), settings, timelines[label])
                total_trades += res["trades"]
                total_wins += res["wins"]
                total_pnl += res["net_pnl"]
            wr = (total_wins / total_trades * 100) if total_trades else 0
            results[label].append({"trades": total_trades, "wr": wr, "net": total_pnl})

    # Header
    print(f"{'Variant':<14s} " + " ".join(f"{'W'+str(i+1):>10s}" for i in range(n_windows)) + f" {'Sum':>10s}  {'Avg WR':>7s}  {'Pos W':>6s}")
    print("-" * (14 + 11*n_windows + 12 + 9 + 8))
    for label, _ in VARIANTS:
        row_str = ""
        total_net = 0.0
        wins_count = 0
        wr_sum = 0.0
        wr_n = 0
        for r in results[label]:
            net = r["net"]
            total_net += net
            if net > 0:
                wins_count += 1
            if r["trades"] > 0:
                wr_sum += r["wr"]
                wr_n += 1
            color = "" if net == 0 else ("+" if net > 0 else "")
            row_str += f"  ${net:>+7.0f}"
        avg_wr = wr_sum / wr_n if wr_n else 0
        print(f"{label:<14s} {row_str}  ${total_net:>+7.0f}  {avg_wr:>6.1f}%  {wins_count}/{n_windows}")

    print()
    # Per-window winners
    print("Best variant per window (highest net):")
    for w in range(n_windows):
        best_label = max(VARIANTS, key=lambda x: results[x[0]][w]["net"])[0]
        best_net = results[best_label][w]["net"]
        print(f"  W{w+1}: {best_label}  ${best_net:+.0f}")

    print()
    # Worst variant per window
    print("Worst variant per window (lowest net):")
    for w in range(n_windows):
        worst_label = min(VARIANTS, key=lambda x: results[x[0]][w]["net"])[0]
        worst_net = results[worst_label][w]["net"]
        print(f"  W{w+1}: {worst_label}  ${worst_net:+.0f}")

    print()
    # Rank stability analysis
    print("Rank consistency (lower = more stable position):")
    for label, _ in VARIANTS:
        ranks = []
        for w in range(n_windows):
            sorted_variants = sorted(VARIANTS, key=lambda x: -results[x[0]][w]["net"])
            rank = next(i for i, v in enumerate(sorted_variants) if v[0] == label) + 1
            ranks.append(rank)
        avg_rank = sum(ranks) / len(ranks)
        spread = max(ranks) - min(ranks)
        print(f"  {label:<14s} ranks {ranks}  avg {avg_rank:.1f}  spread {spread}")


if __name__ == "__main__":
    main()
