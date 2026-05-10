"""Telegram message formatters. All output is HTML-mode safe."""
from __future__ import annotations

import textwrap
from datetime import datetime
from html import escape
from typing import Any

from core.timez import from_ms


def fmt_money(n: float | None, decimals: int = 2) -> str:
    if n is None:
        return "—"
    return f"${n:,.{decimals}f}"


def fmt_price(n: float | None) -> str:
    """Money formatter with magnitude-aware decimals — handles
    $43,210 down to $0.000027 cleanly."""
    if n is None:
        return "—"
    a = abs(n)
    if a >= 100:
        return f"${n:,.2f}"
    if a >= 1:
        return f"${n:,.3f}".rstrip("0").rstrip(".")
    if a >= 0.01:
        return f"${n:.4f}"
    if a >= 0.0001:
        return f"${n:.6f}"
    return f"${n:.8f}"


def fmt_qty(n: float | None, max_decimals: int = 8) -> str:
    if n is None or n == 0:
        return "0"
    s = f"{n:,.{max_decimals}f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


def fmt_pct(n: float | None, decimals: int = 2) -> str:
    if n is None:
        return "—"
    sign = "+" if n > 0 else ""
    return f"{sign}{n:.{decimals}f}%"


def progress_bar(value: float, cap: float, width: int = 20) -> str:
    """Return a unicode progress bar. value/cap → ratio."""
    if cap == 0:
        return "─" * width
    ratio = abs(value) / abs(cap)
    ratio = min(ratio, 1.0)
    filled = int(ratio * width)
    return "▓" * filled + "░" * (width - filled)


def streak_badge(count: int, streak_type: str | None) -> str:
    """Format a streak badge. e.g., '🔥 3W' or '❄️ 4L' or '' for no streak."""
    if not streak_type or count < 2:
        return ""
    icon = "🔥" if streak_type == "W" else "❄️"
    return f"{icon} {count}{streak_type}"


def fmt_time(iso: str) -> str:
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return dt.strftime("%H:%M UTC")
    except Exception:
        return iso[:16]


def _h(s: Any) -> str:
    return escape(str(s), quote=False)


def _rsi_hint(rsi: float) -> str:
    if rsi < 30:
        return "oversold"
    if rsi < 40:
        return "low"
    if rsi > 70:
        return "overbought"
    if rsi > 60:
        return "high"
    return "neutral"


def _bb_hint(bbpos: float) -> str:
    if bbpos < 0.2:
        return "lower"
    if bbpos > 0.8:
        return "upper"
    return "mid"


COIN_EMOJI = {
    "BTC": "🟠", "ETH": "💎", "SOL": "🟣",
    "USDT": "💵", "USDC": "💵", "DAI": "💵", "BUSD": "💵",
    "BNB": "🟡", "XRP": "🌊", "DOGE": "🐕", "ADA": "🔵",
    "AVAX": "❄️", "MATIC": "🟪", "DOT": "🔴", "LINK": "🔗",
    "NEAR": "🟢", "SUI": "💧", "APT": "🟦", "ATOM": "⚛️",
    "OP": "🔴", "ARB": "🔷", "PEPE": "🐸", "SHIB": "🐕",
    "WIF": "🧢",
    "TON": "💎", "TRX": "🔴", "LTC": "🥈", "BCH": "🟢",
    "ICP": "🌐", "TIA": "🟪", "WLD": "👁", "TAO": "🤖",
    "RENDER": "🎬", "UNI": "🦄", "AAVE": "👻", "LDO": "🌊",
    "JUP": "🪐", "JTO": "🟧", "BONK": "🐕", "FLOKI": "🐺",
    "BOME": "🐸", "FIL": "📁",
    "HYPE": "💧", "VIRTUAL": "🤖", "POPCAT": "🐱", "INJ": "🟪",
    "PYTH": "🔮", "SEI": "🟦", "EIGEN": "🟫", "DYM": "🟪",
    "STX": "🟧", "AIXBT": "🤖",
}


def _coin_emoji(coin: str) -> str:
    c = coin.upper()
    if c.startswith("1000"):
        c = c[4:]
    elif c.endswith("1000"):
        c = c[:-4]
    return COIN_EMOJI.get(c, "🪙")


def _trim_qty(n: float) -> str:
    s = f"{n:,.4f}"
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


_ACTION_EMOJI = {"BUY": "🟢", "SELL": "🔴", "SKIP": "⚪"}


_TREND_EMOJI = {"up": "↗", "down": "↘", "flat": "→"}


