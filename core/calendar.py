"""Render a clean light-theme calendar heatmap as PNG for Telegram."""
from __future__ import annotations

import calendar
import io
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from core.timez import LOCAL_TZ, from_ms, now_local


# ── Fonts ──────────────────────────────────────────────────────────
_FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
_FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    try:
        return ImageFont.truetype(_FONT_BOLD if bold else _FONT_PATH, size)
    except OSError:
        return ImageFont.load_default()


# ── Color tokens (dark theme — teal/maroon style) ─────────────────
BG = (18, 22, 30)               # deep navy-black
CARD_BG = (28, 34, 46)          # week summary card
EMPTY = (30, 36, 48)            # day cell with no trades
EMPTY_BORDER = (48, 56, 72)     # subtle outline on empty cells
TEXT = (240, 242, 248)          # primary — bright white
TEXT_MUTED = (170, 178, 192)    # secondary
TEXT_DIM = (105, 115, 135)      # tertiary / very dim
ACCENT = (150, 162, 185)        # today indicator — muted slate
ACCENT_FILL = (50, 58, 78)      # subtle slate tint for today's empty cell
ACCENT_BADGE_TEXT = (18, 22, 30)  # dark text for the TODAY pill
DIVIDER = (48, 56, 72)          # divider lines
BRAND = (130, 162, 245)         # ONX brand accent

# Discrete heatmap — teal greens / muted maroons (like the reference)
GREEN_BG = [
    (22, 52, 48),     # L1 — dark teal hint
    (26, 68, 58),     # L2 — teal
    (30, 88, 72),     # L3 — rich teal
    (34, 110, 85),    # L4 — deep teal-green
]
GREEN_TEXT_ON = [
    (90, 210, 160),   # bright mint on all levels
    (95, 220, 165),
    (100, 230, 170),
    (110, 240, 178),
]
RED_BG = [
    (52, 28, 36),     # L1 — dark wine
    (68, 32, 42),     # L2 — maroon
    (88, 36, 48),     # L3 — deeper
    (108, 40, 55),    # L4 — rich maroon
]
RED_TEXT_ON = [
    (240, 130, 145),  # salmon pink on all levels
    (245, 140, 152),
    (250, 150, 160),
    (255, 165, 172),
]
GREEN_HEADER = (80, 220, 155)   # header total — bright mint
RED_HEADER = (245, 120, 140)    # header total — bright salmon

# ── Layout ─────────────────────────────────────────────────────────
CELL_W = 122
CELL_H = 96
CELL_GAP = 6
WEEK_W = 110
WEEK_GAP = 16
HEADER_H = 92
DAY_HDR_H = 28
FOOTER_H = 46
PAD = 20
CORNER_R = 9


def _level(pnl: float, max_abs: float) -> int:
    """Map abs(pnl) / max_abs → 0..3 intensity bucket."""
    if max_abs <= 0:
        return 0
    r = abs(pnl) / max_abs
    if r >= 0.66:
        return 3
    if r >= 0.33:
        return 2
    if r >= 0.10:
        return 1
    return 0


def _cell_palette(pnl: float, max_abs: float) -> tuple[tuple, tuple]:
    """Return (cell_bg, text_color) for a day cell."""
    if pnl == 0:
        return EMPTY, TEXT_MUTED
    lvl = _level(pnl, max_abs)
    if pnl > 0:
        return GREEN_BG[lvl], GREEN_TEXT_ON[lvl]
    return RED_BG[lvl], RED_TEXT_ON[lvl]


def _rounded_rect(draw: ImageDraw.Draw, xy: tuple, fill: tuple, r: int = CORNER_R):
    draw.rounded_rectangle(xy, radius=r, fill=fill)


