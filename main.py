"""ONX entry point — schedules agents and starts Telegram polling."""
from __future__ import annotations

import asyncio
import logging
import signal
import sys

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from agents.order_agent import run_order_agent
from agents.signal_agent import run_signal_agent
from config.settings import settings
from core.exchange import Exchange
from core.notifier import Notifier
from core.rules import get_level


logging.basicConfig(
    level=settings.log_level,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("onx")


async def main() -> None:
    log.info(
        "ONX starting — symbols=%s mode=%s demo=%s dry_run=%s leverage=%sx",
        settings.symbols, settings.trading_mode, settings.bybit_demo, settings.dry_run,
        settings.leverage,
    )

    exchange = Exchange(settings)
    notifier = Notifier(settings, exchange)

    # Pre-warm auto-bias so the first scan sees a real BTC trend, not "both" default.
    from agents.signal_agent import _refresh_auto_bias
    try:
        await _refresh_auto_bias(exchange)
    except Exception as e:
        log.warning("auto-bias prewarm failed: %s", e)

    # Sync local position tracker on startup:
    #   1. Drop entries no longer open on Bybit (closed while bot was down)
    #   2. For currently-open positions NOT yet tracked, record them with
    #      "now" as open time. This is conservative — we don't know the real
    #      open time, so we restart the stale-clock from this moment instead
    #      of risking a false stale-close on a position that may be young.
    try:
        from memory.positions import (
            reconcile as positions_reconcile,
            get_open_time, record_open, all_tracked,
        )
        open_positions = exchange.fetch_positions()
        open_syms = {p["symbol"] for p in open_positions}
        dropped = positions_reconcile(open_syms)
        if dropped:
            log.info("position tracker: dropped %d stale entries on startup", dropped)

        added = 0
        for p in open_positions:
            sym = p.get("symbol")
            if sym and not get_open_time(sym):
                # Legacy/untracked open — initialize with current time
                record_open(
                    sym,
                    p.get("side", "?"),
                    float(p.get("contracts") or 0),
                    float(p.get("entryPrice") or 0),
                )
                added += 1
        if added:
            log.info("position tracker: initialized %d existing positions on startup", added)
    except Exception as e:
        log.warning("position tracker startup sync failed: %s", e)

    scheduler = AsyncIOScheduler()
    # Cron-aligned to bar close: fires N seconds after every multiple of
    # signal_interval_min minutes (e.g. 15m → xx:00:30, xx:15:30, xx:30:30,
    # xx:45:30). Reads iloc[-2] as the just-closed bar, so signals are stable
    # and entry happens within ~30s of bar close instead of mid-bar drift.
    # signal_agent fires 15s after order_agent to avoid same-tick contention.
    # APScheduler's misfire_grace_time bumped to 60s so a slow order_agent
    # cycle can't silently drop a signal scan.
    scheduler.add_job(
        run_signal_agent,
        CronTrigger(minute=f"*/{settings.signal_interval_min}", second=45),
        args=[settings, exchange, notifier],
        id="signal_agent",
        misfire_grace_time=60,
    )
    scheduler.add_job(
        run_order_agent,
        CronTrigger(minute=f"*/{settings.manage_interval_min}", second=30),
        args=[settings, exchange, notifier],
        id="order_agent",
        misfire_grace_time=60,
    )

    # Daily digest jobs — morning brief at 08:00 WIB, evening recap at 22:00 WIB,
    # heartbeats at 00/04/12/16/20 WIB (skip 08 + 22 covered by digests).
    from core.digest import build_morning_brief, build_evening_recap, build_heartbeat
    from core.timez import LOCAL_TZ
    from config.settings import reload_settings

    async def _send_morning():
        try:
            await notifier.send(build_morning_brief(exchange, settings))
        except Exception as e:
            log.warning("morning brief failed: %s", e)

    async def _send_evening():
        try:
            await notifier.send(build_evening_recap(exchange, settings))
        except Exception as e:
            log.warning("evening recap failed: %s", e)

    async def _send_heartbeat():
        try:
            await notifier.send(build_heartbeat(exchange, settings))
        except Exception as e:
            log.warning("heartbeat failed: %s", e)

    async def _check_config_reload():
        try:
            changed = reload_settings()
            if changed:
                lines = [f"🔄 <b>Config hot-reload</b>"]
                for attr, (old, new) in list(changed.items())[:8]:
                    if attr == "symbols":
                        lines.append(f"   symbols: <b>{len(old)}</b> → <b>{len(new)}</b>")
                    else:
                        lines.append(f"   {attr}: {old} → {new}")
                if len(changed) > 8:
                    lines.append(f"   <i>...and {len(changed)-8} more</i>")
                await notifier.send("\n".join(lines))
        except Exception as e:
            log.warning("config reload failed: %s", e)

    scheduler.add_job(
        _send_morning,
        CronTrigger(hour=8, minute=0, timezone=LOCAL_TZ),
        id="digest_morning",
    )
    scheduler.add_job(
        _send_evening,
        CronTrigger(hour=22, minute=0, timezone=LOCAL_TZ),
        id="digest_evening",
    )
    scheduler.add_job(
        _send_heartbeat,
        CronTrigger(hour="0,4,12,16,20", minute=0, timezone=LOCAL_TZ),
        id="heartbeat",
    )
    scheduler.add_job(
        _check_config_reload,
        CronTrigger(minute="*/2"),  # every 2 min — config changes aren't urgent
        id="config_reload_watch",
        misfire_grace_time=300,  # 5 min grace — silently runs when async loop frees up
    )

    scheduler.start()
    notifier.scheduler = scheduler

    await notifier.start()
    mode_label = settings.trading_mode + (
        f" {settings.leverage}×" if settings.trading_mode != "spot" and settings.leverage > 1 else ""
    )
    level_emoji = {"scout": "🦅", "smart": "⚖️", "safe": "🛡"}.get(get_level(), "⚖️")
    parts = [
        f"<b>{len(settings.symbols)}</b> symbols",
        mode_label,
        f"{level_emoji} {get_level()}",
    ]
    if not settings.dry_run and not settings.bybit_demo:
        parts.append("🚨 LIVE")
    sub = "  ·  ".join(parts)
    await notifier.send(f"🟢 <b>ONX online</b>\n   {sub}", with_keyboard=True)
    log.info("ONX ready.")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for s in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(s, stop.set)
    await stop.wait()

    log.info("Shutting down…")
    scheduler.shutdown(wait=False)
    await notifier.stop()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
