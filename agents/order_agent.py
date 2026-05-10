"""Order management agent — every manageIntervalMin minutes.

Mechanical SL/TP first, then LLM judgment on the rest. Closes get a
post-mortem lesson saved for future prompts.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

import httpx

from core.format import close_msg, strategy_switch_msg
from core.rules import get_level, rule_close, set_level
from core.runtime import (
    get_direction_bias,
    get_effective_bias,
    get_stats_start_ts_ms,
    is_paused,
    pause,
    set_auto_bias_effective,
)
from core.strategy import compute_indicators
from memory.decision_log import decisions_for_prompt, log_decision
from memory.lessons import lessons_for_prompt, load_lessons, save_lesson
from memory.stats import today_stats, trade_stats


WR_TO_SAFE = 50
WR_TO_SCOUT = 70
WR_BACK_TO_SMART_FROM_SAFE = 60
WR_BACK_TO_SMART_FROM_SCOUT = 60
MIN_TRADES_FOR_SWITCH = 20


def _reconcile_lessons(exchange: Any) -> list[dict[str, Any]]:
    """Backfill lessons.json from Bybit closed-pnl. Captures exchange-side closes
    (TP/SL/trailing) that the bot didn't initiate. Dedup by close_ts_ms.

    Returns the list of newly-reconciled rows so the caller can notify."""
    try:
        rows = exchange.fetch_closed_pnl(limit=50)
    except Exception as e:
        log.warning("reconcile: fetch_closed_pnl failed: %s", e)
        return []
    if not rows:
        return []
    start_ts = get_stats_start_ts_ms()
    existing = load_lessons(limit=500)
    seen = {l.get("context", {}).get("close_ts_ms") for l in existing}
    seen.discard(None)
    seen.discard(0)
    added: list[dict[str, Any]] = []
    for r in rows:
        if r["ts_ms"] in seen:
            continue
        if start_ts and r["ts_ms"] < start_ts:
            continue
        verdict = "win" if r["pnl"] > 0 else "loss"
        save_lesson(
            f"{verdict}: {r['symbol']} {r['side']} pnl=${r['pnl']:.2f}",
            {
                "position": {
                    "symbol": r["symbol"],
                    "side": r["side"],
                    "entryPrice": r["entry"],
                    "exitPrice": r["exit"],
                    "unrealizedPnl": r["pnl"],
                    "contracts": r["qty"],
                },
                "close_ts_ms": r["ts_ms"],
                "reason": "reconciled from Bybit closed-pnl",
            },
        )
        added.append(r)
        # Drop from local position tracker — Bybit-side close happened
        try:
            from memory.positions import record_close
            # CCXT symbol form (the tracker uses "BASE/USDT:USDT")
            base = r["symbol"].replace("USDT", "")
            record_close(f"{base}/USDT:USDT")
        except Exception:
            pass
    if added:
        log.info("reconcile: added %d new lesson(s) from Bybit closed-pnl", len(added))
    return added


async def _maybe_switch_strategy(notifier: Any, settings: Any) -> None:
    """Auto-switches scout/smart/safe based on rolling WR.

    Disabled by default — backtest showed `safe` fires 0 trades, so a bad
    streak could trap the bot in safe with no recovery path. Enable via
    `autoSwitchStrategy: true` only if you want this behavior."""
    if not getattr(settings, "auto_switch_strategy", False):
        return
    stats = trade_stats(window=MIN_TRADES_FOR_SWITCH)
    if stats["total"] < MIN_TRADES_FOR_SWITCH:
        return
    current = get_level()
    wr = stats["wr"]
    target: str | None = None
    if current == "smart" and wr < WR_TO_SAFE:
        target = "safe"
    elif current == "smart" and wr >= WR_TO_SCOUT:
        target = "scout"
    elif current == "safe" and wr >= WR_BACK_TO_SMART_FROM_SAFE:
        target = "smart"
    elif current == "scout" and wr < WR_BACK_TO_SMART_FROM_SCOUT:
        target = "smart"
    if target:
        set_level(target, reason=f"WR {wr:.1f}% over {stats['total']} trades")
        await notifier.send(strategy_switch_msg(current, target, wr, stats["total"]))


log = logging.getLogger(__name__)


SYSTEM_PROMPT = """You are ONX, a crypto position manager.
For each open position, decide HOLD or CLOSE.
Output ONLY a JSON array — one object per input position — each with:
  symbol: string
  decision: "HOLD" | "CLOSE"
  reason: short string