def _center_text(draw: ImageDraw.Draw, text: str, font: ImageFont.FreeTypeFont,
                 x: int, y: int, w: int, fill: tuple):
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = bbox[2] - bbox[0]
    draw.text((x + (w - tw) // 2, y), text, font=font, fill=fill)


def _fmt_money(n: float) -> str:
    return f"${n:+,.2f}" if abs(n) < 1000 else f"${n:+,.0f}"


# ── Public API ─────────────────────────────────────────────────────

def build_daily_data(
    closed_pnl: list[dict[str, Any]], year: int, month: int,
    start_ts_ms: int = 0,
) -> dict[int, dict]:
    """Group Bybit closed-PnL rows into per-day stats.

    Each row: {"ts_ms": int, "pnl": float, "symbol": str, ...}
    Pass start_ts_ms to anchor the count — rows before that timestamp are skipped.
    Returns {day: {"pnl": float, "positions": int, "wins": int, "total": int, "wr": float}}
    """
    days: dict[int, dict] = defaultdict(lambda: {"pnl": 0.0, "wins": 0, "total": 0})
    for row in closed_pnl:
        ts = row.get("ts_ms") or 0
        if not ts:
            continue
        if start_ts_ms and ts < start_ts_ms:
            continue
        dt = from_ms(ts)
        if dt.year != year or dt.month != month:
            continue
        d = dt.day
        pnl = float(row.get("pnl") or 0)
        days[d]["pnl"] += pnl
        days[d]["total"] += 1
        if pnl > 0:
            days[d]["wins"] += 1

    out = {}
    for d, v in days.items():
        wr = (v["wins"] / v["total"] * 100) if v["total"] else 0
        out[d] = {"pnl": v["pnl"], "positions": v["total"], "wr": wr}
    return out


def render_calendar(year: int, month: int, daily_data: dict[int, dict]) -> bytes:
    """Render calendar heatmap → PNG bytes.

    daily_data: {day_int: {"pnl": float, "positions": int, "wr": float}}
    """
    cal = calendar.Calendar(firstweekday=6)  # Sunday first
    weeks = cal.monthdayscalendar(year, month)
    n_weeks = len(weeks)

    img_w = PAD * 2 + 7 * CELL_W + 6 * CELL_GAP + WEEK_GAP + WEEK_W
    img_h = (
        PAD * 2 + HEADER_H + DAY_HDR_H
        + n_weeks * (CELL_H + CELL_GAP) - CELL_GAP + FOOTER_H
    )
    img = Image.new("RGB", (img_w, img_h), BG)
    draw = ImageDraw.Draw(img)

    f_title = _font(30, bold=True)
    f_total = _font(30, bold=True)
    f_brand = _font(13, bold=True)
    f_subtitle = _font(13)
    f_day_hdr = _font(11, bold=True)
    f_day_num = _font(13, bold=True)
    f_day_num_today = _font(14, bold=True)
    f_pnl = _font(18, bold=True)
    f_pnl_small = _font(15, bold=True)
    f_detail = _font(10)
    f_today_badge = _font(8, bold=True)
    f_footer = _font(11)
    f_watermark = _font(10, bold=True)
    f_week_label = _font(10, bold=True)
    f_week_pnl = _font(15, bold=True)

    # Today indicator (only if rendering current month)
    today = now_local()
    today_day = today.day if (year, month) == (today.year, today.month) else None

    # Aggregates
    total_pnl = sum(v["pnl"] for v in daily_data.values())
    total_positions = sum(v["positions"] for v in daily_data.values())
    total_days = len(daily_data)
    max_abs_pnl = max((abs(v["pnl"]) for v in daily_data.values()), default=0.0)

    best_day = max(daily_data.items(), key=lambda kv: kv[1]["pnl"], default=None)
    worst_day = min(daily_data.items(), key=lambda kv: kv[1]["pnl"], default=None)
    total_wins = sum(round(v["wr"] * v["positions"] / 100) for v in daily_data.values())
    overall_wr = (total_wins / total_positions * 100) if total_positions else 0.0

    # ── Header ─────────────────────────────────────────────────────
    # Brand line on top — "ONX · Orion Nexus"
    brand_text = "ONX · Orion Nexus"
    draw.text((PAD, PAD), brand_text, font=f_brand, fill=BRAND)

    # Month name (big)
    month_label = f"{calendar.month_name[month]} {year}"
    draw.text((PAD, PAD + 22), month_label, font=f_title, fill=TEXT)
    sub_left = (
        f"{total_days} active days · {total_positions} trades · {overall_wr:.0f}% WR"
        if total_positions else "no trades yet this month"
    )
    draw.text((PAD, PAD + 62), sub_left, font=f_subtitle, fill=TEXT_MUTED)

    # Total PnL right-aligned, large — vertically aligned with month name
    if total_pnl > 0:
        total_clr = GREEN_HEADER
    elif total_pnl < 0:
        total_clr = RED_HEADER
    else:
        total_clr = TEXT_MUTED
    total_str = _fmt_money(total_pnl)
    tb = draw.textbbox((0, 0), total_str, font=f_total)
    draw.text((img_w - PAD - (tb[2] - tb[0]), PAD + 22), total_str, font=f_total, fill=total_clr)
    sub_right_label = "month to date"
    sb = draw.textbbox((0, 0), sub_right_label, font=f_subtitle)
    draw.text(
        (img_w - PAD - (sb[2] - sb[0]), PAD + 62),
        sub_right_label, font=f_subtitle, fill=TEXT_DIM,
    )

    # Header divider — slightly more visible
    div_y = PAD + HEADER_H - 4
    draw.line([(PAD, div_y), (img_w - PAD, div_y)], fill=DIVIDER, width=2)

    # ── Day-of-week headers ────────────────────────────────────────
    day_names = ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"]
    y0 = PAD + HEADER_H
    for col, name in enumerate(day_names):
        x = PAD + col * (CELL_W + CELL_GAP)
        _center_text(draw, name, f_day_hdr, x, y0 + 4, CELL_W, TEXT_DIM)
    week_x = PAD + 7 * (CELL_W + CELL_GAP) - CELL_GAP + WEEK_GAP
    _center_text(draw, "WEEK", f_day_hdr, week_x, y0 + 4, WEEK_W, TEXT_DIM)

    # ── Calendar grid ──────────────────────────────────────────────
    y_start = y0 + DAY_HDR_H

    for wi, week in enumerate(weeks):
        wy = y_start + wi * (CELL_H + CELL_GAP)
        week_pnl = 0.0
        week_positions = 0
        week_active = 0
        for col, day in enumerate(week):
            cx = PAD + col * (CELL_W + CELL_GAP)
            if day == 0:
                continue  # blank days outside the month — skip entirely

            data = daily_data.get(day)
            pnl = data["pnl"] if data else 0
            cell_bg, text_clr = _cell_palette(pnl, max_abs_pnl)
            # Today's empty cell gets a soft blue tint to stand out more
            if day == today_day and not data:
                cell_bg = ACCENT_FILL
            _rounded_rect(draw, (cx, wy, cx + CELL_W, wy + CELL_H), cell_bg)
            # Subtle outline on empty cells for visual rhythm on light bg
            if not data and day != today_day:
                draw.rounded_rectangle(
                    (cx, wy, cx + CELL_W, wy + CELL_H),
                    radius=CORNER_R, outline=EMPTY_BORDER, width=1,
                )
            if data:
                week_pnl += pnl
                week_positions += data["positions"]
                week_active += 1

            # Today: thick accent border
            if day == today_day:
                draw.rounded_rectangle(
                    (cx, wy, cx + CELL_W, wy + CELL_H),
                    radius=CORNER_R, outline=ACCENT, width=2,
                )

            # Day number — top-left, more readable now
            day_str = str(day)
            num_clr = ACCENT if day == today_day else (
                text_clr if data else TEXT_MUTED
            )
            num_font = f_day_num_today if day == today_day else f_day_num
            draw.text((cx + 12, wy + 9), day_str, font=num_font, fill=num_clr)

            # Today badge: small "TODAY" pill in top-right of today's cell
            if day == today_day:
                badge = "TODAY"
                bb = draw.textbbox((0, 0), badge, font=f_today_badge)
                bw = bb[2] - bb[0]
                bh = bb[3] - bb[1]
                pill_x = cx + CELL_W - bw - 14
                pill_y = wy + 8
                draw.rounded_rectangle(
                    (pill_x - 5, pill_y - 1, pill_x + bw + 5, pill_y + bh + 4),
                    radius=4, fill=ACCENT,
                )
                draw.text((pill_x, pill_y), badge, font=f_today_badge, fill=ACCENT_BADGE_TEXT)

            if data:
                pnl_str = _fmt_money(pnl)
                # Pick font size so it fits
                pb = draw.textbbox((0, 0), pnl_str, font=f_pnl)
                if pb[2] - pb[0] > CELL_W - 16:
                    font_to_use = f_pnl_small
                else:
                    font_to_use = f_pnl
                _center_text(draw, pnl_str, font_to_use, cx, wy + 38, CELL_W, text_clr)
                # Trade count + WR on bottom row
                n = data['positions']
                detail = f"{n} trade · {data['wr']:.0f}%" if n == 1 else f"{n} trades · {data['wr']:.0f}%"
                _center_text(draw, detail, f_detail, cx, wy + CELL_H - 18, CELL_W, text_clr)

        # ── Weekly summary card (right of Saturday) ────────────────
        wx = PAD + 7 * (CELL_W + CELL_GAP) - CELL_GAP + WEEK_GAP
        _rounded_rect(draw, (wx, wy, wx + WEEK_W, wy + CELL_H), CARD_BG)
        draw.rounded_rectangle(
            (wx, wy, wx + WEEK_W, wy + CELL_H),
            radius=CORNER_R, outline=EMPTY_BORDER, width=1,
        )
        non_zero = [d for d in week if d > 0]
        if not non_zero:
            label = "—"
        elif non_zero[0] == non_zero[-1]:
            label = f"{calendar.month_abbr[month]} {non_zero[0]}"
        else:
            label = f"{calendar.month_abbr[month]} {non_zero[0]}–{non_zero[-1]}"
        _center_text(draw, label, f_week_label, wx, wy + 10, WEEK_W, TEXT_MUTED)

        if week_active > 0:
            wpnl_clr = GREEN_HEADER if week_pnl > 0 else RED_HEADER if week_pnl < 0 else TEXT_MUTED
            _center_text(draw, _fmt_money(week_pnl), f_week_pnl, wx, wy + 34, WEEK_W, wpnl_clr)
            sub = f"{week_active}d · {week_positions}T"
            _center_text(draw, sub, f_detail, wx, wy + CELL_H - 18, WEEK_W, TEXT_DIM)
        else:
            _center_text(draw, "—", f_week_pnl, wx, wy + 34, WEEK_W, TEXT_DIM)

    # ── Footer: best/worst (centered) + render time (right) ───────
    fy_top = img_h - FOOTER_H + 4
    draw.line([(PAD, fy_top), (img_w - PAD, fy_top)], fill=DIVIDER, width=2)
    fy = fy_top + 14

    # Render time — far right
    now_str = now_local().strftime("%b %d · %H:%M WIB")
    tb = draw.textbbox((0, 0), now_str, font=f_footer)
    tw_now = tb[2] - tb[0]
    draw.text((img_w - PAD - tw_now, fy), now_str, font=f_footer, fill=TEXT_DIM)

    # Best/worst — centered cluster (left of render time, right of brand watermark)
    pieces = []
    if best_day and best_day[1]["pnl"] > 0:
        d, v = best_day
        pieces.append((
            f"▲  Best  {_fmt_money(v['pnl'])}  ·  {calendar.month_abbr[month]} {d}",
            GREEN_HEADER,
        ))
    if worst_day and worst_day[1]["pnl"] < 0:
        d, v = worst_day
        pieces.append((
            f"▼  Worst  {_fmt_money(v['pnl'])}  ·  {calendar.month_abbr[month]} {d}",
            RED_HEADER,
        ))

    # Watermark — bottom-left, faint brand mark
    wm = "ONX · Orion Nexus"
    draw.text((PAD, fy), wm, font=f_watermark, fill=BRAND)

    if pieces:
        # Horizontal layout: best, separator, worst — centered between watermark and timestamp
        sep = "    "
        full_text_widths = [draw.textbbox((0, 0), s, font=f_footer)[2] for s, _ in pieces]
        sep_w = draw.textbbox((0, 0), sep, font=f_footer)[2]
        total_w = sum(full_text_widths) + sep_w * (len(pieces) - 1)
        x = (img_w - total_w) // 2
        for i, (s, clr) in enumerate(pieces):
            draw.text((x, fy), s, font=f_footer, fill=clr)
            x += full_text_widths[i]
            if i < len(pieces) - 1:
                draw.text((x, fy), sep, font=f_footer, fill=TEXT_DIM)
                x += sep_w
    elif total_positions == 0:
        msg = "no closed trades yet"
        mb = draw.textbbox((0, 0), msg, font=f_footer)
        cx_mid = (img_w // 2) - (mb[2] - mb[0]) // 2
        draw.text((cx_mid, fy), msg, font=f_footer, fill=TEXT_DIM)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