def signal_scan_msg(
    results: list[dict[str, Any]],
    filled: list[dict[str, Any]] | None = None,
    skipped_post: list[dict[str, Any]] | None = None,
    slots_used: int | None = None,
    slots_max: int | None = None,
    bias: str | None = None,
    btc_adx: float | None = None,
) -> str:
    """Combined scan + execution summary.

    `filled` and `skipped_post` come from the agent's order-attempt loop.
    Each filled entry is matched to its setup so we show the fill status
    inline. `skipped_post` are setups that fired but couldn't be opened
    (cooldown, max positions, etc.) — distinct from "no signal" skips.
    """
    actionable = [r for r in results if r["decision"]["action"] in ("BUY", "SELL")]
    n_total = len(results)
    n_no_signal = n_total - len(actionable)
    filled = filled or []
    skipped_post = skipped_post or []

    fill_by_base: dict[str, dict[str, Any]] = {f["base"]: f for f in filled}
    skip_by_base: dict[str, dict[str, Any]] = {s["base"]: s for s in skipped_post}

    badges = []
    if slots_used is not None and slots_max is not None:
        badges.append(f"🪑 {slots_used}/{slots_max}")
    if bias and bias != "both":
        bias_emoji = "🟢" if bias == "long" else "🔴" if bias == "short" else "↔️"
        adx_str = f" ADX {btc_adx:.0f}" if btc_adx else ""
        badges.append(f"{bias_emoji} {bias}-bias{adx_str}")
    elif btc_adx is not None and bias == "both":
        badges.append(f"↔️ both (ADX {btc_adx:.0f})")
    badge_str = ("  ·  " + "  ·  ".join(badges)) if badges else ""

    if not actionable:
        return f"📡 <b>Scan</b>  ·  ⚪ <i>all clear ({n_no_signal} skipped)</i>{badge_str}"

    n_filled = len(filled)
    n_post_skip = len(skipped_post)
    head_parts = [f"<b>{n_filled}</b> filled"] if n_filled else []
    if n_post_skip:
        head_parts.append(f"<b>{n_post_skip}</b> blocked")
    head_parts.append(f"<i>{n_no_signal} no-signal</i>")
    head = "  ·  ".join(head_parts) if head_parts else f"<b>{len(actionable)}</b> setup"

    blocks = [f"📡 <b>Scan</b>  ·  {head}{badge_str}", ""]

    for r in actionable:
        d = r["decision"]
        m = r["metrics"]
        base = r["symbol"].split("/")[0]
        action = d["action"]
        emoji = _ACTION_EMOJI.get(action, "⚪")

        # Status line — was this filled, blocked, or just a setup?
        if base in fill_by_base:
            f = fill_by_base[base]
            est = f["qty"] * m["price"]
            status = (
                "✓ <b>filled</b>" if not f.get("dry_run") else "⚙️ dry-run"
            )
            qty_str = fmt_qty(f["qty"])
            status_line = f"   {status}  ·  {qty_str}  <i>(≈${est:,.0f})</i>"
        elif base in skip_by_base:
            reason = _h(skip_by_base[base]["reason"])
            status_line = f"   ⏸ <i>blocked: {reason}</i>"
        else:
            # Setup fired but agent didn't try — paused, or dedup pre-filtered
            status_line = "   ⏸ <i>setup only (no order)</i>"

        # Header line: emoji symbol action [tier] @ price
        tier = d.get("tier")
        tier_str = f"  <i>[T{tier}]</i>" if tier else ""
        blocks.append(
            f"{emoji} <b>{_h(base)}</b>  {_h(action)}{tier_str}  @ ${m['price']:,.4f}".rstrip("0").rstrip(".")
        )
        blocks.append(status_line)

        # Trigger line — concise indicator snapshot, drop the redundant verbose reason
        rsi = m.get("rsi", 0)
        stoch_k = m.get("stoch_k", 0)
        adx = m.get("adx", 0)
        macd = m.get("macd_state", "?")
        trend = m.get("trend", "?")
        trend_emoji = _TREND_EMOJI.get(trend, "→")
        vol = m.get("volume_ratio", 0.0)
        blocks.append(
            f"   RSI {rsi:.0f}  ·  Stoch {stoch_k:.0f}  ·  ADX {adx:.0f}  ·  "
            f"{trend_emoji} {trend}  ·  vol {vol:.1f}×"
        )
        blocks.append("")

    body = "\n".join(blocks).rstrip()
    if len(body) > 3800:
        body = body[:3800] + "\n<i>… truncated</i>"
    return body


def signal_msg(decision: dict[str, str], metrics: dict[str, Any], symbol: str, source: str) -> str:
    rsi = metrics["rsi"]
    bb = metrics["bb_position"]
    base = symbol.split("/")[0]
    action_emoji = _ACTION_EMOJI.get(decision["action"], "⚪")
    return (
        f"📡 {action_emoji} <b>{_h(decision['action'])}</b>  ·  "
        f"<i>{_h(decision['confidence'])} · {_h(source)}</i>\n"
        f"<b>{_h(base)}</b>  @ {fmt_money(metrics['price'])}\n"
        f"\n"
        f"   📊 RSI {rsi:.2f}  <i>({_rsi_hint(rsi)})</i>\n"
        f"   📈 MACD {_h(metrics['macd_state'])}\n"
        f"   📍 BB {bb:.2f}  <i>({_bb_hint(bb)})</i>\n"
        f"\n"
        f"💡 <i>{_h(decision['reason'])}</i>"
    )


def order_msg(side: str, symbol: str, qty: float, est_usdt: float | None, dry_run: bool) -> str:
    parts: list[str] = []
    if est_usdt:
        parts.append(f"≈ {fmt_money(est_usdt)}")
    if not dry_run:
        parts.append("✓ filled")
    line2 = f"\n   {'  ·  '.join(parts)}" if parts else ""
    return f"🛒 <b>{_h(side.upper())}</b>  {_h(symbol)}  {fmt_qty(qty)}{line2}"


def _close_reason_label(raw: str) -> str:
    """Plain-language label for close reasons — translates technical to human."""
    s = (raw or "").lower()
    if "hard_take_profit" in s:
        return "🎯 profit target +3% hit"
    if "hard_stop_loss" in s:
        return "🛡 stop-loss -3% (loss capped)"
    if "stale_timeout" in s:
        return "⏰ no progress 4h+ (slot freed)"
    if "[rule]" in s:
        return "🔄 momentum flipped against us"
    if "[llm]" in s:
        return "🤖 AI override"
    return raw[:48] if raw else "manual close"


