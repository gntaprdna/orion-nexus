"""Indicators: RSI, MACD, Bollinger Bands, EMA trend, volume, Stoch RSI, ADX.
Pure pandas — no extra deps."""
from __future__ import annotations

from typing import Any

import pandas as pd
import numpy as np


def _to_df(ohlcv: list[list[float]]) -> pd.DataFrame:
    df = pd.DataFrame(ohlcv, columns=["ts", "open", "high", "low", "close", "volume"])
    df["ts"] = pd.to_datetime(df["ts"], unit="ms", utc=True)
    return df


def _safe_float(v: Any, default: float = 0.0) -> float:
    """Convert pandas / numpy values (incl pd.NA, NaN) to plain float."""
    try:
        if v is None or pd.isna(v):
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9):
    ema_fast = close.ewm(span=fast, adjust=False).mean()
    ema_slow = close.ewm(span=slow, adjust=False).mean()
    line = ema_fast - ema_slow
    sig = line.ewm(span=signal, adjust=False).mean()
    return {"macd": line, "signal": sig, "hist": line - sig}


def bollinger_bands(close: pd.Series, period: int = 20, std: float = 2.0):
    mid = close.rolling(period).mean()
    sd = close.rolling(period).std()
    return {"mid": mid, "upper": mid + std * sd, "lower": mid - std * sd}


def stoch_rsi(close: pd.Series, rsi_period: int = 14, stoch_period: int = 14,
              k_smooth: int = 3, d_smooth: int = 3):
    """Stochastic RSI — applies stochastic to RSI for sharper momentum signal.
    Returns %K and %D in 0–100 range. <20 = oversold, >80 = overbought."""
    r = rsi(close, rsi_period).astype(float)
    lo = r.rolling(stoch_period).min()
    hi = r.rolling(stoch_period).max()
    rng = (hi - lo).where(lambda s: s > 0)
    raw_k = (100 * (r - lo) / rng).fillna(50)
    k = raw_k.rolling(k_smooth).mean().fillna(50)
    d = k.rolling(d_smooth).mean().fillna(50)
    return {"k": k, "d": d}