Bias toward HOLD unless:
- profit target is reached or stop-loss is breached
- momentum has clearly reversed
- a previous lesson warns about this exact pattern"""


def _build_user_prompt(positions: list[dict[str, Any]], settings: Any) -> str:
    lines = []
    for p in positions:
        entry = p.get("entryPrice")
        mark = p.get("markPrice")
        pnl_pct = None
        if entry and mark:
            pnl_pct = round((float(mark) - float(entry)) / float(entry) * 100, 2)
            if p.get("side") == "short":
                pnl_pct = -pnl_pct
        lines.append(
            f"- {p['symbol']} {p.get('side')} qty={p.get('contracts')} "
            f"entry={entry} mark={mark} pnl%={pnl_pct} pnl_usd={p.get('unrealizedPnl')}"
        )

    return f"""Open positions:
{chr(10).join(lines)}

Limits: stop_loss={settings.stop_loss_pct}% take_profit={settings.take_profit_pct}%

Past lessons:
{lessons_for_prompt()}

Recent decisions:
{decisions_for_prompt()}

Output JSON array only."""


def _parse(content: str) -> list[dict[str, str]]:
    m = re.search(r"\[[\s\S]*\]", content)
    if not m:
        return []
    try:
        arr = json.loads(m.group(0))
    except json.JSONDecodeError:
        return []
    out = []
    for item in arr:
        decision = str(item.get("decision", "HOLD")).upper()
        if decision not in ("HOLD", "CLOSE"):
            decision = "HOLD"
        out.append({
            "symbol": str(item.get("symbol", "")),
            "decision": decision,
            "reason": str(item.get("reason", ""))[:300],
        })
    return out


async def _call_llm(settings: Any, user_prompt: str) -> str:
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(
            f"{settings.openrouter_base_url}/chat/completions",
            headers={"Authorization": f"Bearer {settings.openrouter_api_key}"},
            json={
                "model": settings.management_model,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
            },
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]


def _hard_stop_check(p: dict[str, Any], settings: Any) -> str | None:
    entry = p.get("entryPrice")
    mark = p.get("markPrice")
    if not entry or not mark:
        return None
    pnl_pct = (float(mark) - float(entry)) / float(entry) * 100
    if p.get("side") == "short":
        pnl_pct = -pnl_pct
    if pnl_pct <= settings.stop_loss_pct:
        return f"hard_stop_loss pnl={pnl_pct:.2f}%"
    # Software TP check is a backstop — only fire when trailing is OFF.
    # When trailing is on, let Bybit's trailing stop own the winning exit
    # (otherwise we'd close at +3% even when trailing would have ratcheted up).
    if not settings.use_trailing_stop and pnl_pct >= settings.take_profit_pct:
        return f"hard_take_profit pnl={pnl_pct:.2f}%"
    return None


def _check_break_even(p: dict[str, Any], settings: Any, exchange: Any) -> bool:
    """Move SL to break-even when profit crosses threshold (one-shot per position).
    Returns True if SL was just moved this cycle (for notification)."""
    threshold = getattr(settings, "break_even_at", 0)
    if threshold <= 0:
        return False
    sym = p.get("symbol")
    if not sym:
        return False
    try:
        from memory.positions import is_be_locked, mark_be_locked
        if is_be_locked(sym):
            return False
    except Exception:
        return False

    entry = p.get("entryPrice")
    mark = p.get("markPrice")
    if not entry or not mark:
        return False
    pnl_pct = (float(mark) - float(entry)) / float(entry) * 100
    if p.get("side") == "short":
        pnl_pct = -pnl_pct
    if pnl_pct < threshold:
        return False

    if exchange.set_stop_loss_be(sym, float(entry)):
        try:
            mark_be_locked(sym)
        except Exception:
            pass
        return True
    return False


def _stale_check(p: dict[str, Any], settings: Any) -> str | None:
    """Time-based exit: close losing trades older than maxHoldMinutes.
    Trailing-not-activated proxy = currently in the red. Winners ride.

    Open time source priority:
      1. Local positions.json (recorded when bot opens) — reliable
      2. CCXT position.timestamp — unreliable, often stale
      3. info.createdTime — also unreliable on Bybit
    """
    if settings.max_hold_minutes <= 0:
        return None
    sym = p.get("symbol")

    # Prefer locally-tracked open time — set by exchange.market_buy/sell.
    open_ms = 0
    try:
        from memory.positions import get_open_time
        local_ts = get_open_time(sym) if sym else None
        if local_ts:
            open_ms = local_ts
    except Exception:
        pass

    # Fallback to CCXT-reported timestamp (unreliable for Bybit perp)
    if open_ms <= 0:
        open_ms = int(p.get("timestamp") or 0)
    if open_ms <= 0:
        try:
            open_ms = int((p.get("info") or {}).get("createdTime") or 0)
        except Exception:
            open_ms = 0
    if open_ms <= 0:
        return None  # can't determine age, skip

    age_min = (time.time() * 1000 - open_ms) / 60000
    if age_min < settings.max_hold_minutes:
        return None
    entry = p.get("entryPrice")
    mark = p.get("markPrice")
    if not entry or not mark:
        return None
    pnl_pct = (float(mark) - float(entry)) / float(entry) * 100
    if p.get("side") == "short":
        pnl_pct = -pnl_pct
    if pnl_pct >= 0:
        return None
    return f"stale_timeout age={age_min:.0f}m pnl={pnl_pct:.2f}%"


async def _learn_from_close(settings: Any, position: dict[str, Any], reason: str) -> None:
    if not settings.openrouter_api_key:
        save_lesson(
            f"Closed {position['symbol']} {position.get('side')} — {reason}",
            {"position": position, "reason": reason},
        )
        return
    prompt = (
        f"A trade just closed. Position: {position}. Close reason: {reason}. "
        "Write ONE concise lesson (max 200 chars) for future reference. "
        "Plain text only — no JSON, no markdown."
    )
    try:
        async with httpx.AsyncClient(timeout=60) as c:
            r = await c.post(
                f"{settings.openrouter_base_url}/chat/completions",
                headers={"Authorization": f"Bearer {settings.openrouter_api_key}"},
                json={
                    "model": settings.management_model,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            r.raise_for_status()
            summary = r.json()["choices"][0]["message"]["content"].strip()[:200]
    except Exception as e:
        summary = f"Closed {position['symbol']} — {reason} (lesson_gen_error: {e})"
    save_lesson(summary, {"position": position, "reason": reason})


async def _update_auto_bias(notifier: Any, exchange: Any) -> None:
    """If user is on auto-bias, refresh the effective bias from BTC's 1h trend."""
    if get_direction_bias() != "auto":
        return
    try:
        ohlcv = exchange.fetch_ohlcv("BTC/USDT:USDT", limit=100, timeframe="1h")
        m = compute_indicators(ohlcv)
        btc_trend = m.get("trend", "flat")
    except Exception as e:
        log.warning("auto-bias: BTC trend fetch failed: %s", e)
        return
    new_bias = "long" if btc_trend == "up" else "short" if btc_trend == "down" else "both"
    old = get_effective_bias()
    if old != new_bias:
        set_auto_bias_effective(new_bias)
        emo_old = {"long": "🟢", "short": "🔴", "both": "↔️"}.get(old, "↔️")
        emo_new = {"long": "🟢", "short": "🔴", "both": "↔️"}.get(new_bias, "↔️")
        await notifier.send(
            f"🔄 <b>Auto-bias</b>  ·  <i>BTC 1h trend {btc_trend}</i>\n"
            f"   {emo_old} {old} → {emo_new} <b>{new_bias}</b>"
        )