def _bybit_close_reason(pnl: float, entry: float, exit_p: float, side: str) -> str:
    """Infer plain-language reason for Bybit-side closes from price action."""
    if not entry or not exit_p:
        return "⚡ Bybit-side close"
    pct = ((exit_p - entry) / entry * 100)
    if side == "short":
        pct = -pct
    if pct <= -2.5:
        return "🛡 SL hit (-3% loss capped)"
    if -1.0 <= pct < 0.5:
        return "🔒 BE-protect close (loss-proofed)"
    if 0.5 <= pct < 1.5:
        return "⚡ trailing close at small profit"
    if 1.5 <= pct < 3.0:
        return "⚡ trailing locked profit"
    if pct >= 3.0:
        return "🎯 TP/trailing big win"
    if pct < -1.0:
        return "⏰ stale-close (cut losing position)"
    return "⚡ Bybit-side close"


def close_msg(position: dict[str, Any], reason: str, dry_run: bool) -> str:
    """Bot-initiated close notification — clean, info-dense."""
    sym = position.get("symbol", "?")
    base = sym.split("/")[0]
    side = position.get("side", "?")
    entry = float(position.get("entryPrice") or 0)
    mark = float(position.get("markPrice") or 0)
    pnl_usd = float(position.get("unrealizedPnl") or 0)
    pnl_pct = ((mark - entry) / entry * 100) if entry else 0
    if side == "short":
        pnl_pct = -pnl_pct

    icon = "✅" if pnl_usd > 0 else "❌" if pnl_usd < 0 else "⚪"
    label = _close_reason_label(reason)
    tail = "✓ filled" if not dry_run else "⚙️ dry-run"
    pnl_str = fmt_money(pnl_usd)

    # Streak indicator (post-close, includes this trade)
    streak_str = ""
    try:
        from memory.stats import current_streak
        cnt, st = current_streak()
        sb = streak_badge(cnt, st)
        if sb:
            streak_str = f"  ·  {sb}"
    except Exception:
        pass

    return (
        f"{icon} <b>{_h(base)}</b>  {_h(side)} closed  "
        f"<b>{pnl_str}</b>  <i>({pnl_pct:+.2f}%)</i>{streak_str}\n"
        f"   exit @ {fmt_price(mark)}  ·  ⚡ {label}\n"
        f"   {tail}"
    )


def reconciled_close_msg(rows: list[dict[str, Any]]) -> str:
    """Notify on Bybit-side closes (trailing/TP/SL fired between bot scans).
    Single close → detail card. Multiple → compact list."""
    if not rows:
        return ""
    if len(rows) == 1:
        r = rows[0]
        sym = (r.get("symbol") or "?").replace("USDT", "")
        side = r.get("side", "?")
        pnl = r.get("pnl", 0)
        entry = r.get("entry", 0) or 0
        exit_p = r.get("exit", 0) or 0
        pnl_pct = ((exit_p - entry) / entry * 100) if entry else 0
        if side == "short":
            pnl_pct = -pnl_pct
        icon = "✅" if pnl > 0 else "❌" if pnl < 0 else "⚪"
        streak_str = ""
        try:
            from memory.stats import current_streak
            cnt, st = current_streak()
            sb = streak_badge(cnt, st)
            if sb:
                streak_str = f"  ·  {sb}"
        except Exception:
            pass
        reason_label = _bybit_close_reason(pnl, entry, exit_p, side)
        return (
            f"{icon} <b>{_h(sym)}</b>  {_h(side)} closed  "
            f"<b>{fmt_money(pnl)}</b>  <i>({pnl_pct:+.2f}%)</i>{streak_str}\n"
            f"   exit @ {fmt_price(exit_p)}  ·  {reason_label}"
        )
    # Multi-close digest
    total = sum(r.get("pnl", 0) for r in rows)
    head_icon = "✅" if total > 0 else "❌" if total < 0 else "⚪"
    lines = [
        f"{head_icon} <b>{len(rows)} positions closed</b>  <i>(Bybit-side, reconciled)</i>",
        f"   net: <b>{fmt_money(total)}</b>",
        "",
    ]
    for r in sorted(rows, key=lambda x: -x.get("pnl", 0)):
        pnl = r.get("pnl", 0)
        sym = (r.get("symbol") or "?").replace("USDT", "")
        side = r.get("side", "?")
        entry = r.get("entry", 0) or 0
        exit_p = r.get("exit", 0) or 0
        icon = "✅" if pnl > 0 else "❌" if pnl < 0 else "⚪"
        # Compact reason for multi-list
        if entry and exit_p:
            pct = ((exit_p - entry) / entry * 100)
            if side == "short":
                pct = -pct
            if pct <= -2.5:
                tag = " 🛡SL"
            elif pct >= 1.5:
                tag = " ⚡trail"
            elif -1.0 <= pct < 0.5:
                tag = " 🔒BE"
            else:
                tag = ""
        else:
            tag = ""
        lines.append(f"   {icon} {_h(sym):<10} {_h(side):>5}  {fmt_money(pnl)}{tag}")
    return "\n".join(lines)


