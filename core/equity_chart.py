"""Render cumulative-PnL equity curve since checkpoint as PNG."""
from __future__ import annotations

import io
from datetime import datetime, timedelta
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from core.timez import LOCAL_TZ, from_ms, now_local


# ── Theme (matches calendar dark) ─────────────────────────────────
BG = (15, 18, 26)
PLOT_BG = (24, 29, 40)
TEXT = (236, 240, 248)
TEXT_MUTED = (165, 174, 188)
TEXT_DIM = (110, 120, 140)
GRID = (44, 51, 68)
DIVIDER = (50, 58, 76)
ACCENT = (96, 165, 250)
BRAND = (130, 162, 245)

GREEN = (60, 200, 110)
GREEN_FILL = (60, 200, 110, 50)
RED = (240, 90, 110)
RED_FILL = (240, 90, 110, 50)
ZERO_LINE = (90, 100, 120)


# ── Layout ────────────────────────────────────────────────────────
W, H = 1100, 560
PAD_L = 80
PAD_R = 30
PAD_T = 100
PAD_B = 70


_FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
_FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(_FONT_BOLD if bold else _FONT_PATH, size)
    except OSError:
        return ImageFont.load_default()


def _fmt_money(n: float) -> str:
    return f"${n:+,.2f}" if abs(n) < 1000 else f"${n:+,.0f}"


