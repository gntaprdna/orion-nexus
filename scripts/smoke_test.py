"""One-shot smoke test — runs the pipeline once, no scheduler, no Telegram.

Usage:
    python scripts/smoke_test.py            # all stages
    python scripts/smoke_test.py exchange   # just exchange + indicators
    python scripts/smoke_test.py signal     # exchange + signal agent
    python scripts/smoke_test.py order      # exchange + order agent
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path

# Make project root importable when run from anywhere
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agents.order_agent import run_order_agent  # noqa: E402
from agents.signal_agent import run_signal_agent  # noqa: E402
from config.settings import settings  # noqa: E402
from core.exchange import Exchange  # noqa: E402
from core.strategy import compute_indicators  # noqa: E402


logging.basicConfig(
    level="INFO",
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("smoke")


class PrintNotifier:
    """Stub notifier — prints instead of sending Telegram messages."""

    async def send(self, text: str) -> None:
        print(f"\n📨 [notify]\n{text}\n")


def banner(title: str) -> None:
    print(f"\n{'=' * 60}\n  {title}\n{'=' * 60}")


def stage_env() -> None:
    banner("ENV CHECK")
    keys = {
        "BYBIT_API_KEY": bool(settings.bybit_api_key),
        "BYBIT_API_SECRET": bool(settings.bybit_api_secret),
        "BYBIT_DEMO": settings.bybit_demo,
        "OPENROUTER_API_KEY": bool(settings.openrouter_api_key),
        "TELEGRAM_BOT_TOKEN": bool(settings.telegram_bot_token),
        "DRY_RUN": settings.dry_run,
        "symbols": settings.symbols,
        "timeframe": settings.timeframe,
        "trading_mode": settings.trading_mode,
        "leverage": settings.leverage,
    }
    for k, v in keys.items():
        mark = "✅" if v else "❌"
        print(f"  {mark} {k}: {v}")
    if not settings.openrouter_api_key:
        print("\n  ⚠️  No OPENROUTER_API_KEY — agents will fall back to SKIP/HOLD.")
    if not settings.bybit_api_key:
        print("  ⚠️  No BYBIT_API_KEY — public OHLCV may work, balance/positions will fail.")


def stage_exchange(exchange: Exchange) -> None:
    banner("EXCHANGE + INDICATORS")
    for sym in settings.symbols:
        try:
            ohlcv = exchange.fetch_ohlcv(sym, limit=200)
            metrics = compute_indicators(ohlcv)
            print(
                f"  ✅ {sym:<16} {len(ohlcv)} candles  "
                f"price={metrics['price']} RSI={metrics['rsi']} "
                f"MACD={metrics['macd_state']} BBpos={metrics['bb_position']}"
            )
        except Exception as e:
            print(f"  ❌ {sym}: {e}")


def stage_balance(exchange: Exchange) -> None:
    banner("WALLET + POSITIONS")
    if not settings.bybit_api_key:
        print("  ⏭  skipped (no API key)")
        return
    try:
        wallet = exchange.fetch_unified_wallet()
        if wallet.get("error"):
            print(f"  ⚠️ wallet: {wallet['error']}")
        else:
            print(f"  ✅ total equity: ${wallet['totalEquity']:,.2f}")
            for c in wallet.get("coins", []):
                print(f"       {c['coin']:<6} {c['wallet']:>14,.4f}  ${c['usd_value']:,.2f}")
        positions = exchange.fetch_positions()
        print(f"  ✅ positions: {len(positions)}")
        for p in positions:
            print(
                f"       {p.get('symbol'):<18} {p.get('side'):<5} "
                f"qty={p.get('contracts')} entry={p.get('entryPrice')} "
                f"mark={p.get('markPrice')} pnl={p.get('unrealizedPnl')}"
            )
    except Exception as e:
        print(f"  ❌ wallet/positions failed: {e}")


async def stage_signal(exchange: Exchange) -> None:
    banner("SIGNAL AGENT — one shot")
    notifier = PrintNotifier()
    await run_signal_agent(settings, exchange, notifier)


async def stage_order(exchange: Exchange) -> None:
    banner("ORDER AGENT — one shot")
    notifier = PrintNotifier()
    await run_order_agent(settings, exchange, notifier)


def stage_files() -> None:
    banner("DATA FILES")
    for name in ("decision-log.json", "lessons.json"):
        p = ROOT / "data" / name
        if not p.exists():
            print(f"  • {name}: (not yet written)")
            continue
        try:
            data = json.loads(p.read_text())
            print(f"  • {name}: {len(data)} entries")
            if data:
                print(f"       last: {data[-1]}")
        except Exception as e:
            print(f"  • {name}: read error: {e}")


async def main() -> None:
    target = sys.argv[1] if len(sys.argv) > 1 else "all"

    stage_env()
    exchange = Exchange(settings)

    if target in ("exchange", "all"):
        stage_exchange(exchange)
        stage_balance(exchange)

    if target in ("signal", "all"):
        await stage_signal(exchange)

    if target in ("order", "all"):
        await stage_order(exchange)

    stage_files()
    print("\n✅ smoke test done\n")


if __name__ == "__main__":
    asyncio.run(main())