def portfolio_msg(
    wallet: dict[str, Any], positions: list[dict[str, Any]],
    realized_today: dict[str, Any], realized_all: dict[str, Any],
    leverage: int, level: str,
) -> str:
    """One-screen account snapshot: equity, P/L, capital, positions, best/worst."""
    if wallet.get("error"):
        return f"📂 <b>Portfolio</b>\n⚠️ <i>{_h(wallet['error'])}</i>"

    equity = wallet.get("totalEquity", 0)
    head = f"📂 <b>Portfolio</b>  ·  {_LEVEL_EMOJI.get(level, '⚖️')} {_h(level)}"
    lines = [head, ""]

    # Equity + combined P/L
    unrealized = sum(float(p.get("unrealizedPnl") or 0) for p in positions)
    realized_today_pnl = realized_today.get("total_pnl", 0)
    session_pnl = realized_today_pnl + unrealized
    session_emoji = "📈" if session_pnl >= 0 else "📉"
    pct = (session_pnl / equity * 100) if equity > 0 else 0

    lines.append(f"💰 <b>{fmt_money(equity)}</b>  <i>equity</i>")
    lines.append(f"{session_emoji} <b>{fmt_money(session_pnl)}</b>  <i>session ({pct:+.2f}%)</i>")
    if positions:
        lines.append(f"   ├ realized   {fmt_money(realized_today_pnl)}  <i>{realized_today.get('total', 0)} closed</i>")
        lines.append(f"   └ unrealized {fmt_money(unrealized)}  <i>{len(positions)} open</i>")
    else:
        lines.append(f"   <i>{realized_today.get('total', 0)} closed today</i>")

    # Capital
    if positions and leverage > 0:
        notional_total = sum(float(p.get("contracts") or 0) * float(p.get("entryPrice") or p.get("markPrice") or 0) for p in positions)
        margin_used = notional_total / leverage
        margin_pct = (margin_used / equity * 100) if equity > 0 else 0
        free = max(0, equity - margin_used)
        lines.append("")
        lines.append("<b>📊 Capital</b>")
        lines.append(f"   ├ margin used   {fmt_money(margin_used)}  <i>{margin_pct:.1f}%</i>")
        lines.append(f"   └ free          {fmt_money(free)}")

    # Positions with direction breakdown
    if positions:
        long_notional = sum(
            float(p.get("contracts") or 0) * float(p.get("entryPrice") or p.get("markPrice") or 0)
            for p in positions if p.get("side") == "long"
        )
        short_notional = sum(
            float(p.get("contracts") or 0) * float(p.get("entryPrice") or p.get("markPrice") or 0)
            for p in positions if p.get("side") == "short"
        )
        lines.append("")
        head_pos = f"<b>📍 {len(positions)} positions</b>  <i>"
        if long_notional > 0:
            head_pos += f"long {fmt_money(long_notional)}"
        if long_notional > 0 and short_notional > 0:
            head_pos += " · "
        if short_notional > 0:
            head_pos += f"short {fmt_money(short_notional)}"
        head_pos += "</i>"
        lines.append(head_pos)
        # sorted: biggest winner first
        sorted_positions = sorted(
            positions,
            key=lambda p: -float(p.get("unrealizedPnl") or 0),
        )
        for p in sorted_positions:
            lines.append(f"   {_position_line(p)}")
    else:
        lines.append("")
        lines.append("<b>📍 Positions</b>  <i>none open</i>")

    # All-time realized
    if realized_all.get("total", 0) > 0:
        lines.append("")
        wr = realized_all.get("wr", 0)
        net = realized_all.get("total_pnl", 0)
        emoji = "📈" if net >= 0 else "📉"
        lines.append(
            f"<b>🗓 Since reset</b>  "
            f"{realized_all['wins']}W / {realized_all['losses']}L  ·  "
            f"{_wr_emoji(wr, realized_all['total'])} {wr:.1f}%  ·  "
            f"{emoji} {fmt_money(net)}"
        )

    return "\n".join(lines)


def _position_line(p: dict[str, Any], be_locked: bool = False, age_min: float | None = None,
                   trailing_active: bool = False) -> str:
    side = p.get("side", "?")
    side_emoji = "🟢" if side == "long" else "🔴" if side == "short" else "⚪"
    base = (p.get("symbol") or "").split("/")[0] or "?"
    mark = p.get("markPrice")
    pnl = p.get("unrealizedPnl")
    entry = p.get("entryPrice") or 0
    pnl_pct = 0.0
    if entry and mark:
        pnl_pct = ((float(mark) - float(entry)) / float(entry)) * 100
        if side == "short":
            pnl_pct = -pnl_pct

    if pnl is not None:
        pnl_emoji = "📈" if pnl >= 0 else "📉"
        pnl_s = f"  {pnl_emoji} <b>{fmt_money(pnl)}</b>  <i>({pnl_pct:+.2f}%)</i>"
    else:
        pnl_s = ""

    # Status badges
    badges = []
    if trailing_active:
        badges.append("⚡trail")
    elif be_locked:
        badges.append("🔒BE")
    if age_min is not None:
        if age_min >= 60:
            badges.append(f"⏱{age_min/60:.1f}h")
        else:
            badges.append(f"⏱{age_min:.0f}m")
    badge_s = "  " + "  ".join(badges) if badges else ""

    return f"{side_emoji} <b>{_h(base)}</b> {_h(side)}{pnl_s}{badge_s}"