def render_equity_chart(rows: list[dict[str, Any]], start_ts_ms: int) -> bytes:
    """rows: closed-pnl rows from Bybit, oldest-first or newest-first OK.
    start_ts_ms: anchor (checkpoint) — chart starts at $0 here."""
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)

    f_title = _font(26, bold=True)
    f_brand = _font(13, bold=True)
    f_subtitle = _font(13)
    f_total = _font(28, bold=True)
    f_axis = _font(11)
    f_caption = _font(11, bold=True)
    f_footer = _font(10)

    # Sort rows oldest-first for cumulative trace
    rows = sorted(rows, key=lambda r: r.get("ts_ms", 0))

    # Build cumulative series — anchor (start_ts, 0), then one point per close
    if start_ts_ms <= 0:
        start_ts_ms = rows[0]["ts_ms"] if rows else int(now_local().timestamp() * 1000)
    points: list[tuple[int, float]] = [(start_ts_ms, 0.0)]
    cum = 0.0
    for r in rows:
        cum += r.get("pnl", 0)
        points.append((r["ts_ms"], cum))
    # Add a final "now" point so the line extends to current time
    points.append((int(now_local().timestamp() * 1000), cum))

    total_pnl = cum
    n_trades = len(rows)
    wins = sum(1 for r in rows if r.get("pnl", 0) > 0)
    losses = sum(1 for r in rows if r.get("pnl", 0) < 0)
    wr = (wins / (wins + losses) * 100) if (wins + losses) else 0
    peak = max((p for _, p in points), default=0)
    trough = min((p for _, p in points), default=0)

    # ── Header ────────────────────────────────────────────────────
    draw.text((PAD_L, 18), "ONX · Orion Nexus", font=f_brand, fill=BRAND)
    draw.text((PAD_L, 38), "Equity curve", font=f_title, fill=TEXT)
    anchor_str = from_ms(start_ts_ms).strftime("%b %d %Y · %H:%M WIB")
    draw.text((PAD_L, 73), f"since {anchor_str}", font=f_subtitle, fill=TEXT_MUTED)

    total_clr = GREEN if total_pnl > 0 else RED if total_pnl < 0 else TEXT_MUTED
    total_str = _fmt_money(total_pnl)
    tb = draw.textbbox((0, 0), total_str, font=f_total)
    draw.text((W - PAD_R - (tb[2] - tb[0]), 38), total_str, font=f_total, fill=total_clr)
    sub = f"{n_trades} trades · {wr:.0f}% WR · peak {_fmt_money(peak)} · trough {_fmt_money(trough)}"
    sb = draw.textbbox((0, 0), sub, font=f_subtitle)
    draw.text((W - PAD_R - (sb[2] - sb[0]), 73), sub, font=f_subtitle, fill=TEXT_DIM)

    # ── Plot area ─────────────────────────────────────────────────
    plot_x0 = PAD_L
    plot_y0 = PAD_T + 8
    plot_x1 = W - PAD_R
    plot_y1 = H - PAD_B
    plot_w = plot_x1 - plot_x0
    plot_h = plot_y1 - plot_y0

    draw.rounded_rectangle((plot_x0, plot_y0, plot_x1, plot_y1), radius=8, fill=PLOT_BG)

    # Y-axis range — symmetric around zero with breathing room
    y_max = max(peak, 1)
    y_min = min(trough, -1)
    rng = max(y_max - y_min, 1)
    pad = rng * 0.08
    y_max += pad
    y_min -= pad

    # X-axis range
    x_min = points[0][0]
    x_max = points[-1][0]
    if x_max <= x_min:
        x_max = x_min + 60_000  # 1 minute fallback

    def to_xy(ts_ms: int, pnl: float) -> tuple[float, float]:
        x = plot_x0 + (ts_ms - x_min) / (x_max - x_min) * plot_w
        y = plot_y1 - (pnl - y_min) / (y_max - y_min) * plot_h
        return x, y

    # Y-axis grid + labels (5 ticks)
    n_ticks = 5
    for i in range(n_ticks + 1):
        v = y_min + (y_max - y_min) * i / n_ticks
        _, y = to_xy(x_min, v)
        draw.line([(plot_x0, y), (plot_x1, y)], fill=GRID, width=1)
        label = _fmt_money(v)
        lb = draw.textbbox((0, 0), label, font=f_axis)
        draw.text(
            (plot_x0 - 8 - (lb[2] - lb[0]), y - (lb[3] - lb[1]) // 2 - 2),
            label, font=f_axis, fill=TEXT_DIM,
        )

    # Zero line — thicker
    if y_min < 0 < y_max:
        _, y0 = to_xy(x_min, 0)
        draw.line([(plot_x0, y0), (plot_x1, y0)], fill=ZERO_LINE, width=2)

    # X-axis date labels — left-aligned for first, centered for middle, right-aligned for last
    x_labels = [
        (x_min, "left"),
        ((x_min + x_max) // 2, "center"),
        (x_max, "right"),
    ]
    for ts, anchor in x_labels:
        x, _ = to_xy(ts, y_min)
        label = from_ms(ts).strftime("%b %d %H:%M")
        lb = draw.textbbox((0, 0), label, font=f_axis)
        lw = lb[2] - lb[0]
        if anchor == "left":
            tx = x
        elif anchor == "right":
            tx = x - lw
        else:
            tx = x - lw // 2
        draw.text((tx, plot_y1 + 8), label, font=f_axis, fill=TEXT_DIM)

    # ── Curve ─────────────────────────────────────────────────────
    line_pts = [to_xy(ts, p) for ts, p in points]
    line_color = GREEN if total_pnl >= 0 else RED

    # Fill under curve (zero-line baseline)
    if y_min < 0 < y_max:
        _, base_y = to_xy(x_min, 0)
    else:
        base_y = plot_y1
    fill_polygon = line_pts + [(line_pts[-1][0], base_y), (line_pts[0][0], base_y)]
    fill_layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    fill_draw = ImageDraw.Draw(fill_layer)
    fill_draw.polygon(fill_polygon, fill=line_color + (40,))
    img.paste(fill_layer, (0, 0), fill_layer)
    draw = ImageDraw.Draw(img)

    # Main line — step + smooth
    if len(line_pts) >= 2:
        draw.line(line_pts, fill=line_color, width=3, joint="curve")

    # End-point dot (inset slightly so it doesn't clip at right edge)
    last_x, last_y = line_pts[-1]
    last_x = min(last_x, plot_x1 - 6)
    draw.ellipse((last_x - 5, last_y - 5, last_x + 5, last_y + 5), fill=line_color, outline=BG, width=2)

    # ── Footer ────────────────────────────────────────────────────
    draw.line([(PAD_L, H - PAD_B + 30), (W - PAD_R, H - PAD_B + 30)], fill=DIVIDER, width=1)
    foot_y = H - 20
    draw.text((PAD_L, foot_y), "ONX · Orion Nexus", font=_font(10, bold=True), fill=BRAND)
    now_str = now_local().strftime("%b %d · %H:%M WIB")
    nb = draw.textbbox((0, 0), now_str, font=f_footer)
    draw.text((W - PAD_R - (nb[2] - nb[0]), foot_y), now_str, font=f_footer, fill=TEXT_DIM)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