def adx(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14):
    """Average Directional Index — measures trend strength (0–100).
    >25 = strong trend, <20 = chop/range."""
    high = high.astype(float)
    low = low.astype(float)
    close = close.astype(float)

    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = (((up_move > down_move) & (up_move > 0)).astype(float)
               * up_move.clip(lower=0).fillna(0))
    minus_dm = (((down_move > up_move) & (down_move > 0)).astype(float)
                * down_move.clip(lower=0).fillna(0))

    prev_close = close.shift()
    tr = pd.concat(
        [(high - low), (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).astype(float).max(axis=1)

    atr_ = tr.ewm(alpha=1 / period, adjust=False).mean()
    atr_safe = atr_.where(atr_ > 0)
    plus_di = 100 * (plus_dm.ewm(alpha=1 / period, adjust=False).mean() / atr_safe)
    minus_di = 100 * (minus_dm.ewm(alpha=1 / period, adjust=False).mean() / atr_safe)
    di_sum = (plus_di + minus_di).where(lambda s: s > 0)
    dx = 100 * (plus_di - minus_di).abs() / di_sum
    return dx.ewm(alpha=1 / period, adjust=False).mean().fillna(0)


def precompute_indicators(ohlcv: list[list[float]]) -> dict[str, Any]:
    """Vectorized variant of compute_indicators — computes every indicator once
    over the full series. Pair with metrics_at(p, i) to read a per-bar snapshot.

    Used by the backtest simulator to avoid recomputing on every bar.
    """
    df = _to_df(ohlcv)
    close = df["close"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    volume = df["volume"].astype(float)

    rsi_s = rsi(close)
    m = macd(close)
    hist = m["hist"]
    hist_prev = hist.shift(1)

    bb = bollinger_bands(close)
    bb_upper = bb["upper"]
    bb_lower = bb["lower"]
    bb_pos = (close - bb_lower) / (bb_upper - bb_lower + 1e-9)

    ema_short = close.ewm(span=21, adjust=False).mean()
    ema_long = close.ewm(span=50, adjust=False).mean()

    vol_avg = volume.rolling(20).mean()
    vol_ratio = (volume / vol_avg.where(vol_avg > 0)).fillna(0)

    sr = stoch_rsi(close)
    adx_s = adx(high, low, close)

    return {
        "close": close,
        "rsi": rsi_s,
        "hist": hist,
        "hist_prev": hist_prev,
        "bb_upper": bb_upper,
        "bb_lower": bb_lower,
        "bb_pos": bb_pos,
        "ema_short": ema_short,
        "ema_long": ema_long,
        "vol_ratio": vol_ratio,
        "stoch_k": sr["k"],
        "stoch_d": sr["d"],
        "adx": adx_s,
        "n": len(df),
    }


def metrics_at(p: dict[str, Any], i: int) -> dict[str, Any]:
    """Return the same shape as compute_indicators() for bar index i."""
    last_close = _safe_float(p["close"].iat[i])
    last_rsi = _safe_float(p["rsi"].iat[i], default=50.0)
    h = _safe_float(p["hist"].iat[i])
    hp = _safe_float(p["hist_prev"].iat[i])

    if h > 0 and h > hp:
        macd_state = "bullish"
    elif h < 0 and h < hp:
        macd_state = "bearish"
    else:
        macd_state = "flat"

    upper = _safe_float(p["bb_upper"].iat[i])
    lower = _safe_float(p["bb_lower"].iat[i])
    es = _safe_float(p["ema_short"].iat[i])
    el = _safe_float(p["ema_long"].iat[i])

    if last_close > el and es > el:
        trend = "up"
    elif last_close < el and es < el:
        trend = "down"
    else:
        trend = "flat"

    return {
        "price": last_close,
        "rsi": round(last_rsi, 2),
        "macd_hist": round(h, 4),
        "macd_state": macd_state,
        "bb_upper": round(upper, 2),
        "bb_lower": round(lower, 2),
        "bb_position": round(_safe_float(p["bb_pos"].iat[i]), 2),
        "ema_short": round(es, 4),
        "ema_long": round(el, 4),
        "trend": trend,
        "volume_ratio": round(_safe_float(p["vol_ratio"].iat[i]), 2),
        "stoch_k": round(_safe_float(p["stoch_k"].iat[i], default=50.0), 2),
        "stoch_d": round(_safe_float(p["stoch_d"].iat[i], default=50.0), 2),
        "adx": round(_safe_float(p["adx"].iat[i]), 2),
        "candles": p["n"],
    }


def compute_indicators(ohlcv: list[list[float]]) -> dict[str, Any]:
    df = _to_df(ohlcv)
    close = df["close"]
    volume = df["volume"]

    rsi_s = rsi(close)
    m = macd(close)
    bb = bollinger_bands(close)

    # Read iloc[-2] = last fully-CLOSED bar (iloc[-1] is the in-progress
    # partial bar at scan time). Mean-reversion strategy needs closed-bar
    # facts, not mid-bar noise. Backtest already walks closed bars.
    last_close = _safe_float(close.iloc[-2])
    last_rsi = _safe_float(rsi_s.iloc[-2], default=50.0)
    hist = _safe_float(m["hist"].iloc[-2])
    hist_prev = _safe_float(m["hist"].iloc[-3])

    if hist > 0 and hist > hist_prev:
        macd_state = "bullish"
    elif hist < 0 and hist < hist_prev:
        macd_state = "bearish"
    else:
        macd_state = "flat"

    upper = _safe_float(bb["upper"].iloc[-2])
    lower = _safe_float(bb["lower"].iloc[-2])
    bb_pos = (last_close - lower) / (upper - lower + 1e-9)

    ema_short = _safe_float(close.ewm(span=21, adjust=False).mean().iloc[-2])
    ema_long = _safe_float(close.ewm(span=50, adjust=False).mean().iloc[-2])
    if last_close > ema_long and ema_short > ema_long:
        trend = "up"
    elif last_close < ema_long and ema_short < ema_long:
        trend = "down"
    else:
        trend = "flat"

    vol_avg = _safe_float(volume.rolling(20).mean().iloc[-2])
    vol_last = _safe_float(volume.iloc[-2])
    vol_ratio = (vol_last / vol_avg) if vol_avg > 0 else 0.0

    sr = stoch_rsi(close)
    stoch_k = _safe_float(sr["k"].iloc[-2], default=50.0)
    stoch_d = _safe_float(sr["d"].iloc[-2], default=50.0)

    adx_v = _safe_float(adx(df["high"], df["low"], close).iloc[-2])

    return {
        "price": last_close,
        "rsi": round(last_rsi, 2),
        "macd_hist": round(hist, 4),
        "macd_state": macd_state,
        "bb_upper": round(upper, 2),
        "bb_lower": round(lower, 2),
        "bb_position": round(bb_pos, 2),
        "ema_short": round(ema_short, 4),
        "ema_long": round(ema_long, 4),
        "trend": trend,
        "volume_ratio": round(vol_ratio, 2),
        "stoch_k": round(stoch_k, 2),
        "stoch_d": round(stoch_d, 2),
        "adx": round(adx_v, 2),
        "candles": len(df),
    }