def status_msg(
    symbols: list[str], mode: str, leverage: int,
    demo: bool, dry_run: bool, level: str,
    wallet: dict[str, Any], positions: list[dict[str, Any]],
) -> str:
    mode_label = mode + (f" {leverage}×" if mode != "spot" and leverage > 1 else "")
    parts = [f"<b>{len(symbols)}</b> symbols", mode_label, f"{_LEVEL_EMOJI.get(level, '⚖️')} {_h(level)}"]
    if not demo:
        parts.append("🚨 LIVE")
    if not dry_run and not demo:
        parts.append("🚨 REAL ORDERS")

    lines = [f"🟢 <b>ONX</b>  ·  {'  ·  '.join(parts)}", ""]

    if wallet.get("error"):
        lines.append(f"⚠️ <i>{_h(wallet['error'])}</i>")
    else:
        lines.append(f"💰 <b>{fmt_money(wallet['totalEquity'])}</b>  <i>equity</i>")
        if wallet.get("coins"):
            lines.append("")
            lines.append("<b>🪙 Holdings</b>")
            for c in wallet.get("coins", []):
                emoji = _coin_emoji(c["coin"])
                qty = _trim_qty(c["wallet"])
                usd = fmt_money(c["usd_value"])
                lines.append(f"   {emoji} <b>{_h(c['coin'])}</b> {qty}  <i>{usd}</i>")

    lines.append("")
    if positions:
        lines.append(f"<b>📊 {len(positions)} position{'s' if len(positions) != 1 else ''}</b>")
        for p in positions:
            lines.append(f"   {_position_line(p)}")
    else:
        lines.append("<b>📊 Positions</b>  <i>none open</i>")

    return "\n".join(lines)


def positions_msg(positions: list[dict[str, Any]]) -> str:
    if not positions:
        return "📊 <b>Positions</b>  <i>none open</i>"

    # Load BE-lock + age data from local tracker
    be_data, age_data, trail_data = {}, {}, {}
    try:
        import json as _json
        from datetime import datetime as _dt, timezone as _tz, timedelta as _td
        from pathlib import Path as _Path
        from config.settings import settings as _settings
        wib = _tz(_td(hours=7))
        path = _Path(__file__).resolve().parent.parent / "data" / "positions.json"
        if path.exists():
            tracker = _json.loads(path.read_text())
            now_ms = _dt.now(wib).timestamp() * 1000
            for sym, info in tracker.items():
                base = sym.split("/")[0]
                be_data[base] = info.get("be_locked", False)
                age_data[base] = (now_ms - info.get("ts_ms", now_ms)) / 60000
        # Trailing-active heuristic: pnl_pct >= trailing_activate
        trailing_thresh = float(_settings.trailing_activate_pct or 1.5)
        for p in positions:
            base = (p.get("symbol") or "").split("/")[0]
            entry = float(p.get("entryPrice") or 0)
            mark = float(p.get("markPrice") or 0)
            if entry and mark:
                pct = (mark - entry) / entry * 100
                if p.get("side") == "short":
                    pct = -pct
                trail_data[base] = pct >= trailing_thresh
    except Exception:
        pass

    # Sort by pnl% desc (best first)
    def _pnl_pct(p):
        e = float(p.get("entryPrice") or 0)
        m = float(p.get("markPrice") or 0)
        if not e or not m:
            return 0
        pct = (m - e) / e * 100
        return -pct if p.get("side") == "short" else pct
    sorted_pos = sorted(positions, key=lambda p: -_pnl_pct(p))

    total_unr = sum(float(p.get("unrealizedPnl") or 0) for p in positions)
    total_emoji = "📈" if total_unr >= 0 else "📉"
    lines = [
        f"📊 <b>{len(positions)} open</b>  ·  {total_emoji} <b>{fmt_money(total_unr)}</b> total unr",
        "",
    ]
    for p in sorted_pos:
        base = (p.get("symbol") or "").split("/")[0]
        lines.append(_position_line(
            p, be_locked=be_data.get(base, False),
            age_min=age_data.get(base), trailing_active=trail_data.get(base, False),
        ))
    return "\n".join(lines)


def log_msg(decisions: list[dict[str, Any]]) -> str:
    if not decisions:
        return "🗒 <b>Recent decisions</b>  <i>none yet</i>"
    lines = ["🗒 <b>Recent decisions</b>", ""]
    for d in decisions:
        time_s = fmt_time(d.get("timestamp", ""))
        action = d.get("action", "?")
        action_emoji = _ACTION_EMOJI.get(action, "⚪")
        sym = d.get("symbol", "")
        base = sym.split("/")[0] if sym else ""
        reason = d.get("reason", "")
        line = (
            f"<i>{_h(time_s)}</i>  {action_emoji} <b>{_h(action)}</b> {_h(base)}"
        )
        if reason:
            line += f"  <i>{_h(reason[:80])}</i>"
        lines.append(line)
    return "\n".join(lines)


def lessons_msg(lessons: list[dict[str, Any]]) -> str:
    if not lessons:
        return "📚 <b>Lessons</b>  <i>none yet</i>"
    lines = ["📚 <b>Lessons</b>", ""]
    for l in lessons:
        ts = fmt_time(l.get("timestamp", ""))
        summary = l.get("summary", "")
        emoji = "✅" if "win:" in summary or "+" in summary else "❌" if "loss:" in summary or "-" in summary else "•"
        lines.append(f"<i>{_h(ts)}</i>  {emoji} {_h(summary)}")
    return "\n".join(lines)


