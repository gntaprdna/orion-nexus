"""Telegram bot: command handlers + outgoing notifications + free-chat LLM."""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    Defaults,
    MessageHandler,
    filters,
)

from core.backtest import simulate
from core.keyboards import MENU_HEADER, REPLY_KB_MAP, back_kb, main_menu_kb, reply_kb, strategy_kb
from core.format import (
    backtest_msg,
    halt_msg,
    heatmap_msg,
    history_msg,
    lessons_msg,
    log_msg,
    monitor_msg,
    portfolio_msg,
    positions_msg,
    scan_msg,
    stats_msg,
    status_msg,
    today_msg,
    why_msg,
)
from core.rules import LEVELS, get_level, set_level
from core.runtime import (
    DIRECTION_BIAS,
    get_direction_bias,
    get_stats_start_ts_ms,
    is_paused,
    pause,
    reset_stats,
    resume,
    set_direction_bias,
)
from core.strategy import compute_indicators
from core.rules import rule_signal
from memory.decision_log import recent_decisions
from memory.lessons import load_lessons
from memory.stats import multi_period_stats, today_stats, trade_stats


log = logging.getLogger(__name__)


def _money_str(n: float) -> str:
    return f"${n:+,.2f}"


HELP_TEXT = (
    "🤖 <b>ONX commands</b>\n"
    "\n"
    "<b>🎯 Menu</b>\n"
    "  /menu — interactive button menu\n"
    "\n"
    "<b>📊 Watch</b>\n"
    "  /portfolio — full snapshot\n"
    "  /status — wallet &amp; flags\n"
    "  /positions — open positions\n"
    "  /stats — multi-period WR &amp; PnL\n"
    "  /monitor — rolling WR &amp; strategy\n"
    "  /today — today's PnL summary\n"
    "  /heatmap — all symbols at a glance\n"
    "  /scan &lt;sym&gt; — one symbol on demand\n"
    "  /why &lt;sym&gt; — last decision for a symbol\n"
    "  /log — last 5 decisions\n"
    "  /lessons — closed-trade lessons\n"
    "  /history — Bybit closed PnL (last 10)\n"
    "  /perf — per-symbol PnL since checkpoint\n"
    "  /equity — cumulative PnL curve (image)\n"
    "  /backtest — replay rules over recent candles\n"
    "  /calendar — monthly PnL heatmap (image)\n"
    "\n"
    "<b>🎛 Control</b>\n"
    "  /signal — run a scan now\n"
    "  /strategy &lt;scout|smart|safe&gt; — override level\n"
    "  /bias &lt;long|short|both&gt; — direction filter\n"
    "  /quiet — silence scan messages (entries still notify)\n"
    "  /loud — re-enable scan messages\n"
    "  /pause — stop new entries\n"
    "  /resume — re-enable entries\n"
    "  /halt — close all + pause (panic)\n"
    "  /close [symbol] — close one symbol (or preview mass close)\n"
    "  /preview_close — show SL/TP distance for each open position\n"
    "\n"
    "<b>⚙️ Other</b>\n"
    "  /help — this menu\n"
    "  /stop — graceful shutdown"
)


