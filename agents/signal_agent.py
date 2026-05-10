"""Signal screening agent — scheduled every signalIntervalMin minutes."""
from __future__ import annotations

import json
import logging
import re
from typing import Any

import httpx

from core.format import actions_msg, signal_scan_msg
from core.rules import rule_signal
from core.runtime import (
    get_direction_bias,
    get_effective_bias,
    is_paused,
    is_quiet,
    set_auto_bias_effective,
)
from core.strategy import compute_indicators
from memory.decision_log import decisions_for_prompt, log_decision
from memory.lessons import lessons_for_prompt


log = logging.getLogger(__name__)


SYSTEM_PROMPT = """You are ONX, a disciplined crypto trading screener for Bybit.
Output ONLY a JSON object — no prose, no markdown — with keys:
  action: "BUY" | "SELL" | "SKIP"
  confidence: "low" | "medium" | "high"
  reason: short one-line explanation citing the indicators

Rules:
- Prefer SKIP unless indicators show a clear setup.
- BUY when RSI is oversold (<35) AND MACD is turning bullish, or price near BB lower band with bullish momentum.
- SELL when RSI is overbought (>70) AND MACD is turning bearish, or price near BB upper band with bearish momentum.
- Respect the lessons learned from past trades."""


def _build_user_prompt(metrics: dict[str, Any], symbol: str, timeframe: str) -> str:
    return f"""Symbol: {symbol} ({timeframe})
Indicators (latest candle):
- price: {metrics['price']}
- RSI(14): {metrics['rsi']}
- MACD histogram: {metrics['macd_hist']} ({metrics['macd_state']})
- BB upper/lower: {metrics['bb_upper']} / {metrics['bb_lower']}
- BB position: {metrics['bb_position']} (0=lower band, 1=upper band)

Past lessons:
{lessons_for_prompt()}

Recent decisions:
{decisions_for_prompt()}

Decide the action for the next 30–60 minutes. Output JSON only."""


def _parse(content: str) -> dict[str, str]:
    m = re.search(r"\{[\s\S]*\}", content)
    if not m:
        return {"action": "SKIP", "confidence": "low", "reason": "parse_error"}
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError:
        return {"action": "SKIP", "confidence": "low", "reason": "json_error"}
    action = str(obj.get("action", "SKIP")).upper()
    if action not in ("BUY", "SELL", "SKIP"):
        action = "SKIP"
    return {
        "action": action,
        "confidence": str(obj.get("confidence", "low")).lower(),
        "reason": str(obj.get("reason", ""))[:300],
    }


