"""Replay historical OHLCV through the rule strategy.

Usage:
    python scripts/backtest.py                        # all symbols, current level, 1000 5m candles
    python scripts/backtest.py --level smart          # force a specific level
    python scripts/backtest.py --level all            # compare scout/smart/safe
    python scripts/backtest.py --symbols BTC,ETH,SOL  # subset
    python scripts/backtest.py --candles 500          # less history
    python scripts/backtest.py --candles 8640         # 1 month at 5m (paginates Bybit's 1k cap)
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config.settings import settings
from core.backtest import simulate
from core.exchange import Exchange
from core.rules import LEVELS, get_level


logging.basicConfig(level="WARNING", format="%(levelname)s %(message)s")


def fmt_money(n: float) -> str:
    return f"${n:,.2f}"


def fmt_pct(n: float) -> str:
    return f"{n:.1f}%"


def fetch_one(exchange: Exchange, symbol: str, candles: int) -> list[list[float]]:
    if candles > 1000:
        return exchange.fetch_ohlcv_paginated(symbol, target=candles)
    return exchange.fetch_ohlcv(symbol, limit=candles)


def print_per_symbol(rows: list[dict]) -> None:
    print()
    print(f"{'symbol':<22} {'trades':>7} {'WR':>7} {'net':>10} {'PF':>6} {'maxDD':>10}")
    print("-" * 70)
    for r in sorted(rows, key=lambda x: -x["net_pnl"]):
        pf = r["profit_factor"]
        pf_s = "∞" if pf == float("inf") else f"{pf:.2f}"
        print(
            f"{r['symbol']:<22} {r['trades']:>7} "
            f"{fmt_pct(r['wr']):>7} {fmt_money(r['net_pnl']):>10} "
            f"{pf_s:>6} {fmt_money(r['max_dd']):>10}"
        )


def aggregate(rows: list[dict]) -> dict:
    total_trades = sum(r["trades"] for r in rows)
    total_wins = sum(r["wins"] for r in rows)
    total_losses = sum(r["losses"] for r in rows)
    total_pnl = sum(r["net_pnl"] for r in rows)
    decided = total_wins + total_losses
    wr = (total_wins / decided * 100) if decided else 0
    sum_w = sum(r["avg_win"] * r["wins"] for r in rows)
    sum_l = sum(abs(r["avg_loss"]) * r["losses"] for r in rows)
    pf = (sum_w / sum_l) if sum_l else (float("inf") if sum_w else 0)
    return {
        "trades": total_trades,
        "wins": total_wins,
        "losses": total_losses,
        "wr": wr,
        "net_pnl": total_pnl,
        "profit_factor": pf,
    }


def print_aggregate(label: str, agg: dict) -> None:
    pf = agg["profit_factor"]
    pf_s = "∞" if pf == float("inf") else f"{pf:.2f}"
    print(
        f"\n[{label}]  trades {agg['trades']}  ·  "
        f"{agg['wins']}W / {agg['losses']}L  ·  WR {fmt_pct(agg['wr'])}  ·  "
        f"net {fmt_money(agg['net_pnl'])}  ·  PF {pf_s}"
    )


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--symbols", help="comma-separated bases (e.g. BTC,ETH) or 'all'", default="all")
    p.add_argument("--level", help="scout|smart|safe|all", default=None)
    p.add_argument("--candles", type=int, default=1000)
    args = p.parse_args()

    if args.symbols.lower() == "all":
        targets = settings.symbols
    else:
        wanted = {s.strip().upper() for s in args.symbols.split(",")}
        targets = [s for s in settings.symbols if s.split("/")[0].upper() in wanted]
        if not targets:
            print("⚠️ no matching symbols")
            sys.exit(1)

    if args.level == "all":
        levels = list(LEVELS)
    elif args.level:
        if args.level not in LEVELS:
            print(f"⚠️ unknown level {args.level}")
            sys.exit(1)
        levels = [args.level]
    else:
        levels = [get_level()]

    exchange = Exchange(settings)

    tf_minutes = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60, "4h": 240, "1d": 1440}
    span_min = args.candles * tf_minutes.get(settings.timeframe, 5)
    if span_min >= 1440:
        span_label = f"~{span_min/1440:.1f}d"
    else:
        span_label = f"~{span_min/60:.1f}h"

    print(f"backtest  ·  {len(targets)} symbols  ·  {args.candles} candles ({span_label})  ·  "
          f"timeframe {settings.timeframe}  ·  notional ${settings.trade_amount_usdt}  ·  "
          f"SL {settings.stop_loss_pct}%  TP {settings.take_profit_pct}%")

    # Fetch once, simulate per level — saves N×levels redundant API calls.
    print(f"\nfetching {len(targets)} symbols…")
    cache: dict[str, list[list[float]]] = {}
    for s in targets:
        try:
            cache[s] = fetch_one(exchange, s, args.candles)
        except Exception as e:
            print(f"⚠️ fetch {s}: {e}")

    for lvl in levels:
        print(f"\n{'='*72}\nlevel: {lvl}\n{'='*72}")
        rows = []
        for s, ohlcv in cache.items():
            try:
                rows.append(simulate(s, ohlcv, level=lvl, settings=settings))
            except Exception as e:
                print(f"⚠️ sim {s}: {e}")
        if rows:
            print_per_symbol(rows)
            print_aggregate(lvl, aggregate(rows))


if __name__ == "__main__":
    main()
