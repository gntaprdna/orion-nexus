"""Daily digest builders — morning brief + evening recap.

Both run on cron triggers (08:00 WIB and 22:00 WIB) and post to Telegram.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from core.runtime import get_stats_start_ts_ms
from core.strategy import compute_indicators
from core.timez import LOCAL_TZ, from_ms, now_local


def _local_day_bounds(offset_days: int = 0) -> tuple[int, int]:
    """Return (start_ms, end_ms) for the local-day N days from today.
    offset_days=0 → today; -1 → yesterday."""
    now = now_local()
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    target = midnight + timedelta(days=offset_days)
    start_ms = int(target.timestamp() * 1000)
    end_ms = int((target + timedelta(days=1)).timestamp() * 1000)
    return start_ms, end_ms


def _agg_window(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    if n == 0:
        return {"n": 0, "wins": 0, "losses": 0, "wr": 0, "net": 0.0, "best": None, "worst": None}
    wins = sum(1 for r in rows if r.get("pnl", 0) > 0)
    losses = sum(1 for r in rows if r.get("pnl", 0) < 0)
    decided = wins + losses
    wr = (wins / decided * 100) if decided else 0
    net = sum(r.get("pnl", 0) for r in rows)
    best = max(rows, key=lambda r: r.get("pnl", 0))
    worst = min(rows, key=lambda r: r.get("pnl", 0))
    return {"n": n, "wins": wins, "losses": losses, "wr": wr, "net": net, "best": best, "worst": worst}


def _fmt_money(x: float) -> str:
    return f"${x:+,.2f}"


def _trade_label(r: dict[str, Any]) -> str:
    sym = (r.get("symbol") or "?").replace("USDT", "")
    side = r.get("side", "?")
    pnl = r.get("pnl", 0)
    return f"{sym} {side} {_fmt_money(pnl)}"


def build_morning_brief(exchange: Any, settings: Any) -> str:
    """08:00 WIB digest — yesterday + 7-day avg + current open."""
    rows = exchange.fetch_closed_pnl(limit=200)
    start_check = get_stats_start_ts_ms()
    if start_check:
        rows = [r for r in rows if r.get("ts_ms", 0) >= start_check]

    y_start, y_end = _local_day_bounds(offset_days=-1)
    yesterday = [r for r in rows if y_start <= r.get("ts_ms", 0) < y_end]

    week_ago_ms = int((now_local() - timedelta(days=7)).timestamp() * 1000)
    last_7d = [r for r in rows if r.get("ts_ms", 0) >= week_ago_ms]

    y = _agg_window(yesterday)
    w = _agg_window(last_7d)

    try:
        positions = exchange.fetch_positions()
        open_n = len(positions)
        unr = sum(float(p.get("unrealizedPnl") or 0) for p in positions)
    except Exception:
        open_n = 0
        unr = 0.0

    daily_avg = (w["net"] / 7) if w["n"] > 0 else 0
    today_label = now_local().strftime("%b %d")

    lines = [
        f"🌅 <b>Morning brief · {today_label}</b>",
        "",
    ]
    if y["n"] == 0:
        lines.append("<b>Yesterday:</b>  <i>no trades</i>")
    else:
        lines.append(
            f"<b>Yesterday:</b>  <b>{_fmt_money(y['net'])}</b>  ·  "
            f"{y['wins']}W/{y['losses']}L  ·  {y['wr']:.0f}% WR  ·  {y['n']} trades"
        )
        if y["best"] and y["best"].get("pnl", 0) > 0:
            lines.append(f"   ▲ best:  {_trade_label(y['best'])}")
        if y["worst"] and y["worst"].get("pnl", 0) < 0:
            lines.append(f"   ▼ worst: {_trade_label(y['worst'])}")

    lines.append("")
    if w["n"] > 0:
        lines.append(
            f"<b>7-day:</b>  {_fmt_money(w['net'])}  ·  "
            f"avg <b>{_fmt_money(daily_avg)}/day</b>  ·  {w['wr']:.0f}% WR"
        )
    else:
        lines.append("<b>7-day:</b>  <i>no recent activity</i>")

    lines.append("")
    if open_n == 0:
        lines.append(f"<b>Open:</b>  <i>no positions — full capacity</i>")
    else:
        lines.append(f"<b>Open:</b>  {open_n} position{'s' if open_n != 1 else ''}  ·  unr <b>{_fmt_money(unr)}</b>")

    return "\n".join(lines)


def build_heartbeat(exchange: Any, settings: Any) -> str:
    """Compact heartbeat — alive + today PnL + open + slots free + BTC + progress bar.

    Fires every 4h. Includes daily-cap progress bar, BTC price/Δ, color-coded
    by today's net.
    """
    from core.format import progress_bar, streak_badge
    from memory.stats import current_streak

    rows = exchange.fetch_closed_pnl(limit=50)
    start_check = get_stats_start_ts_ms()
    if start_check:
        rows = [r for r in rows if r.get("ts_ms", 0) >= start_check]

    t_start, t_end = _local_day_bounds(0)
    today = [r for r in rows if t_start <= r.get("ts_ms", 0) < t_end]
    t = _agg_window(today)

    try:
        positions = exchange.fetch_positions()
        open_n = len(positions)
        unr = sum(float(p.get("unrealizedPnl") or 0) for p in positions)
    except Exception:
        open_n = 0
        unr = 0.0

    slots_max = settings.max_positions
    now_str = now_local().strftime("%H:%M")

    # Color emoji based on today's combined PnL
    combined = t["net"] + unr
    if combined > 5:
        mood = "🟢"
    elif combined < -5:
        mood = "🔴"
    else:
        mood = "🟡"

    lines = [f"💓 {mood} <b>Heartbeat · {now_str} WIB</b>"]

    # TL;DR — 1-line plain English summary
    try:
        from memory.stats import current_streak
        cnt, st = current_streak([{"pnl": r.get("pnl", 0), "ts_ms": r.get("ts_ms", 0)} for r in rows])
        if t["n"] == 0 and open_n == 0:
            tldr = "quiet — no activity"
        elif combined > 10:
            tldr = f"good day so far ({_fmt_money(combined)})"
        elif combined < -30:
            tldr = f"rough session ({_fmt_money(combined)})"
        elif open_n > 0 and unr > 0:
            tldr = f"recovering — {open_n} open positive"
        elif open_n > 0 and unr < 0:
            tldr = f"holding {open_n} open under water"
        else:
            tldr = f"flat session ({_fmt_money(combined)})"
        if cnt >= 3:
            streak_word = "win" if st == "W" else "loss"
            tldr += f" · {cnt}{st} {streak_word} streak"
        lines.append(f"   <i>📰 {tldr}</i>")
    except Exception:
        pass
    lines.append("")

    # Daily progress bar against cap
    try:
        wallet_total = 1000.0  # default assumption
        try:
            equity = exchange.fetch_balance()
            wallet_total = float(equity.get("total", {}).get("USDT", 1000) or 1000)
        except Exception:
            pass
        cap_pct = float(settings.daily_max_loss_pct or -10)
        cap_usd = abs(cap_pct) * wallet_total / 100
        loss = -combined if combined < 0 else 0
        pct = (loss / cap_usd * 100) if cap_usd > 0 else 0
        bar = progress_bar(loss, cap_usd, width=20)
        if combined < 0:
            lines.append(f"   loss to cap: <b>{_fmt_money(combined)}</b> / -${cap_usd:,.2f}  ({pct:.0f}%)")
            lines.append(f"   <code>{bar}</code>")
    except Exception:
        pass

    if t["n"] == 0 and open_n == 0:
        lines.append(f"   <i>no activity today</i>  ·  slots <b>{open_n}/{slots_max}</b>")
    else:
        line2_parts = []
        if t["n"] > 0:
            line2_parts.append(f"realized <b>{_fmt_money(t['net'])}</b>")
            line2_parts.append(f"{t['wins']}W/{t['losses']}L")
        line2_parts.append(f"open <b>{open_n}/{slots_max}</b>")
        if open_n > 0:
            line2_parts.append(f"unr <b>{_fmt_money(unr)}</b>")
        lines.append("   " + "  ·  ".join(line2_parts))

        # Streak badge
        try:
            cnt, st = current_streak([{"pnl": r.get("pnl", 0), "ts_ms": r.get("ts_ms", 0)} for r in rows])
            sb = streak_badge(cnt, st)
            if sb:
                lines.append(f"   {sb}")
        except Exception:
            pass

    # BTC quick read
    try:
        btc_ohlcv = exchange.fetch_ohlcv("BTC/USDT:USDT", limit=5, timeframe="15m")
        if len(btc_ohlcv) >= 2:
            last_bar = btc_ohlcv[-2]
            o, c = float(last_bar[1]), float(last_bar[4])
            chg = (c / o - 1) * 100 if o > 0 else 0
            arrow = "↑" if chg > 0 else "↓" if chg < 0 else "→"
            lines.append(f"   BTC ${c/1000:.1f}K  {arrow} {chg:+.2f}%")
    except Exception:
        pass

    return "\n".join(lines)


def build_evening_recap(exchange: Any, settings: Any) -> str:
    """22:00 WIB digest — today's session + open going into night + regime read."""
    rows = exchange.fetch_closed_pnl(limit=200)
    start_check = get_stats_start_ts_ms()
    if start_check:
        rows = [r for r in rows if r.get("ts_ms", 0) >= start_check]

    t_start, t_end = _local_day_bounds(offset_days=0)
    today = [r for r in rows if t_start <= r.get("ts_ms", 0) < t_end]

    t = _agg_window(today)

    try:
        positions = exchange.fetch_positions()
        open_n = len(positions)
        unr = sum(float(p.get("unrealizedPnl") or 0) for p in positions)
    except Exception:
        open_n = 0
        unr = 0.0

    # Quick regime read — BTC 1h ADX
    regime = "?"
    try:
        ohlcv_btc = exchange.fetch_ohlcv("BTC/USDT:USDT", limit=100, timeframe="1h")
        m = compute_indicators(ohlcv_btc)
        adx = m.get("adx", 0)
        if adx < 20:
            regime = f"ranging (ADX {adx:.0f}) — favorable"
        elif adx < 25:
            regime = f"neutral (ADX {adx:.0f})"
        else:
            regime = f"trending (ADX {adx:.0f}) — choppy for mean-rev"
    except Exception:
        regime = "—"

    today_label = now_local().strftime("%b %d")
    lines = [
        f"🌙 <b>Evening recap · {today_label}</b>",
        "",
    ]
    if t["n"] == 0:
        lines.append("<b>Today:</b>  <i>no trades closed</i>")
    else:
        lines.append(
            f"<b>Today:</b>  <b>{_fmt_money(t['net'])}</b>  ·  "
            f"{t['wins']}W/{t['losses']}L  ·  {t['wr']:.0f}% WR  ·  {t['n']} trades"
        )
        if t["best"] and t["best"].get("pnl", 0) > 0:
            lines.append(f"   ▲ best:  {_trade_label(t['best'])}")
        if t["worst"] and t["worst"].get("pnl", 0) < 0:
            lines.append(f"   ▼ worst: {_trade_label(t['worst'])}")

    lines.append("")
    if open_n == 0:
        lines.append("<b>Into the night:</b>  <i>no positions</i>")
    else:
        combined = t["net"] + unr
        lines.append(f"<b>Into the night:</b>  {open_n} open  ·  unr <b>{_fmt_money(unr)}</b>")
        lines.append(f"   combined session: <b>{_fmt_money(combined)}</b>")

    lines.append("")
    lines.append(f"<b>BTC 1h regime:</b>  <i>{regime}</i>")

    return "\n".join(lines)
