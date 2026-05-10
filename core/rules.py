"""Deterministic rule engine for the agents. Three strategy levels:

  - scout: aggressive — fires on RSI<35 + supporting indicator. Most signals,
           highest false-positive rate. Auto-engaged after consistent wins.
  - smart: scout's logic gated by 21/50-EMA trend filter and volume confirmation.
           The default. Filters out counter-trend bounces and low-conviction chop.
  - safe:  strict — all three indicators must align, plus trend filter.
           Far fewer signals, highest quality. Auto-engaged after losing streak.

Auto-switching (in agents/order_agent.py): hysteresis around `smart`:
  smart → safe   if WR < 50% over ≥20 trades
  smart → scout  if WR ≥ 70%
  safe  → smart  if WR ≥ 60%
  scout → smart  if WR < 60%
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
STRATEGY_FILE = ROOT / "data" / "strategy.json"

LEVELS = ("scout", "smart", "safe")
DEFAULT_LEVEL = "smart"

VOLUME_GATE = 1.2
SCOUT_VOLUME_FLOOR = 0.5  # zombie-volume gate; walk-forward: 41% OOS net lift vs no-gate
ADX_CHOP_GATE = 20  # below this = chop; walk-forward optimized 15→20 (+$99/60d)
BTC_CORR_MAX_PCT = 0.5  # skip alt entry when BTC moves > 0.5% / 15m (cascade protection)
STOCH_OVERSOLD = 20
STOCH_OVERBOUGHT = 80


def get_level() -> str:
    try:
        data = json.loads(STRATEGY_FILE.read_text())
        level = data.get("level", DEFAULT_LEVEL)
    except Exception:
        return DEFAULT_LEVEL
    # backward-compat from old level names
    if level == "default":
        return "scout"
    if level == "conservative":
        return "safe"
    return level if level in LEVELS else DEFAULT_LEVEL


def set_level(level: str, reason: str = "") -> None:
    if level not in LEVELS:
        raise ValueError(f"unknown level: {level}")
    STRATEGY_FILE.parent.mkdir(parents=True, exist_ok=True)
    STRATEGY_FILE.write_text(json.dumps({
        "level": level,
        "reason": reason,
        "updated": datetime.now(timezone.utc).isoformat(),
    }, indent=2))
    log.info("strategy level → %s (%s)", level, reason)


def _scout_signal(metrics: dict[str, Any]) -> dict[str, str]:
    """Scout — aggressive entries, NFI-style multi-confirmation overlay.

    Skip path: ADX < 18 (pure chop, indicators are unreliable).
    Tier-1 entries: classic RSI extreme + MACD aligned (high confidence).
    Tier-2 entries: classic + StochRSI confirmation (medium).
    Tier-3 entries: BB-band touch with non-opposing MACD (medium).
    """
    rsi = metrics["rsi"]
    macd = metrics["macd_state"]
    bb = metrics["bb_position"]
    stoch_k = metrics.get("stoch_k", 50)
    stoch_d = metrics.get("stoch_d", 50)
    adx_v = metrics.get("adx", 0)
    trend = metrics.get("trend", "flat")
    vol_ratio = metrics.get("volume_ratio", 0.0)

    if adx_v < ADX_CHOP_GATE:
        return {"action": "SKIP", "confidence": "low",
                "reason": f"chop (ADX {adx_v} < {ADX_CHOP_GATE})"}
    if vol_ratio < SCOUT_VOLUME_FLOOR:
        return {"action": "SKIP", "confidence": "low",
                "reason": f"zombie volume ({vol_ratio:.2f}× < {SCOUT_VOLUME_FLOOR})"}

    # Tier 1 — RSI extreme + MACD aligned. Highest conviction; fires regardless of trend.
    if rsi < 30 and macd == "bullish":
        return {"action": "BUY", "tier": 1, "confidence": "high",
                "reason": f"RSI {rsi} oversold + MACD bullish + ADX {adx_v:.0f}"}
    if rsi > 70 and macd == "bearish":
        return {"action": "SELL", "tier": 1, "confidence": "high",
                "reason": f"RSI {rsi} overbought + MACD bearish + ADX {adx_v:.0f}"}

    # Tier 2 — StochRSI cross confirmation (no trend gate)
    if rsi < 35 and stoch_k < STOCH_OVERSOLD and stoch_k > stoch_d and macd != "bearish":
        return {"action": "BUY", "tier": 2, "confidence": "medium",
                "reason": f"RSI {rsi} + StochRSI {stoch_k:.0f}↑ + ADX {adx_v:.0f}"}
    if rsi > 65 and stoch_k > STOCH_OVERBOUGHT and stoch_k < stoch_d and macd != "bullish":
        return {"action": "SELL", "tier": 2, "confidence": "medium",
                "reason": f"RSI {rsi} + StochRSI {stoch_k:.0f}↓ + ADX {adx_v:.0f}"}

    # Tier 3 — BB-band reversion. TREND-GATED (the worst loss source historically).
    if rsi < 35 and bb < 0.15 and macd != "bearish" and trend != "down":
        return {"action": "BUY", "tier": 3, "confidence": "medium",
                "reason": f"BB lower {bb} + RSI {rsi} + trend {trend} + ADX {adx_v:.0f}"}
    if rsi > 65 and bb > 0.85 and macd != "bullish" and trend != "up":
        return {"action": "SELL", "tier": 3, "confidence": "medium",
                "reason": f"BB upper {bb} + RSI {rsi} + trend {trend} + ADX {adx_v:.0f}"}

    return {"action": "SKIP", "confidence": "low",
            "reason": f"no setup (RSI {rsi} MACD {macd} BBpos {bb} StochK {stoch_k:.0f})"}


def _smart_signal(metrics: dict[str, Any]) -> dict[str, str]:
    base = _scout_signal(metrics)
    if base["action"] == "SKIP":
        return base
    trend = metrics.get("trend", "flat")
    vol_ratio = metrics.get("volume_ratio", 0.0)

    if base["action"] == "BUY" and trend == "down":
        return {"action": "SKIP", "confidence": "low",
                "reason": f"counter-trend ({trend}) — {base['reason']} suppressed"}
    if base["action"] == "SELL" and trend == "up":
        return {"action": "SKIP", "confidence": "low",
                "reason": f"counter-trend ({trend}) — {base['reason']} suppressed"}
    if vol_ratio < VOLUME_GATE:
        return {"action": "SKIP", "confidence": "low",
                "reason": f"low volume ({vol_ratio:.2f}× avg) — {base['reason']} suppressed"}
    base["reason"] = f"{base['reason']} | trend {trend} | vol {vol_ratio:.2f}×"
    return base


def _safe_signal(metrics: dict[str, Any]) -> dict[str, str]:
    rsi = metrics["rsi"]
    macd = metrics["macd_state"]
    bb = metrics["bb_position"]
    trend = metrics.get("trend", "flat")
    vol_ratio = metrics.get("volume_ratio", 0.0)

    if (rsi < 25 and macd == "bullish" and bb < 0.15
            and trend != "down" and vol_ratio >= VOLUME_GATE):
        return {"action": "BUY", "confidence": "high",
                "reason": f"deep oversold (RSI {rsi}, BB {bb}) + MACD bullish + trend {trend} + vol {vol_ratio:.2f}×"}
    if (rsi > 75 and macd == "bearish" and bb > 0.85
            and trend != "up" and vol_ratio >= VOLUME_GATE):
        return {"action": "SELL", "confidence": "high",
                "reason": f"deep overbought (RSI {rsi}, BB {bb}) + MACD bearish + trend {trend} + vol {vol_ratio:.2f}×"}
    return {"action": "SKIP", "confidence": "low",
            "reason": f"no strong setup (RSI {rsi} MACD {macd} BBpos {bb} trend {trend} vol {vol_ratio:.2f}×)"}


def _apply_direction_bias(decision: dict[str, str]) -> dict[str, str]:
    """Block one direction entirely when user has set long-only or short-only."""
    from core.runtime import get_effective_bias
    bias = get_effective_bias()
    if bias == "both":
        return decision
    if bias == "long" and decision["action"] == "SELL":
        return {"action": "SKIP", "confidence": "low",
                "reason": f"long-only bias — {decision['reason']} suppressed"}
    if bias == "short" and decision["action"] == "BUY":
        return {"action": "SKIP", "confidence": "low",
                "reason": f"short-only bias — {decision['reason']} suppressed"}
    return decision


def _apply_btc_corr_gate(decision: dict[str, str], metrics: dict[str, Any]) -> dict[str, str]:
    """Skip alt entries when BTC is moving > BTC_CORR_MAX_PCT / 15m.

    Cascade days: BTC dump pulls all alts down regardless of mean-rev setup.
    Walk-forward: 0.5% threshold → +$188/60d lift on 36-sym universe.
    """
    btc_pct = metrics.get("btc_pct_change_15m")
    if btc_pct is None:
        return decision  # no reference, pass through (e.g. backtest, BTC fetch failed)
    if abs(btc_pct) > BTC_CORR_MAX_PCT:
        return {"action": "SKIP", "confidence": "low",
                "reason": f"BTC moving fast ({btc_pct:+.2f}%/15m > {BTC_CORR_MAX_PCT}%) — alts unstable"}
    return decision


def _apply_higher_tf_gate(decision: dict[str, str], metrics: dict[str, Any]) -> dict[str, str]:
    """Suppress entries that conflict with the higher-timeframe trend."""
    higher = metrics.get("higher_tf_trend")
    if not higher or higher == "flat":
        return decision
    if decision["action"] == "BUY" and higher == "down":
        return {"action": "SKIP", "confidence": "low",
                "reason": f"higher-TF down — {decision['reason']} suppressed"}
    if decision["action"] == "SELL" and higher == "up":
        return {"action": "SKIP", "confidence": "low",
                "reason": f"higher-TF up — {decision['reason']} suppressed"}
    return decision


def rule_signal(metrics: dict[str, Any], level: str | None = None) -> dict[str, str]:
    if level is None:
        level = get_level()
    if level == "scout":
        decision = _scout_signal(metrics)
    elif level == "safe":
        decision = _safe_signal(metrics)
    else:
        decision = _smart_signal(metrics)
    if "higher_tf_trend" in metrics:
        decision = _apply_higher_tf_gate(decision, metrics)
    decision = _apply_btc_corr_gate(decision, metrics)
    decision = _apply_direction_bias(decision)
    return decision


def rule_close(position: dict[str, Any], metrics: dict[str, Any]) -> str | None:
    side = position.get("side")
    rsi = metrics["rsi"]
    macd = metrics["macd_state"]
    if side == "long" and rsi > 70 and macd == "bearish":
        return f"momentum reversal RSI={rsi} MACD=bearish"
    if side == "short" and rsi < 30 and macd == "bullish":
        return f"momentum reversal RSI={rsi} MACD=bullish"
    return None