_LEVEL_EMOJI = {"scout": "🦅", "smart": "⚖️", "safe": "🛡️"}


def _level_emoji(level: str) -> str:
    return _LEVEL_EMOJI.get(level, "⚖️")


def monitor_msg(stats: dict[str, Any], level: str) -> str:
    head = f"📈 <b>Monitor</b>  ·  {_level_emoji(level)} {_h(level)}"
    lines = [head, ""]
    if stats["total"] == 0:
        lines.append("<i>no closed trades yet</i>")
    else:
        wr = stats["wr"]
        pnl_emoji = "📈" if stats["total_pnl"] >= 0 else "📉"
        lines.append(
            f"<b>{stats['wins']}W / {stats['losses']}L</b>  ·  "
            f"{_wr_emoji(wr, stats['total'])} {wr:.1f}%  ·  "
            f"{pnl_emoji} <b>{fmt_money(stats['total_pnl'])}</b>"
        )
        bw = _best_worst_lines(stats)
        if bw:
            lines.append("")
            lines.extend(bw)

    lines.append("")
    lines.append("<i>auto-switch (≥20 trades):</i>")
    lines.append("<i>   smart → safe  at WR &lt; 50%</i>")
    lines.append("<i>   smart → scout at WR ≥ 70%</i>")
    lines.append("<i>   safe → smart  at WR ≥ 60%</i>")
    lines.append("<i>   scout → smart at WR &lt; 60%</i>")
    return "\n".join(lines)


def strategy_switch_msg(old: str, new: str, wr: float, total: int) -> str:
    arrow = "🔻" if new == "safe" else "🔺" if new == "scout" else "🔁"
    return (
        f"{arrow} <b>Strategy switched</b>\n"
        f"   {_level_emoji(old)} {_h(old)} → {_level_emoji(new)} <b>{_h(new)}</b>\n"
        f"   <i>WR {wr:.1f}% over last {total} trades</i>"
    )


def _wr_emoji(wr: float, total: int) -> str:
    if total == 0:
        return "⚪"
    return "🟢" if wr >= 60 else "🟡" if wr >= 50 else "🔴"


def _pnl_arrow(net: float) -> str:
    return "📈" if net >= 0 else "📉"


def stats_msg(s: dict[str, Any], level: str | None = None) -> str:
    def period_line(label: str, w: dict[str, Any]) -> str:
        if w["total"] == 0:
            return f"{label}  <i>—</i>"
        return (
            f"{label}  <b>{w['wins']}W / {w['losses']}L</b>  ·  "
            f"{_wr_emoji(w['wr'], w['total'])} {w['wr']:.1f}%  ·  "
            f"{_pnl_arrow(w['net'])} {fmt_money(w['net'])}"
        )

    head = "📊 <b>Stats</b>"
    if level:
        head += f"  ·  {_LEVEL_EMOJI.get(level, '⚖️')} {_h(level)}"
    lines = [head, ""]
    lines.append(period_line("📅 today    ", s["today"]))
    lines.append(period_line("📆 7d       ", s["week"]))
    lines.append(period_line("🗓 all-time ", s["all"]))

    if s["all"]["total"] > 0:
        pf = s["profit_factor"]
        pf_str = "∞" if pf == float("inf") else f"{pf:.2f}"
        pf_emoji = "🟢" if pf >= 1.5 else "🟡" if pf >= 1.0 else "🔴"
        lines.append("")
        lines.append(
            f"<b>⚡ Per trade</b>  ·  "
            f"📈 {fmt_money(s['avg_win'])}  ·  "
            f"📉 {fmt_money(s['avg_loss'])}  ·  "
            f"🎯 PF {pf_emoji} {pf_str}"
        )

        st = s["streaks"]
        kind_emoji = {"win": "🔥", "loss": "🥶", "none": "⏸"}.get(st["current_kind"], "⏸")
        kind_label = st["current_kind"]
        if st["current"] != 1:
            kind_label += "s"
        cur = (
            f"{kind_emoji} {st['current']} {kind_label}"
            if st["current"] else "⏸ —"
        )
        lines.append(
            f"<b>🏅 Streaks</b>  ·  "
            f"current {cur}  ·  "
            f"🏆 {st['best_win']}W  ·  "
            f"💀 {st['worst_loss']}L"
        )

    return "\n".join(lines)


def _best_worst_lines(stats: dict[str, Any]) -> list[str]:
    """Show best only when there are wins; worst only when there are losses.
    Avoids the 'best == worst' display when there's a single trade."""
    out = []
    if stats.get("wins", 0) > 0 and stats.get("best"):
        b = stats["best"]
        out.append(f"   ↗ best   {fmt_money(b['pnl'])}  <i>{_h(b['label'])}</i>")
    if stats.get("losses", 0) > 0 and stats.get("worst"):
        w = stats["worst"]
        out.append(f"   ↘ worst  {fmt_money(w['pnl'])}  <i>{_h(w['label'])}</i>")
    return out