class Notifier:
    def __init__(self, settings: Any, exchange: Any) -> None:
        self._s = settings
        self._exchange = exchange
        self.scheduler = None
        self._app: Optional[Application] = None
        self._chat_id = settings.telegram_chat_id

    async def start(self) -> None:
        if not self._s.telegram_bot_token:
            log.warning("TELEGRAM_BOT_TOKEN missing — notifier disabled")
            return
        defaults = Defaults(parse_mode=ParseMode.HTML)
        # Bump default 5s timeouts — Indonesian + Bybit-DoT routing makes photo
        # uploads (calendar PNG) regularly take 5–15s; default would error.
        self._app = (
            Application.builder()
            .token(self._s.telegram_bot_token)
            .defaults(defaults)
            .read_timeout(30)
            .write_timeout(30)
            .connect_timeout(15)
            .pool_timeout(15)
            .build()
        )
        self._app.add_error_handler(self._on_error)
        self._app.add_handler(CommandHandler(["start", "menu"], self._cmd_menu))
        self._app.add_handler(CommandHandler("help", self._cmd_help))
        self._app.add_handler(CallbackQueryHandler(self._on_callback))
        self._app.add_handler(CommandHandler("status", self._cmd_status))
        self._app.add_handler(CommandHandler("portfolio", self._cmd_portfolio))
        self._app.add_handler(CommandHandler("signal", self._cmd_signal))
        self._app.add_handler(CommandHandler("positions", self._cmd_positions))
        self._app.add_handler(CommandHandler("close", self._cmd_close))
        self._app.add_handler(CommandHandler(["preview_close", "previewclose"], self._cmd_preview_close))
        self._app.add_handler(CommandHandler("lessons", self._cmd_lessons))
        self._app.add_handler(CommandHandler("log", self._cmd_log))
        self._app.add_handler(CommandHandler("tiers", self._cmd_tiers))
        self._app.add_handler(CommandHandler("explain", self._cmd_explain))
        self._app.add_handler(CommandHandler(["ai", "ask"], self._cmd_ai))
        self._app.add_handler(CommandHandler("monitor", self._cmd_monitor))
        self._app.add_handler(CommandHandler("strategy", self._cmd_strategy))
        self._app.add_handler(CommandHandler("bias", self._cmd_bias))
        self._app.add_handler(CommandHandler("pause", self._cmd_pause))
        self._app.add_handler(CommandHandler("resume", self._cmd_resume))
        self._app.add_handler(CommandHandler("halt", self._cmd_halt))
        self._app.add_handler(CommandHandler("today", self._cmd_today))
        self._app.add_handler(CommandHandler("heatmap", self._cmd_heatmap))
        self._app.add_handler(CommandHandler("scan", self._cmd_scan))
        self._app.add_handler(CommandHandler("why", self._cmd_why))
        self._app.add_handler(CommandHandler("history", self._cmd_history))
        self._app.add_handler(CommandHandler("stats", self._cmd_stats))
        self._app.add_handler(CommandHandler("backtest", self._cmd_backtest))
        self._app.add_handler(CommandHandler("calendar", self._cmd_calendar))
        self._app.add_handler(CommandHandler("perf", self._cmd_perf))
        self._app.add_handler(CommandHandler("equity", self._cmd_equity))
        self._app.add_handler(CommandHandler("quiet", self._cmd_quiet))
        self._app.add_handler(CommandHandler("loud", self._cmd_loud))
        self._app.add_handler(CommandHandler(["reset_stats", "resetstats"], self._cmd_reset_stats))
        self._app.add_handler(CommandHandler("stop", self._cmd_stop))
        self._app.add_handler(MessageHandler(
            filters.TEXT & ~filters.COMMAND & filters.Regex("^(" + "|".join(
                btn.replace("(", r"\(").replace(")", r"\)")
                for btn in REPLY_KB_MAP
            ) + ")$"),
            self._on_reply_button,
        ))
        self._app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self._free_chat))
        await self._app.initialize()
        await self._app.start()
        await self._app.updater.start_polling()

    async def stop(self) -> None:
        if not self._app:
            return
        await self._app.updater.stop()
        await self._app.stop()
        await self._app.shutdown()

    async def send(self, text: str, with_keyboard: bool = False, with_panic: bool = False) -> None:
        if not self._app or not self._chat_id:
            log.info("[notify] %s", text)
            return
        try:
            kwargs: dict = {"chat_id": self._chat_id, "text": text}
            if with_keyboard:
                kwargs["reply_markup"] = reply_kb()
            elif with_panic:
                from core.keyboards import panic_kb
                kwargs["reply_markup"] = panic_kb()
            await self._app.bot.send_message(**kwargs)
        except Exception as e:
            log.warning("Telegram send failed: %s", e)

    async def _on_error(self, update: object, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        """Catch-all for handler exceptions — log + notify the user."""
        err = ctx.error
        log.warning("handler error: %s: %s", type(err).__name__, err)
        try:
            chat = getattr(getattr(update, "effective_chat", None), "id", None) or self._chat_id
            if not chat:
                return
            from telegram.error import TimedOut, NetworkError
            if isinstance(err, (TimedOut, NetworkError)):
                msg = f"⏱ <i>Telegram network hiccup ({type(err).__name__}). Retry the command.</i>"
            else:
                msg = f"⚠️ <code>{type(err).__name__}: {str(err)[:200]}</code>"
            await self._app.bot.send_message(chat_id=chat, text=msg)
        except Exception:
            pass  # don't let the error handler itself crash

    def _auth(self, update: Update) -> bool:
        allowed = self._s.telegram_allowed_user_ids
        if not allowed:
            return True
        return bool(update.effective_user and update.effective_user.id in allowed)

    async def _cmd_help(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        await update.message.reply_text(HELP_TEXT)

    async def _cmd_menu(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        # Show persistent bottom keyboard + inline menu
        await update.message.reply_text("⌨️", reply_markup=reply_kb())
        await update.message.reply_text(MENU_HEADER, reply_markup=main_menu_kb())

    # ---- text builders shared by slash + callback paths ----
    def _build_status(self) -> str:
        wallet = self._exchange.fetch_unified_wallet()
        positions = self._exchange.fetch_positions()
        return status_msg(
            symbols=self._s.symbols, mode=self._s.trading_mode,
            leverage=self._s.leverage, demo=self._s.bybit_demo,
            dry_run=self._s.dry_run, level=get_level(),
            wallet=wallet, positions=positions,
        )

    def _build_portfolio(self) -> str:
        wallet = self._exchange.fetch_unified_wallet()
        positions = self._exchange.fetch_positions()
        rows = self._exchange.fetch_closed_pnl(limit=100)
        start = get_stats_start_ts_ms()
        if start:
            rows = [r for r in rows if r.get("ts_ms", 0) >= start]
        ms = multi_period_stats(rows)
        return portfolio_msg(
            wallet=wallet, positions=positions,
            realized_today=ms["today"], realized_all=ms["all"],
            leverage=self._s.leverage, level=get_level(),
        )

    def _build_positions(self) -> str:
        return positions_msg(self._exchange.fetch_positions())

    def _build_history(self) -> str:
        return history_msg(self._exchange.fetch_closed_pnl(limit=50), n=10)

    def _build_stats(self) -> str:
        rows = self._exchange.fetch_closed_pnl(limit=100)
        start = get_stats_start_ts_ms()
        if start:
            rows = [r for r in rows if r.get("ts_ms", 0) >= start]
        return stats_msg(multi_period_stats(rows), level=get_level())

    def _build_today(self) -> str:
        rows = self._exchange.fetch_closed_pnl(limit=100)
        start = get_stats_start_ts_ms()
        if start:
            rows = [r for r in rows if r.get("ts_ms", 0) >= start]
        return today_msg(multi_period_stats(rows)["today"], level=get_level())

    def _build_log(self) -> str:
        return log_msg(recent_decisions(5))

    def _build_lessons(self) -> str:
        return lessons_msg(load_lessons(limit=10))

    def _build_heatmap(self) -> str:
        rows = []
        for sym in self._s.symbols:
            base = sym.split("/")[0]
            try:
                metrics = compute_indicators(self._exchange.fetch_ohlcv(sym, limit=200))
                decision = rule_signal(metrics)
                rows.append({"base": base, "metrics": metrics, "action": decision["action"]})
            except Exception as e:
                rows.append({"base": base, "error": type(e).__name__})
        return heatmap_msg(rows)

    def _toggle_pause(self) -> str:
        if is_paused():
            resume()
            return "▶️ <b>Resumed</b>\n   <i>orders will fire on next scan</i>"
        pause("manual")
        return "⏸ <b>Paused</b>\n   <i>scans continue, no new orders</i>"

    async def _on_callback(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        cb = update.callback_query
        if not cb:
            return
        await cb.answer()  # dismiss loading spinner
        data = cb.data or ""
        text: str | None = None
        kb = back_kb()

        try:
            if data == "menu:main":
                await cb.edit_message_text(MENU_HEADER, reply_markup=main_menu_kb())
                return
            if data.startswith("panic:"):
                # Inline panic-action buttons attached to scan/event messages
                action = data.split(":", 1)[1]
                if action == "status":
                    await cb.message.reply_text(self._build_status())
                elif action == "positions":
                    await cb.message.reply_text(self._build_positions())
                elif action == "halt":
                    # Close all + pause; mirrors /halt command
                    positions = self._exchange.fetch_positions()
                    closed = 0
                    for p in positions:
                        try:
                            r = self._exchange.close_position(p)
                            if not r.get("skipped"):
                                closed += 1
                        except Exception:
                            pass
                    pause(reason="panic button")
                    await cb.message.reply_text(
                        f"🛑 <b>Halt</b>\n   closed {closed}/{len(positions)}, bot paused"
                    )
                return
            if data == "preview:close_all":
                # User confirmed mass close from preview screen
                positions = self._exchange.fetch_positions()
                if not positions:
                    await cb.edit_message_text("📊 <i>nothing to close</i>", reply_markup=None)
                    return
                lines = ["🤚 <b>Manual close all</b>", ""]
                ok = 0
                total_pnl = 0
                for p in positions:
                    base = (p.get("symbol") or "").split("/")[0]
                    side = p.get("side", "?")
                    side_emoji = "🟢" if side == "long" else "🔴" if side == "short" else "⚪"
                    pnl = float(p.get("unrealizedPnl") or 0)
                    entry = float(p.get("entryPrice") or 0)
                    mark = float(p.get("markPrice") or 0)
                    pct = (mark / entry - 1) * 100 if entry else 0
                    if side == "short":
                        pct = -pct
                    pnl_emoji = "📈" if pnl >= 0 else "📉"
                    try:
                        r = self._exchange.close_position(p)
                        if r.get("skipped"):
                            lines.append(f"   {side_emoji} <b>{base}</b>  ⚠️ {r['skipped']}")
                        else:
                            ok += 1
                            total_pnl += pnl
                            try:
                                from memory.positions import mark_manual_close
                                mark_manual_close(p.get("symbol", ""))
                            except Exception:
                                pass
                            lines.append(
                                f"   {side_emoji} <b>{base}</b> {side}  {pnl_emoji} <b>${pnl:+.2f}</b>  <i>({pct:+.2f}%)</i>"
                            )
                    except Exception as e:
                        lines.append(f"   {side_emoji} <b>{base}</b>  ⚠️ {type(e).__name__}")
                lines.append("")
                total_emoji = "✅" if total_pnl > 0 else "❌" if total_pnl < 0 else "⚪"
                lines.append(f"<b>{ok}/{len(positions)} closed</b>  ·  {total_emoji} net <b>${total_pnl:+.2f}</b>")
                await cb.edit_message_text("\n".join(lines), reply_markup=None)
                return
            if data.startswith("perf:"):
                rest = data.split(":", 1)[1]
                if rest == "noop":
                    return  # current page indicator — no action
                try:
                    page = int(rest)
                except ValueError:
                    return
                text, kb = self._build_perf(page=page)
                await cb.edit_message_text(text, reply_markup=kb)
                return
            if data == "menu:strategy":
                cur = get_level()
                emoji = {"scout": "🦅", "smart": "⚖️", "safe": "🛡"}.get(cur, "⚖️")
                await cb.edit_message_text(
                    f"⚙️ <b>Strategy</b>\n   current: {emoji} <b>{cur}</b>",
                    reply_markup=strategy_kb(),
                )
                return
            if data.startswith("lvl:"):
                target = data.split(":", 1)[1]
                old = get_level()
                if target == old:
                    text = f"already on <b>{target}</b>"
                else:
                    set_level(target, reason="manual via menu")
                    text = f"🔁 <b>{old}</b> → <b>{target}</b>"
                await cb.edit_message_text(text, reply_markup=back_kb())
                return
            if data == "cmd:portfolio":
                text = self._build_portfolio()
            elif data == "cmd:status":
                text = self._build_status()
            elif data == "cmd:positions":
                text = self._build_positions()
            elif data == "cmd:history":
                text = self._build_history()
            elif data == "cmd:stats":
                text = self._build_stats()
            elif data == "cmd:today":
                text = self._build_today()
            elif data == "cmd:log":
                text = self._build_log()
            elif data == "cmd:lessons":
                text = self._build_lessons()
            elif data == "cmd:heatmap":
                text = self._build_heatmap()
            elif data == "cmd:calendar":
                import asyncio
                import io as _io
                from core.calendar import build_daily_data, render_calendar
                from core.timez import LOCAL_TZ, now_local
                import calendar as cal_mod
                now = now_local()
                y, m = now.year, now.month
                m_start = datetime(y, m, 1, tzinfo=LOCAL_TZ)
                m_end = datetime(y, m, cal_mod.monthrange(y, m)[1], 23, 59, 59, tzinfo=LOCAL_TZ)
                closed = await asyncio.to_thread(
                    self._exchange.fetch_closed_pnl_range,
                    int(m_start.timestamp() * 1000),
                    int(m_end.timestamp() * 1000),
                )
                daily = build_daily_data(closed, y, m, start_ts_ms=get_stats_start_ts_ms())
                png = render_calendar(y, m, daily)
                await cb.message.reply_photo(photo=_io.BytesIO(png))
                text = None  # already sent as photo
            elif data == "cmd:pause_toggle":
                text = self._toggle_pause()
            elif data == "cmd:signal":
                if self.scheduler:
                    job = self.scheduler.get_job("signal_agent")
                    if job:
                        job.modify(next_run_time=datetime.now(timezone.utc))
                        text = "⏱ <b>Scan triggered</b>\n<i>results in a moment…</i>"
                    else:
                        text = "⚠️ scheduler missing job"
                else:
                    text = "⚠️ scheduler not ready"
            else:
                text = f"⚠️ unknown action: <code>{data}</code>"
        except Exception as e:
            log.exception("callback failed")
            text = f"⚠️ {type(e).__name__}: {e}"

        if text is not None:
            await cb.edit_message_text(text, reply_markup=kb)

    async def _cmd_status(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        try:
            await update.message.reply_text(self._build_status())
        except Exception as e:
            log.exception("status failed")
            await update.message.reply_text(f"⚠️ status error: {e}")

    async def _cmd_portfolio(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        try:
            await update.message.reply_text(self._build_portfolio())
        except Exception as e:
            log.exception("portfolio failed")
            await update.message.reply_text(f"⚠️ portfolio error: {e}")

    async def _cmd_signal(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        if not self.scheduler:
            await update.message.reply_text("⚠️ Scheduler not ready")
            return
        job = self.scheduler.get_job("signal_agent")
        if job:
            job.modify(next_run_time=datetime.now(timezone.utc))
            await update.message.reply_text(
                "⏱ <b>Scan triggered</b>\n<i>results in a moment…</i>"
            )

    async def _cmd_positions(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        try:
            positions = self._exchange.fetch_positions()
            await update.message.reply_text(positions_msg(positions))
        except Exception as e:
            await update.message.reply_text(f"⚠️ positions error: {e}")

    def _build_preview_close(self) -> tuple[str, InlineKeyboardMarkup | None]:
        """Show full position context before /close — helps avoid panic-close decisions."""
        import time
        positions = self._exchange.fetch_positions()
        if not positions:
            return "🔍 <b>Preview close</b>\n   <i>no open positions to close</i>", None

        sl_pct = self._s.stop_loss_pct      # negative (e.g. -3)
        tp_pct = self._s.take_profit_pct    # positive
        trail_act = self._s.trailing_activate_pct
        trail_dist = self._s.trailing_distance_pct
        now_ms = time.time() * 1000

        lines = [
            f"🔍 <b>Preview close</b>  ·  <i>{len(positions)} open</i>",
            f"   <i>SL {sl_pct}% · TP {tp_pct}% · trailing {trail_act}/{trail_dist}</i>",
            "",
        ]
        total_unr = 0.0
        for p in positions:
            sym = p.get("symbol", "?")
            base = sym.split("/")[0]
            side = p.get("side", "?")
            qty = float(p.get("contracts") or 0)
            entry = float(p.get("entryPrice") or 0)
            mark = float(p.get("markPrice") or 0)
            pnl = float(p.get("unrealizedPnl") or 0)
            total_unr += pnl
            if entry <= 0 or mark <= 0:
                lines.append(f"⚠ {base}  {side}  no price data")
                continue

            pnl_pct = (mark - entry) / entry * 100
            if side == "short":
                pnl_pct = -pnl_pct
                sl_price = entry * (1 - sl_pct / 100)
                tp_price = entry * (1 - tp_pct / 100)
                # short: adverse = price goes UP, favorable = price goes DOWN
                to_sl_pct = (sl_price - mark) / mark * 100  # positive (mark below sl, price needs to rise)
                to_tp_pct = (mark - tp_price) / mark * 100  # positive (mark above tp, price needs to fall)
            else:
                sl_price = entry * (1 + sl_pct / 100)
                tp_price = entry * (1 + tp_pct / 100)
                to_sl_pct = (mark - sl_price) / mark * 100  # positive (price needs to drop)
                to_tp_pct = (tp_price - mark) / mark * 100  # positive (price needs to rise)

            to_sl_usd = abs(to_sl_pct / 100 * qty * mark)
            to_tp_usd = abs(to_tp_pct / 100 * qty * mark)

            # Use local tracker for true age
            try:
                from memory.positions import get_open_time
                local_ts = get_open_time(sym)
            except Exception:
                local_ts = None
            open_ms = local_ts or int(p.get("timestamp") or 0)
            age_min = (now_ms - open_ms) / 60000 if open_ms else 0
            age = f"{int(age_min/60)}h{int(age_min%60)}m" if age_min >= 60 else f"{int(age_min)}m"

            # Trailing status
            if pnl_pct >= trail_act:
                trail_state = f"<b>ACTIVE</b> (lock ≥+{pnl_pct - trail_dist:.2f}%)"
            else:
                gap = trail_act - pnl_pct
                trail_state = f"not active <i>(+{gap:.2f}% to activate)</i>"

            icon = "🟢" if side == "long" else "🔴"
            pnl_clr = "✅" if pnl > 0 else "❌" if pnl < 0 else "⚪"
            lines.append(
                f"{icon} <b>{base}</b> {side}  ·  {pnl_clr} <b>${pnl:+.2f}</b> ({pnl_pct:+.2f}%)"
            )
            tp_label = "⏸ TP territory (trailing)" if to_tp_pct <= 0 else f"+{to_tp_pct:.2f}% (${to_tp_usd:+.2f})"
            sl_label = f"-{to_sl_pct:.2f}% (-${to_sl_usd:.2f})" if to_sl_pct > 0 else "AT SL"
            lines.append(f"   ↓ SL  {sl_label}   ·   ↑ TP  {tp_label}")
            lines.append(f"   age {age}  ·  trailing: {trail_state}")
            lines.append("")

        lines.append(f"<b>Net unrealized: ${total_unr:+.2f}</b>")
        lines.append("<i>Tap to close all anyway, or do nothing — bot will manage via SL/TP/trailing.</i>")

        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ Close all anyway", callback_data="preview:close_all")],
            [InlineKeyboardButton("◀ Cancel", callback_data="menu:main")],
        ])
        return "\n".join(lines), kb

    async def _cmd_preview_close(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        text, kb = self._build_preview_close()
        await update.message.reply_text(text, reply_markup=kb)

    async def _cmd_close(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        try:
            positions = self._exchange.fetch_positions()
            if not positions:
                await update.message.reply_text("📊 <b>Nothing to close</b>\n   <i>no open positions</i>")
                return

            # Optional symbol filter — /close BTC closes only BTC positions
            target = None
            if ctx.args:
                target = ctx.args[0].upper().strip()
                positions = [
                    p for p in positions
                    if (p.get("symbol") or "").split("/")[0].upper().startswith(target)
                ]
                if not positions:
                    await update.message.reply_text(
                        f"📊 <b>No match</b>\n   <i>no open position for '{target}'</i>"
                    )
                    return
            else:
                # No symbol filter = mass close. Show preview first.
                text, kb = self._build_preview_close()
                await update.message.reply_text(text, reply_markup=kb)
                return

            head = f"🤚 <b>Manual close</b> <i>({target})</i>" if target else "🤚 <b>Manual close all</b>"
            lines = [head, ""]
            ok = 0
            total_pnl = 0
            for p in positions:
                base = (p.get("symbol") or "").split("/")[0]
                side = p.get("side", "?")
                side_emoji = "🟢" if side == "long" else "🔴" if side == "short" else "⚪"
                pnl = float(p.get("unrealizedPnl") or 0)  # capture before close
                entry = float(p.get("entryPrice") or 0)
                mark = float(p.get("markPrice") or 0)
                pct = (mark / entry - 1) * 100 if entry else 0
                if side == "short":
                    pct = -pct
                pnl_emoji = "📈" if pnl >= 0 else "📉"
                try:
                    r = self._exchange.close_position(p)
                    if r.get("skipped"):
                        lines.append(f"   {side_emoji} <b>{base}</b>  ⚠️ {r['skipped']}")
                    else:
                        ok += 1
                        total_pnl += pnl
                        # Mark as manually closed — order_agent reconcile will skip notif
                        try:
                            from memory.positions import mark_manual_close
                            mark_manual_close(p.get("symbol", ""))
                        except Exception:
                            pass
                        lines.append(
                            f"   {side_emoji} <b>{base}</b> {side}  {pnl_emoji} <b>${pnl:+.2f}</b>  <i>({pct:+.2f}%)</i>"
                        )
                except Exception as e:
                    lines.append(f"   {side_emoji} <b>{base}</b>  ⚠️ {type(e).__name__}")
            lines.append("")
            total_emoji = "✅" if total_pnl > 0 else "❌" if total_pnl < 0 else "⚪"
            lines.append(f"<b>{ok}/{len(positions)} closed</b>  ·  {total_emoji} net <b>${total_pnl:+.2f}</b>")
            await update.message.reply_text("\n".join(lines))
        except Exception as e:
            await update.message.reply_text(f"⚠️ close error: {e}")

    PERF_PAGE_SIZE = 10

    def _build_perf(self, page: int = 0) -> tuple[str, InlineKeyboardMarkup | None]:
        """Render one page of per-symbol perf with pagination keyboard."""
        from collections import defaultdict
        from core.runtime import get_stats_start_ts_ms
        from core.timez import from_ms

        try:
            rows = self._exchange.fetch_closed_pnl(limit=200)
        except Exception as e:
            return f"⚠️ perf fetch failed: {e}", None

        start_ts = get_stats_start_ts_ms()
        if start_ts:
            rows = [r for r in rows if r.get("ts_ms", 0) >= start_ts]
        if not rows:
            return "📊 <b>Per-symbol perf</b>\n   <i>no closed trades since checkpoint</i>", None

        by_sym: dict[str, dict] = defaultdict(lambda: {"pnl": 0.0, "wins": 0, "losses": 0, "trades": 0})
        for r in rows:
            sym = (r.get("symbol") or "?").replace("USDT", "")
            pnl = r.get("pnl", 0)
            d = by_sym[sym]
            d["pnl"] += pnl
            d["trades"] += 1
            if pnl > 0:
                d["wins"] += 1
            elif pnl < 0:
                d["losses"] += 1

        items = sorted(by_sym.items(), key=lambda kv: -kv[1]["pnl"])
        total = sum(d["pnl"] for _, d in items)
        n_winners = sum(1 for _, d in items if d["pnl"] > 0)
        n_losers = sum(1 for _, d in items if d["pnl"] < 0)

        n_total = len(items)
        n_pages = max(1, (n_total + self.PERF_PAGE_SIZE - 1) // self.PERF_PAGE_SIZE)
        page = max(0, min(page, n_pages - 1))
        chunk = items[page * self.PERF_PAGE_SIZE: (page + 1) * self.PERF_PAGE_SIZE]

        anchor = from_ms(start_ts).strftime("%b %d · %H:%M") if start_ts else "all time"

        # Header (regular HTML)
        lines = [
            f"📊 <b>Per-symbol perf</b>  <i>since {anchor}</i>",
            f"   <b>{_money_str(total)}</b>  ·  {n_winners}↑ / {n_losers}↓ / {n_total} symbols  ·  <i>page {page+1}/{n_pages}</i>",
            "",
        ]
        # Body — each row wrapped in <code> for monospace alignment without
        # the <pre> "copy code" block treatment. Each line is its own inline
        # code span, so columns line up but it doesn't look like pasted code.
        for sym, d in chunk:
            icon = "✅" if d["pnl"] > 0 else "❌" if d["pnl"] < 0 else "⚪"
            wr = (d["wins"] / d["trades"] * 100) if d["trades"] else 0
            wl = f"{d['wins']}W/{d['losses']}L"
            pnl_str = _money_str(d["pnl"])
            row = f"{sym:<11}{pnl_str:>10}   {wl:<7} {wr:>3.0f}%"
            lines.append(f"{icon} <code>{row}</code>")
        text = "\n".join(lines)

        # Pagination keyboard
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(InlineKeyboardButton("← prev", callback_data=f"perf:{page-1}"))
        nav.append(InlineKeyboardButton(f"{page+1}/{n_pages}", callback_data="perf:noop"))
        if page < n_pages - 1:
            nav.append(InlineKeyboardButton("next →", callback_data=f"perf:{page+1}"))

        rows_kb: list[list[InlineKeyboardButton]] = []
        if n_pages > 1:
            rows_kb.append(nav)
        rows_kb.append([InlineKeyboardButton("◀ Back", callback_data="menu:main")])
        return text, InlineKeyboardMarkup(rows_kb)

    async def _cmd_perf(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        text, kb = self._build_perf(page=0)
        await update.message.reply_text(text, reply_markup=kb)

    async def _cmd_equity(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        """Cumulative realized PnL curve since checkpoint, rendered as PNG."""
        if not self._auth(update):
            return
        from core.runtime import get_stats_start_ts_ms
        from core.equity_chart import render_equity_chart

        try:
            rows = self._exchange.fetch_closed_pnl(limit=200)
        except Exception as e:
            await update.message.reply_text(f"⚠️ equity fetch failed: {e}")
            return

        start_ts = get_stats_start_ts_ms()
        if start_ts:
            rows = [r for r in rows if r.get("ts_ms", 0) >= start_ts]
        if not rows:
            await update.message.reply_text(
                "📈 <b>Equity curve</b>\n   <i>no closed trades since checkpoint</i>"
            )
            return

        png = render_equity_chart(rows, start_ts)
        import io as _io
        await update.message.reply_photo(photo=_io.BytesIO(png))

    async def _cmd_quiet(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        from core.runtime import set_quiet
        set_quiet(True)
        await update.message.reply_text(
            "🔕 <b>Quiet mode ON</b>\n"
            "   <i>scans run silently · entries/closes still notify · /loud to re-enable</i>"
        )

    async def _cmd_loud(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        from core.runtime import set_quiet
        set_quiet(False)
        await update.message.reply_text("🔔 <b>Loud mode</b>  <i>· all notifications back on</i>")

    async def _cmd_lessons(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        await update.message.reply_text(lessons_msg(load_lessons(limit=10)))

    async def _cmd_log(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        await update.message.reply_text(log_msg(recent_decisions(5)))

    async def _cmd_tiers(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        # Aggregate tier breakdown from decision log
        from memory.decision_log import LOG_FILE
        import json as _json
        try:
            data = _json.loads(LOG_FILE.read_text())
        except Exception:
            data = []
        # Filter signal_agent BUY/SELL with tier field
        actions = [d for d in data
                   if d.get("actor") == "signal_agent"
                   and d.get("action") in ("BUY", "SELL")
                   and d.get("tier") is not None]
        if not actions:
            await update.message.reply_text(
                "📊 <b>Tier breakdown</b>\n   <i>no tagged decisions yet</i>"
            )
            return
        # Last 7 days
        from datetime import datetime as _dt, timedelta as _td, timezone as _tz
        cutoff = _dt.now(_tz.utc) - _td(days=7)
        recent = []
        for d in actions:
            try:
                ts = _dt.fromisoformat(d["timestamp"])
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=_tz.utc)
                if ts >= cutoff:
                    recent.append(d)
            except Exception:
                pass
        # Counts per tier
        tier_counts: dict[int, dict[str, int]] = {1: {"BUY": 0, "SELL": 0},
                                                  2: {"BUY": 0, "SELL": 0},
                                                  3: {"BUY": 0, "SELL": 0}}
        for d in recent:
            t = d.get("tier")
            a = d.get("action")
            if t in tier_counts and a in ("BUY", "SELL"):
                tier_counts[t][a] += 1
        lines = ["📊 <b>Tier breakdown · last 7d</b>", ""]
        labels = {
            1: "Tier 1 — RSI extreme + MACD aligned (high conviction)",
            2: "Tier 2 — RSI + StochRSI cross (medium)",
            3: "Tier 3 — BB-band reversion (trend-gated)",
        }
        total = sum(c["BUY"] + c["SELL"] for c in tier_counts.values())
        for t in (1, 2, 3):
            c = tier_counts[t]
            tot_t = c["BUY"] + c["SELL"]
            pct = (tot_t / total * 100) if total else 0
            lines.append(
                f"<b>T{t}</b>: {tot_t} ({pct:.0f}%)  ·  "
                f"🟢 {c['BUY']} BUY  ·  🔴 {c['SELL']} SELL"
            )
            lines.append(f"   <i>{labels[t]}</i>")
        lines.append("")
        lines.append(f"Total: <b>{total}</b> tagged signals  ·  rule-based only")
        await update.message.reply_text("\n".join(lines))

    async def _cmd_explain(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        """Plain-language narrative of bot's current state. Designed for non-traders."""
        if not self._auth(update):
            return
        await update.message.reply_text(self._build_explain())

    def _build_explain(self) -> str:
        """Compose a plain-English status narrative."""
        from datetime import datetime as _dt, timezone as _tz, timedelta as _td
        from core.strategy import compute_indicators
        from core.format import progress_bar
        from memory.stats import current_streak

        wib = _tz(_td(hours=7))
        now_wib = _dt.now(wib)

        lines = ["📖 <b>Bot status — plain English</b>", ""]

        # Bot config
        lines.append("<b>Setup:</b>")
        lines.append(f"  • Watching <b>{len(self._s.symbols)}</b> alts at <b>{self._s.timeframe}</b> timeframe")
        lines.append(f"  • Strategy: <b>{get_level()}</b> (mean-reversion fade extremes)")

        # BTC regime
        try:
            btc_ohlcv = self._exchange.fetch_ohlcv("BTC/USDT:USDT", limit=50, timeframe="1h")
            btc_m = compute_indicators(btc_ohlcv)
            btc_trend = btc_m.get("trend", "flat")
            btc_adx = btc_m.get("adx", 0)
            btc_15m = self._exchange.fetch_ohlcv("BTC/USDT:USDT", limit=5, timeframe="15m")
            btc_price = float(btc_15m[-1][4]) if btc_15m else 0
            if btc_adx >= 30:
                regime = f"strong <b>{btc_trend}</b> trend (ADX {btc_adx:.0f})"
            elif btc_adx >= 20:
                regime = f"mid-strength <b>{btc_trend}</b> (ADX {btc_adx:.0f})"
            else:
                regime = f"chop / weak trend (ADX {btc_adx:.0f})"
            lines.append(f"  • BTC regime: ${btc_price/1000:.1f}K · {regime}")
        except Exception:
            pass

        # Bias
        bias = get_effective_bias()
        if bias == "long":
            bias_desc = "🟢 long-only (BTC trending up — only BUY signals fire)"
        elif bias == "short":
            bias_desc = "🔴 short-only (BTC trending down — only SELL fire)"
        else:
            bias_desc = "↔️ both directions (mean-rev free in chop)"
        lines.append(f"  • Bias: {bias_desc}")

        if is_paused():
            lines.append(f"  • Status: ⏸ <b>PAUSED</b> (no new entries, existing managed)")

        lines.append("")

        # Open positions
        try:
            positions = self._exchange.fetch_positions()
        except Exception:
            positions = []
        if positions:
            total_unr = sum(float(p.get("unrealizedPnl") or 0) for p in positions)
            unr_emoji = "📈" if total_unr >= 0 else "📉"
            lines.append(f"<b>Active:</b> {len(positions)} of {self._s.max_positions} slots used")
            for p in positions:
                base = (p.get("symbol") or "").split("/")[0]
                side = p.get("side", "?")
                pnl = float(p.get("unrealizedPnl") or 0)
                entry = float(p.get("entryPrice") or 0)
                mark = float(p.get("markPrice") or 0)
                pct = (mark / entry - 1) * 100 if entry else 0
                if side == "short":
                    pct = -pct
                # Status verbal
                if pct >= 1.5:
                    state = "trailing active 🚀"
                elif pct >= 0.75:
                    state = "BE-locked 🔒 (loss-proofed)"
                elif pct >= 0:
                    state = "small profit"
                elif pct >= -1.5:
                    state = "minor drawdown"
                else:
                    state = "near SL ⚠️"
                lines.append(f"  • {base} {side}: <b>${pnl:+.2f}</b> ({pct:+.2f}%) — {state}")
            lines.append(f"  Total unrealized: {unr_emoji} <b>${total_unr:+.2f}</b>")
        else:
            lines.append(f"<b>Active:</b> 0 of {self._s.max_positions} slots used")

        lines.append("")

        # Today PnL
        try:
            t_start = int(now_wib.replace(hour=0, minute=0, second=0).timestamp() * 1000)
            trades = self._exchange.fetch_closed_pnl(limit=50)
            today = [r for r in trades if r.get("ts_ms", 0) >= t_start]
            realized = sum(r["pnl"] for r in today)
            wins = sum(1 for r in today if r["pnl"] > 0)
            losses = sum(1 for r in today if r["pnl"] < 0)
            wr = (wins / (wins+losses) * 100) if (wins+losses) else 0
            unr = sum(float(p.get("unrealizedPnl") or 0) for p in positions)
            combined = realized + unr
            mood = "🟢" if combined > 5 else "🔴" if combined < -5 else "🟡"
            lines.append(f"<b>Today:</b>")
            lines.append(f"  • {len(today)} closed · {wins}W/{losses}L · WR {wr:.0f}%")
            lines.append(f"  • Realized: <b>${realized:+.2f}</b>")
            if unr != 0:
                lines.append(f"  • Combined (real+unr): {mood} <b>${combined:+.2f}</b>")
            # Daily cap
            cap_pct = float(self._s.daily_max_loss_pct or -10)
            try:
                bal = self._exchange.fetch_balance()
                equity = float(bal.get("total", {}).get("USDT", 1000) or 1000)
            except Exception:
                equity = 1000.0
            cap_usd = abs(cap_pct) * equity / 100
            loss = -combined if combined < 0 else 0
            cap_use_pct = (loss / cap_usd * 100) if cap_usd > 0 else 0
            if loss > 0:
                bar = progress_bar(loss, cap_usd, width=20)
                lines.append(f"  • Daily cap: ${loss:.0f} / ${cap_usd:.0f} ({cap_use_pct:.0f}% used)")
                lines.append(f"    <code>{bar}</code>")
            # Streak
            cnt, st = current_streak([{"pnl": r.get("pnl", 0), "ts_ms": r.get("ts_ms", 0)} for r in trades])
            if cnt >= 2:
                emoji = "🔥" if st == "W" else "❄️"
                lines.append(f"  • Streak: {emoji} <b>{cnt}{st}</b>")
        except Exception as e:
            log.warning("explain build today section failed: %s", e)

        lines.append("")
        lines.append("<b>Next scan:</b>")
        # Time to next scan
        m = now_wib.minute
        next_scan_min = ((m // 15) + 1) * 15
        if next_scan_min >= 60:
            next_scan_min = 0
            next_hr = (now_wib.hour + 1) % 24
        else:
            next_hr = now_wib.hour
        mins_to_next = ((next_hr * 60 + next_scan_min) - (now_wib.hour * 60 + now_wib.minute)) % 60
        if mins_to_next == 0:
            mins_to_next = 15
        lines.append(f"  • {next_hr:02d}:{next_scan_min:02d}:45 WIB ({mins_to_next}m away)")
        lines.append(f"  • Bot will scan {len(self._s.symbols)} symbols, fire on RSI extremes")

        lines.append("")
        lines.append("<i>Use /portfolio for numbers, /positions for details, /tiers for entry pattern stats.</i>")

        return "\n".join(lines)

    async def _cmd_monitor(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        stats = trade_stats(window=50)
        await update.message.reply_text(monitor_msg(stats, get_level()))

    def _resolve_symbol(self, raw: str) -> str | None:
        """Accept 'BTC', 'btc', 'BTC/USDT:USDT' — return the configured symbol or None."""
        q = raw.strip().upper()
        for s in self._s.symbols:
            if s.upper() == q or s.split("/")[0].upper() == q:
                return s
        return None

    async def _cmd_strategy(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        if not ctx.args:
            await update.message.reply_text(
                f"Current: <b>{get_level()}</b>\nUsage: /strategy &lt;{' | '.join(LEVELS)}&gt;"
            )
            return
        target = ctx.args[0].strip().lower()
        if target not in LEVELS:
            await update.message.reply_text(
                f"⚠️ unknown level <b>{target}</b>\nValid: {', '.join(LEVELS)}"
            )
            return
        if target == get_level():
            await update.message.reply_text(f"already on <b>{target}</b>")
            return
        old = get_level()
        set_level(target, reason=f"manual via Telegram")
        await update.message.reply_text(f"🔁 <b>{old}</b> → <b>{target}</b>")

    async def _cmd_bias(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        cur = get_direction_bias()
        emoji = {"long": "🟢", "short": "🔴", "both": "↔️"}.get(cur, "↔️")
        if not ctx.args:
            await update.message.reply_text(
                f"Direction bias: {emoji} <b>{cur}</b>\n"
                f"Usage: /bias &lt;{'|'.join(DIRECTION_BIAS)}&gt;"
            )
            return
        target = ctx.args[0].strip().lower()
        if target not in DIRECTION_BIAS:
            await update.message.reply_text(
                f"⚠️ unknown bias <b>{target}</b>. Valid: {', '.join(DIRECTION_BIAS)}"
            )
            return
        if target == cur:
            await update.message.reply_text(f"already on <b>{target}</b>")
            return
        set_direction_bias(target, reason="manual via Telegram")
        new_emoji = {"long": "🟢", "short": "🔴", "both": "↔️"}.get(target, "↔️")
        await update.message.reply_text(
            f"🔁 bias  {emoji} {cur} → {new_emoji} <b>{target}</b>"
        )

    async def _cmd_pause(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        if is_paused():
            await update.message.reply_text("⏸ already paused")
            return
        pause("manual")
        await update.message.reply_text(
            "⏸ <b>Paused</b>\n   <i>scans continue, but no new orders will fire</i>"
        )

    async def _cmd_resume(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        if not is_paused():
            await update.message.reply_text("▶️ not paused")
            return
        resume()
        await update.message.reply_text("▶️ <b>Resumed</b>\n   <i>orders will fire on next scan</i>")

    async def _cmd_halt(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        try:
            positions = self._exchange.fetch_positions()
        except Exception as e:
            await update.message.reply_text(f"⚠️ halt: failed to fetch positions: {e}")
            return
        closed = 0
        for p in positions:
            try:
                r = self._exchange.close_position(p)
                if not r.get("skipped"):
                    closed += 1
            except Exception:
                pass
        pause("halt")
        await update.message.reply_text(halt_msg(closed, len(positions)))

    async def _cmd_today(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        await update.message.reply_text(self._build_today())

    async def _cmd_heatmap(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        rows = []
        for sym in self._s.symbols:
            base = sym.split("/")[0]
            try:
                ohlcv = self._exchange.fetch_ohlcv(sym, limit=200)
                metrics = compute_indicators(ohlcv)
                decision = rule_signal(metrics)
                rows.append({"base": base, "metrics": metrics, "action": decision["action"]})
            except Exception as e:
                rows.append({"base": base, "error": type(e).__name__})
        await update.message.reply_text(heatmap_msg(rows))

    async def _cmd_scan(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        if not ctx.args:
            await update.message.reply_text("Usage: /scan &lt;symbol&gt;  e.g. /scan BTC")
            return
        sym = self._resolve_symbol(ctx.args[0])
        if not sym:
            await update.message.reply_text(f"⚠️ <b>{ctx.args[0]}</b> not in configured symbols")
            return
        try:
            ohlcv = self._exchange.fetch_ohlcv(sym, limit=200)
            metrics = compute_indicators(ohlcv)
            decision = rule_signal(metrics)
            await update.message.reply_text(scan_msg(sym, metrics, decision, get_level()))
        except Exception as e:
            await update.message.reply_text(f"⚠️ scan error: {e}")

    async def _cmd_why(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        if not ctx.args:
            await update.message.reply_text("Usage: /why &lt;symbol&gt;  e.g. /why BTC")
            return
        sym = self._resolve_symbol(ctx.args[0])
        if not sym:
            await update.message.reply_text(f"⚠️ <b>{ctx.args[0]}</b> not in configured symbols")
            return
        decisions = recent_decisions(200)
        match = next((d for d in reversed(decisions) if d.get("symbol") == sym), None)
        await update.message.reply_text(why_msg(sym, match))

    async def _cmd_reset_stats(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        ts = reset_stats()
        from datetime import datetime
        when = datetime.fromtimestamp(ts / 1000).astimezone().strftime("%Y-%m-%d %H:%M %Z")
        await update.message.reply_text(
            f"♻️ <b>Stats reset</b>\n"
            f"   <i>fresh checkpoint at {when}</i>\n"
            f"   /monitor /stats /today now count from this point.\n"
            f"   /history (Bybit) is unaffected."
        )

    async def _cmd_backtest(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        import asyncio
        from core.rules import LEVELS as _LEVELS

        sym: str | None = None
        level: str = get_level()
        candles: int | None = None
        for a in (ctx.args or []):
            t = a.strip().lower()
            if t in _LEVELS:
                level = t
            elif t.isdigit():
                # Cap at 17280 = 6 months on 15m, 30 days on 1m, ~12 weeks on 5m.
                # Walk-forward depth ceiling; further history bloats Telegram timeout risk.
                candles = max(50, min(17280, int(t)))
            else:
                resolved = self._resolve_symbol(a)
                if resolved:
                    sym = resolved
                else:
                    await update.message.reply_text(
                        f"⚠️ unrecognized arg <b>{a}</b>. Usage: /backtest [symbol] [level] [candles]"
                    )
                    return

        symbols = [sym] if sym else self._s.symbols
        if candles is None:
            candles = 1000 if sym else 500

        tf_min = {"1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30, "1h": 60}.get(self._s.timeframe, 5)
        span_min = candles * tf_min
        span = f"~{span_min/1440:.1f}d" if span_min >= 1440 else f"~{span_min/60:.1f}h"
        await update.message.reply_text(
            f"🔬 <b>Backtesting</b>  ·  <i>{level} · {len(symbols)} sym · {candles} candles ({span})</i>"
        )

        # Concurrent OHLCV fetches via thread pool (bounded to keep event loop responsive
        # and avoid hammering Bybit). Simulator is pure-pandas; runs after fetches return.
        sem = asyncio.Semaphore(8)
        fetcher = (
            self._exchange.fetch_ohlcv_paginated
            if candles > 1000
            else self._exchange.fetch_ohlcv
        )
        kw = {"target": candles} if candles > 1000 else {"limit": candles}

        async def _fetch_one(s: str):
            async with sem:
                try:
                    ohlcv = await asyncio.to_thread(fetcher, s, **kw)
                    return s, ohlcv
                except Exception as e:
                    log.warning("backtest fetch %s: %s", s, e)
                    return s, None

        fetched = await asyncio.gather(*[_fetch_one(s) for s in symbols])

        rows = []
        for s, ohlcv in fetched:
            if not ohlcv:
                continue
            try:
                rows.append(simulate(s, ohlcv, level=level, settings=self._s))
            except Exception as e:
                log.warning("backtest sim %s: %s", s, e)
        await update.message.reply_text(
            backtest_msg(level, candles, rows, single_symbol=(len(symbols) == 1))
        )

    async def _cmd_calendar(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        import asyncio
        from core.calendar import build_daily_data, render_calendar
        from core.timez import LOCAL_TZ, now_local

        now = now_local()
        year, month = now.year, now.month

        # Optional arg: month number (1-12) or "prev"/"last"
        if ctx.args:
            a = ctx.args[0].strip().lower()
            if a in ("prev", "last"):
                if month == 1:
                    year, month = year - 1, 12
                else:
                    month -= 1
            elif a.isdigit() and 1 <= int(a) <= 12:
                month = int(a)

        import calendar as cal_mod
        month_start = datetime(year, month, 1, tzinfo=LOCAL_TZ)
        last_day = cal_mod.monthrange(year, month)[1]
        month_end = datetime(year, month, last_day, 23, 59, 59, tzinfo=LOCAL_TZ)
        start_ms = int(month_start.timestamp() * 1000)
        end_ms = int(month_end.timestamp() * 1000)

        await update.message.reply_text(
            f"📅 Rendering <b>{cal_mod.month_name[month]} {year}</b> calendar..."
        )

        closed = await asyncio.to_thread(self._exchange.fetch_closed_pnl_range, start_ms, end_ms)
        daily = build_daily_data(closed, year, month, start_ts_ms=get_stats_start_ts_ms())
        png = render_calendar(year, month, daily)

        import io as _io
        await update.message.reply_photo(photo=_io.BytesIO(png))

    async def _cmd_stats(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        await update.message.reply_text(self._build_stats())

    async def _cmd_history(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        n = 10
        if ctx.args:
            try:
                n = max(1, min(50, int(ctx.args[0])))
            except ValueError:
                pass
        rows = self._exchange.fetch_closed_pnl(limit=max(n, 50))
        await update.message.reply_text(history_msg(rows, n=n))

    async def _cmd_stop(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        await update.message.reply_text("👋 <b>Shutting down…</b>")
        import os
        import signal as sig
        os.kill(os.getpid(), sig.SIGTERM)

    async def _on_reply_button(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        """Route persistent reply-keyboard button taps to the matching command handler."""
        if not self._auth(update):
            return
        text = (update.message.text or "").strip()
        cmd_name = REPLY_KB_MAP.get(text)
        if not cmd_name:
            return
        handler = getattr(self, f"_cmd_{cmd_name}", None)
        if handler:
            await handler(update, ctx)

    async def _free_chat(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        if not self._auth(update):
            return
        text = update.message.text or ""
        try:
            reply = await self._llm_chat(text)
        except Exception as e:
            reply = f"⚠️ LLM error: {e}"
        await update.message.reply_text(reply, parse_mode=None)

    async def _cmd_ai(self, update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
        """Explicit AI chat command: /ai <prompt> or /ask <prompt>."""
        if not self._auth(update):
            return
        prompt = " ".join(ctx.args).strip() if ctx.args else ""
        if not prompt:
            await update.message.reply_text(
                "💬 Usage: /ai <question>\n   e.g., /ai what's mean reversion?"
            )
            return
        try:
            reply = await self._llm_chat(prompt)
        except Exception as e:
            reply = f"⚠️ LLM error: {e}"
        await update.message.reply_text(reply, parse_mode=None)

    async def _llm_chat(self, prompt: str) -> str:
        """Route to Ollama (local) if OLLAMA_URL set, else OpenRouter (cloud)."""
        import os
        ollama_url = os.getenv("OLLAMA_URL", "").strip()
        if ollama_url:
            try:
                return await self._llm_chat_ollama(prompt, ollama_url)
            except Exception as e:
                log.warning("Ollama failed, falling back to OpenRouter: %s", e)
        if not self._s.openrouter_api_key:
            return "(LLM not configured — set OLLAMA_URL for local or OPENROUTER_API_KEY for cloud)"
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(
                f"{self._s.openrouter_base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self._s.openrouter_api_key}"},
                json={
                    "model": self._s.general_model,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"].strip()

    async def _llm_chat_ollama(self, prompt: str, base_url: str) -> str:
        """Call local Ollama instance. Tested on Qwen 2.5 3B."""
        import os
        model = os.getenv("OLLAMA_MODEL", "qwen2.5:3b")
        system_prompt = (
            "You are ONX, a crypto trading bot assistant. The user is running "
            "you on Bybit perpetuals with a mean-reversion strategy at 15m timeframe. "
            "Reply briefly (max 3 sentences) in mixed English/Indonesian as the "
            "user prefers. Don't make trading decisions or recommendations — just "
            "chat helpfully and explain things plainly. If asked about trading "
            "specifics, defer to the bot's /explain or /portfolio commands."
        )
        # 3B on CPU can take 30-90s for short replies. Bump timeout.
        async with httpx.AsyncClient(timeout=300) as c:
            r = await c.post(
                f"{base_url.rstrip('/')}/api/chat",
                json={
                    "model": model,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": prompt},
                    ],
                    "stream": False,
                },
            )
            r.raise_for_status()
            data = r.json()
            return (data.get("message", {}).get("content", "") or "(empty)").strip()