async def _call_llm(settings: Any, user_prompt: str) -> str:
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(
            f"{settings.openrouter_base_url}/chat/completions",
            headers={"Authorization": f"Bearer {settings.openrouter_api_key}"},
            json={
                "model": settings.screening_model,
                "messages": [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
            },
        )
        r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"]


async def _decide_one(
    settings: Any, exchange: Any, symbol: str,
    btc_pct_change_15m: float | None = None,
) -> dict[str, Any] | None:
    try:
        ohlcv = exchange.fetch_ohlcv(symbol, limit=200)
    except Exception as e:
        log.warning("fetch_ohlcv failed for %s: %s", symbol, e)
        return None
    try:
        metrics = compute_indicators(ohlcv)
    except Exception as e:
        log.warning("compute_indicators failed for %s: %s", symbol, e)
        return None

    if settings.higher_timeframe:
        try:
            higher_ohlcv = exchange.fetch_ohlcv(
                symbol, limit=100, timeframe=settings.higher_timeframe
            )
            higher = compute_indicators(higher_ohlcv)
            metrics["higher_tf_trend"] = higher.get("trend", "flat")
        except Exception as e:
            log.warning("higher-TF fetch failed for %s: %s", symbol, e)
            metrics["higher_tf_trend"] = "flat"

    if btc_pct_change_15m is not None:
        metrics["btc_pct_change_15m"] = btc_pct_change_15m

    decision = rule_signal(metrics)
    source = "rule"

    if settings.openrouter_api_key:
        user_prompt = _build_user_prompt(metrics, symbol, settings.timeframe)
        try:
            raw = await _call_llm(settings, user_prompt)
            decision = _parse(raw)
            source = "llm"
        except Exception as e:
            log.warning("LLM unavailable for %s, using rule: %s: %s", symbol, type(e).__name__, e)

    log_decision(
        actor="signal_agent",
        symbol=symbol,
        action=decision["action"],
        reason=f"[{source}] {decision['reason']}",
        metrics=metrics,
        tier=decision.get("tier"),
    )
    return {"symbol": symbol, "decision": decision, "source": source, "metrics": metrics}


async def _refresh_auto_bias(exchange: Any) -> None:
    """ADX-weighted auto-bias: enforce direction only when BTC trend is VERY strong
    (1h ADX > 35). Below that, allow both directions — mean-rev shines in chop.
    Walk-forward (2026-05-11, 6×30d): ADX>35 +$2032/180d vs ADX>25, avg rank 2.0/5.
    """
    if get_direction_bias() != "auto":
        return
    try:
        ohlcv = exchange.fetch_ohlcv("BTC/USDT:USDT", limit=100, timeframe="1h")
        m = compute_indicators(ohlcv)
        btc_trend = m.get("trend", "flat")
        btc_adx = m.get("adx", 0)
    except Exception as e:
        log.warning("auto-bias refresh failed: %s", e)
        return

    if btc_adx <= 35:
        new_bias = "both"  # chop / mild trend — mean-rev free
    else:
        new_bias = "long" if btc_trend == "up" else "short" if btc_trend == "down" else "both"
    set_auto_bias_effective(new_bias)
    log.info("auto-bias refresh: BTC trend=%s ADX=%.0f → bias=%s", btc_trend, btc_adx, new_bias)


def _btc_15m_pct_change(exchange: Any) -> float | None:
    """Compute BTC's last closed 15m bar % change. None on fetch failure."""
    try:
        bars = exchange.fetch_ohlcv("BTC/USDT:USDT", limit=5, timeframe="15m")
        if len(bars) < 2:
            return None
        last_closed = bars[-2]  # iloc[-2] = closed bar
        o, c = float(last_closed[1]), float(last_closed[4])
        if o > 0:
            return (c / o - 1) * 100
    except Exception as e:
        log.warning("BTC ref fetch failed for cascade gate: %s", e)
    return None


async def run_signal_agent(settings: Any, exchange: Any, notifier: Any) -> None:
    log.info("signal_agent run — symbols=%s", settings.symbols)
    try:
        await _refresh_auto_bias(exchange)
        btc_pct = _btc_15m_pct_change(exchange)
        if btc_pct is not None:
            log.info("BTC 15m bar change: %+.2f%%", btc_pct)
        results = []
        for sym in settings.symbols:
            r = await _decide_one(settings, exchange, sym, btc_pct_change_15m=btc_pct)
            if r:
                results.append(r)

        if not results:
            await notifier.send("⚠️ Signal scan: all symbols failed to fetch data")
            return

        paused = is_paused()
        if paused:
            scan_msg = "⏸ <i>paused — no orders will fire</i>\n\n" + signal_scan_msg(results)
            await notifier.send(scan_msg)
            return

        try:
            held = {p["symbol"] for p in exchange.fetch_positions()}
        except Exception as e:
            log.warning("could not fetch positions for dedup: %s", e)
            held = set()

        cooldown_min = settings.cooldown_minutes_after_loss
        cooldown_until: dict[str, int] = {}
        if cooldown_min > 0:
            try:
                import time
                cutoff = int(time.time() * 1000) - cooldown_min * 60 * 1000
                for r in exchange.fetch_closed_pnl(limit=50):
                    if r["pnl"] >= 0:
                        continue
                    if r["ts_ms"] < cutoff:
                        continue
                    sym_key = next(
                        (s for s in settings.symbols
                         if s.replace("/", "").replace(":USDT", "") == r["symbol"]),
                        None,
                    )
                    if sym_key:
                        cooldown_until[sym_key] = max(
                            cooldown_until.get(sym_key, 0),
                            r["ts_ms"] + cooldown_min * 60 * 1000,
                        )
            except Exception as e:
                log.warning("could not fetch closed-pnl for cooldown: %s", e)

        max_pos = settings.max_positions
        filled: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []

        actionable = [r for r in results if r["decision"]["action"] in ("BUY", "SELL")]
        for r in actionable:
            action = r["decision"]["action"]
            if action not in ("BUY", "SELL"):
                continue
            sym = r["symbol"]
            base = sym.split("/")[0]
            if sym in held:
                skipped.append({"base": base, "reason": "already in position"})
                continue
            if sym in cooldown_until:
                skipped.append({"base": base, "reason": f"cooldown after stop-out ({cooldown_min}m)"})
                continue
            if len(held) >= max_pos:
                skipped.append({"base": base, "reason": f"max positions ({max_pos}) reached"})
                continue
            qty = exchange.quantity_for_usdt(sym, settings.trade_amount_usdt)
            if qty <= 0:
                skipped.append({
                    "base": base,
                    "reason": f"${settings.trade_amount_usdt} below min order size",
                })
                continue
            try:
                if action == "BUY":
                    exchange.market_buy(sym, qty)
                else:
                    exchange.market_sell(sym, qty)
                filled.append({
                    "action": action, "base": base, "qty": qty,
                    "dry_run": settings.dry_run,
                })
                held.add(sym)
            except Exception as e:
                skipped.append({"base": base, "reason": f"order error: {type(e).__name__}"})

        # Auto-quiet: only send scan summary on actionable events (fills/skips).
        # 0-event scans are silent by default — heartbeat covers liveness.
        # /quiet & /loud no longer change scan output behavior; they're no-ops
        # kept for backward compat. Heartbeat (4×/day) shows bot is alive.
        if filled or skipped:
            scan_msg = signal_scan_msg(
                results, filled=filled, skipped_post=skipped,
                slots_used=len(held), slots_max=max_pos,
                bias=get_effective_bias(),
            )
            await notifier.send(scan_msg, with_panic=True)

    except Exception as e:
        log.exception("signal_agent failed")
        await notifier.send(f"⚠️ Signal agent error: {e}")