def today_msg(stats: dict[str, Any], level: str | None = None) -> str:
    head = "📅 <b>Today</b>"
    if level:
        head += f"  ·  {_LEVEL_EMOJI.get(level, '⚖️')} {_h(level)}"
    if stats["total"] == 0:
        return f"{head}\n<i>no closed trades today</i>"
    wr = stats["wr"]
    pnl_emoji = "📈" if stats["total_pnl"] >= 0 else "📉"
    lines = [
        head,
        "",
        f"<b>{stats['wins']}W / {stats['losses']}L</b>  ·  "
        f"{_wr_emoji(wr, stats['total'])} {wr:.1f}%  ·  "
        f"{pnl_emoji} <b>{fmt_money(stats['total_pnl'])}</b>",
    ]
    bw = _best_worst_lines(stats)
    if bw:
        lines.append("")
        lines.extend(bw)
    return "\n".join(lines)


def heatmap_msg(rows: list[dict[str, Any]]) -> str:
    """Compact grid: action emoji, base, RSI, MACD, trend, vol per row."""
    lines = [f"🔥 <b>Heatmap</b>  ·  {len(rows)} symbols", ""]
    for r in rows:
        if "error" in r:
            lines.append(f"⚠️ <b>{_h(r['base'])}</b>  <i>{_h(r['error'])}</i>")
            continue
        m = r["metrics"]
        action = r.get("action", "SKIP")
        action_emoji = _ACTION_EMOJI.get(action, "⚪")
        trend_emoji = _TREND_EMOJI.get(m.get("trend", "flat"), "→")
        vol = m.get("volume_ratio", 0.0)
        lines.append(
            f"{action_emoji} <b>{_h(r['base'])}</b>  RSI {m['rsi']:>5.1f}  "
            f"{trend_emoji}{m.get('trend','?'):<4}  MACD {m['macd_state']:<8}  vol {vol:.1f}×"
        )
    body = "\n".join(lines)
    if len(body) > 3800:
        body = body[:3800] + "\n<i>… truncated</i>"
    return body


def scan_msg(symbol: str, metrics: dict[str, Any], decision: dict[str, str], level: str) -> str:
    base = symbol.split("/")[0]
    rsi = metrics["rsi"]
    bb = metrics["bb_position"]
    trend = metrics.get("trend", "flat")
    trend_emoji = _TREND_EMOJI.get(trend, "→")
    vol = metrics.get("volume_ratio", 0.0)
    action_emoji = _ACTION_EMOJI.get(decision["action"], "⚪")
    return (
        f"🔍 <b>Scan</b>  {_coin_emoji(base)} <b>{_h(base)}</b>  @ {fmt_money(metrics['price'])}\n"
        f"\n"
        f"   📊 RSI {rsi:.2f}  <i>({_rsi_hint(rsi)})</i>\n"
        f"   📈 MACD {_h(metrics['macd_state'])}\n"
        f"   📍 BB {bb:.2f}  <i>({_bb_hint(bb)})</i>\n"
        f"   {trend_emoji} trend {_h(trend)}\n"
        f"   🔊 vol {vol:.2f}×\n"
        f"\n"
        f"{action_emoji} <b>{_h(decision['action'])}</b>  ·  <i>{_h(decision['confidence'])} · level {_h(level)}</i>\n"
        f"💡 <i>{_h(decision['reason'])}</i>"
    )


def why_msg(symbol: str, decision: dict[str, Any] | None) -> str:
    base = symbol.split("/")[0]
    if not decision:
        return f"🔍 <b>{_h(base)}</b>\n   <i>no decisions logged for this symbol yet</i>"
    action = decision.get("action", "?")
    action_emoji = _ACTION_EMOJI.get(action, "⚪")
    ts = fmt_time(decision.get("timestamp", ""))
    reason = decision.get("reason", "")
    actor = decision.get("actor", "?").replace("_agent", "")
    m = decision.get("metrics") or {}
    detail_lines = []
    if m.get("rsi") is not None:
        detail_lines.append(f"RSI {m['rsi']:.2f}")
    if m.get("macd_state"):
        detail_lines.append(f"MACD {m['macd_state']}")
    if m.get("bb_position") is not None:
        detail_lines.append(f"BB {m['bb_position']:.2f}")
    if m.get("trend"):
        detail_lines.append(f"trend {m['trend']}")
    detail = "  ·  ".join(detail_lines)
    out = [
        f"🔍 <b>{_h(base)}</b>  {action_emoji} <b>{_h(action)}</b>",
        f"<i>{_h(ts)} · {_h(actor)}</i>",
    ]
    if detail:
        out.append(f"   {_h(detail)}")
    if reason:
        out.append(f"   <i>{_h(reason)}</i>")
    return "\n".join(out)


def _strip_quote(symbol: str) -> str:
    """Bybit closed-pnl returns 'SOLUSDT' style — strip the quote suffix."""
    for suf in ("USDT", "USDC"):
        if symbol.endswith(suf):
            return symbol[: -len(suf)]
    return symbol