async def _check_daily_loss(notifier: Any, exchange: Any, settings: Any) -> None:
    """Pause autonomous trading if today's realized PnL breaches dailyMaxLossPct."""
    if is_paused():
        return
    threshold = settings.daily_max_loss_pct
    if threshold >= 0:
        return
    stats = today_stats()
    if stats["total"] == 0:
        return
    try:
        wallet = exchange.fetch_unified_wallet()
        equity = float(wallet.get("totalEquity") or 0)
    except Exception:
        return
    if equity <= 0:
        return
    pct = (stats["total_pnl"] / equity) * 100
    if pct <= threshold:
        pause(f"daily loss limit hit: {pct:.2f}%")
        await notifier.send(
            f"🚨 <b>Daily loss limit hit</b>\n"
            f"   today: <b>${stats['total_pnl']:.2f}</b>  ({pct:+.2f}% of equity)\n"
            f"   limit: {threshold:.1f}%\n"
            f"   <i>auto-paused — /resume when ready</i>"
        )


async def run_order_agent(settings: Any, exchange: Any, notifier: Any) -> None:
    log.info("order_agent run")
    try:
        new_closes = _reconcile_lessons(exchange)
        # Notify on Bybit-side closes (trailing/TP/SL fired between bot scans).
        # Skip closes that were just manually triggered via /close — those already
        # got an instant 🤚 manual-close message; we don't want a duplicate.
        if new_closes:
            from memory.positions import consume_manual_close
            from core.format import reconciled_close_msg
            def _ccxt_sym(bybit_sym: str) -> str:
                # AVAXUSDT → AVAX/USDT:USDT (matches tracker key)
                base = bybit_sym.replace("USDT", "")
                return f"{base}/USDT:USDT"
            non_manual = [r for r in new_closes if not consume_manual_close(_ccxt_sym(r.get("symbol", "")))]
            if non_manual:
                await notifier.send(reconciled_close_msg(non_manual))
        await _update_auto_bias(notifier, exchange)
        await _check_daily_loss(notifier, exchange, settings)
        await _maybe_switch_strategy(notifier, settings)
        positions = exchange.fetch_positions()
        if not positions:
            return

        # Move SL to break-even on positions that crossed +breakEvenAt%.
        # One-shot per position (tracked in positions.json::be_locked).
        be_just_locked: list[dict[str, Any]] = []
        for p in positions:
            if _check_break_even(p, settings, exchange):
                be_just_locked.append(p)
        if be_just_locked:
            lines = ["🔒 <b>SL moved to break-even</b>  <i>(loss-proofed)</i>"]
            for p in be_just_locked:
                base = (p.get("symbol") or "").split("/")[0]
                side = p.get("side", "?")
                side_emoji = "🟢" if side == "long" else "🔴"
                entry = float(p.get("entryPrice") or 0)
                mark = float(p.get("markPrice") or 0)
                pnl_pct = (mark - entry) / entry * 100 if entry else 0
                if side == "short":
                    pnl_pct = -pnl_pct
                lines.append(
                    f"   {side_emoji} <b>{base}</b> {side}  ·  +{pnl_pct:.2f}% locked at entry"
                )
            await notifier.send("\n".join(lines))

        to_close: list[tuple[dict[str, Any], str]] = []
        remaining: list[dict[str, Any]] = []
        for p in positions:
            hard = _hard_stop_check(p, settings)
            if hard:
                to_close.append((p, hard))
                continue
            stale = _stale_check(p, settings)
            if stale:
                to_close.append((p, stale))
                continue
            remaining.append(p)

        if remaining:
            unique_syms = {p["symbol"] for p in remaining}
            metrics_by_sym: dict[str, dict[str, Any] | None] = {}
            for sym in unique_syms:
                try:
                    ohlcv = exchange.fetch_ohlcv(sym, limit=200)
                    metrics_by_sym[sym] = compute_indicators(ohlcv)
                except Exception as e:
                    log.warning("fetch_ohlcv failed for %s: %s", sym, e)
                    metrics_by_sym[sym] = None

            rule_closes: dict[str, str | None] = {}
            for p in remaining:
                m = metrics_by_sym.get(p["symbol"])
                rule_closes[p["symbol"]] = rule_close(p, m) if m else None

            source = "rule"
            llm_by_sym: dict[str, dict[str, str]] = {}

            if settings.openrouter_api_key:
                user_prompt = _build_user_prompt(remaining, settings)
                try:
                    raw = await _call_llm(settings, user_prompt)
                    llm_by_sym = {d["symbol"]: d for d in _parse(raw)}
                    source = "llm"
                except Exception as e:
                    log.warning("LLM unavailable, using rule: %s: %s", type(e).__name__, e)

            for p in remaining:
                if source == "llm":
                    d = llm_by_sym.get(p["symbol"])
                    if d and d["decision"] == "CLOSE":
                        to_close.append((p, f"[llm] {d['reason'] or 'close'}"))
                else:
                    reason = rule_closes.get(p["symbol"])
                    if reason:
                        to_close.append((p, f"[rule] {reason}"))

        for p, reason in to_close:
            log_decision(
                actor="order_agent",
                symbol=p["symbol"],
                action="CLOSE",
                reason=reason,
                metrics=p,
            )
            exchange.close_position(p)
            await notifier.send(close_msg(p, reason=reason, dry_run=settings.dry_run))
            await _learn_from_close(settings, p, reason)

    except Exception as e:
        log.exception("order_agent failed")
        await notifier.send(f"⚠️ Order agent error: {e}")