def history_msg(rows: list[dict[str, Any]], n: int = 10) -> str:
    if not rows:
        return "🗒 <b>History</b>\n   <i>no closed trades on Bybit</i>"

    recent = rows[:n]
    lines = [f"🗒 <b>History</b>  ·  last {len(recent)} trades", ""]
    for r in recent:
        base = _strip_quote(r["symbol"])
        side = r["side"]
        side_emoji = "🟢" if side == "long" else "🔴"
        pnl = r["pnl"]
        verdict = "✅" if pnl > 0 else "❌" if pnl < 0 else "⚪"
        entry, exit_p = r["entry"], r["exit"]
        notional = entry * r["qty"]
        pct = (pnl / notional * 100) if notional else 0
        ts = from_ms(r["ts_ms"]).strftime("%m-%d %H:%M")
        lines.append(
            f"{verdict} <b>{fmt_money(pnl)}</b>  "
            f"{side_emoji} {_h(base)} {_h(side)} {fmt_qty(r['qty'])}  "
            f"<i>({pct:+.2f}%)</i>"
        )
        lines.append(f"   <i>{_h(ts)}  ·  {fmt_money(entry)} → {fmt_money(exit_p)}</i>")
        lines.append("")

    total = len(rows)
    wins = sum(1 for r in rows if r["pnl"] > 0)
    losses = sum(1 for r in rows if r["pnl"] < 0)
    net = sum(r["pnl"] for r in rows)
    wr = (wins / (wins + losses) * 100) if (wins + losses) else 0
    pnl_emoji = "📈" if net >= 0 else "📉"
    lines.append(
        f"<b>{total}</b> trades  ·  ✅ {wins}  ·  ❌ {losses}  ·  WR {wr:.1f}%"
    )
    lines.append(f"{pnl_emoji} <b>{fmt_money(net)}</b> net pnl")

    body = "\n".join(lines)
    if len(body) > 3800:
        body = body[:3800] + "\n<i>… truncated</i>"
    return body


def backtest_msg(level: str, candles: int, rows: list[dict[str, Any]], single_symbol: bool) -> str:
    if not rows or all(r["trades"] == 0 for r in rows):
        return (
            f"🔬 <b>Backtest</b>  ·  {_LEVEL_EMOJI.get(level, '⚖️')} {_h(level)}  ·  "
            f"{candles} candles\n<i>no trades fired</i>"
        )

    total_trades = sum(r["trades"] for r in rows)
    wins = sum(r["wins"] for r in rows)
    losses = sum(r["losses"] for r in rows)
    decided = wins + losses
    wr = (wins / decided * 100) if decided else 0
    net = sum(r["net_pnl"] for r in rows)
    sum_w = sum(r["avg_win"] * r["wins"] for r in rows)
    sum_l = sum(abs(r["avg_loss"]) * r["losses"] for r in rows)
    pf = (sum_w / sum_l) if sum_l else (float("inf") if sum_w else 0)
    pf_s = "∞" if pf == float("inf") else f"{pf:.2f}"
    pf_emoji = "🟢" if pf >= 1.5 else "🟡" if pf >= 1.0 else "🔴"
    max_dd = max((r["max_dd"] for r in rows), default=0)
    pnl_emoji = "📈" if net >= 0 else "📉"

    n_syms_str = "1 sym" if single_symbol else f"{len(rows)} syms"
    lines = [
        f"🔬 <b>Backtest</b>  ·  {_LEVEL_EMOJI.get(level, '⚖️')} {_h(level)}  ·  "
        f"{candles} candles  ·  {n_syms_str}",
        "",
        f"📊 <b>{total_trades}</b> trades  ·  {wins}W / {losses}L  ·  "
        f"{_wr_emoji(wr, decided)} <b>{wr:.1f}%</b>",
        f"{pnl_emoji} <b>{fmt_money(net)}</b> net  ·  🎯 PF {pf_emoji} {pf_s}  ·  "
        f"↘ DD {fmt_money(max_dd)}",
    ]

    if not single_symbol:
        active = [r for r in rows if r["trades"] > 0]
        winners = sorted([r for r in active if r["net_pnl"] > 0], key=lambda r: -r["net_pnl"])[:5]
        losers = sorted([r for r in active if r["net_pnl"] < 0], key=lambda r: r["net_pnl"])[:5]
        if winners:
            lines.append("")
            lines.append("<b>🏆 winners</b>")
            for r in winners:
                base = r["symbol"].split("/")[0]
                lines.append(
                    f"   {_h(base)}  {r['wr']:.0f}%  {fmt_money(r['net_pnl'])}  <i>({r['trades']}t)</i>"
                )
        if losers:
            lines.append("")
            lines.append("<b>💀 losers</b>")
            for r in losers:
                base = r["symbol"].split("/")[0]
                lines.append(
                    f"   {_h(base)}  {r['wr']:.0f}%  {fmt_money(r['net_pnl'])}  <i>({r['trades']}t)</i>"
                )

    body = "\n".join(lines)
    if len(body) > 3800:
        body = body[:3800] + "\n<i>… truncated</i>"
    return body


def halt_msg(closed: int, total: int) -> str:
    return (
        f"🛑 <b>HALT</b>\n"
        f"   {closed}/{total} positions closed\n"
        f"   <i>autonomous trading paused — /resume to re-enable</i>"
    )


def actions_msg(filled: list[dict[str, Any]], skipped: list[dict[str, Any]]) -> str | None:
    """Compact post-scan summary of orders placed and symbols skipped. None if both empty."""
    if not filled and not skipped:
        return None
    lines = ["🔄 <b>Orders</b>"]
    for f in filled:
        action_emoji = _ACTION_EMOJI.get(f["action"], "⚪")
        tail = "✓ filled" if not f.get("dry_run") else "⚙️ dry_run"
        lines.append(
            f"   {action_emoji} <b>{_h(f['action'])}</b>  {_h(f['base'])}  "
            f"{fmt_qty(f['qty'])}  ·  {tail}"
        )
    for s in skipped:
        lines.append(
            f"   ⚠️ <b>{_h(s['base'])}</b> skipped  ·  <i>{_h(s['reason'])}</i>"
        )
    return "\n".join(lines)
