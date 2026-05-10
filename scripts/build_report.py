"""Generate 180d backtest + walk-forward PDF report for the active universe.

Usage:
    python scripts/build_report.py
"""
from __future__ import annotations

import json
import logging
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from config.settings import settings
from core.backtest import simulate
from core.exchange import Exchange
from core.rules import get_level

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import cm
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle,
    PageBreak, Image,
)


logging.basicConfig(level="WARNING", format="%(levelname)s %(message)s")
log = logging.getLogger(__name__)

CACHE_DIR = ROOT / "data" / "report_cache"
CACHE_DIR.mkdir(parents=True, exist_ok=True)
OUT_DIR = ROOT / "data"
CHART_DIR = ROOT / "data" / "report_charts"
CHART_DIR.mkdir(parents=True, exist_ok=True)

LOOKBACK_DAYS = 180
TF_MINUTES = 15
CANDLES_NEEDED = LOOKBACK_DAYS * 24 * (60 // TF_MINUTES)  # 17,280


def _cache_path(symbol: str) -> Path:
    safe = symbol.replace("/", "_").replace(":", "")
    return CACHE_DIR / f"{safe}_{LOOKBACK_DAYS}d_{TF_MINUTES}m.json"


def _fetch_with_cache(ex: Exchange, symbol: str) -> list[list[float]] | None:
    cache = _cache_path(symbol)
    if cache.exists():
        try:
            data = json.loads(cache.read_text())
            if data and len(data) >= CANDLES_NEEDED * 0.9:
                return data
        except Exception:
            pass
    log.warning(f"fetch {symbol} ({CANDLES_NEEDED} candles)...")
    try:
        ohlcv = ex.fetch_ohlcv_paginated(symbol, target=CANDLES_NEEDED, timeframe=f"{TF_MINUTES}m")
        if ohlcv:
            cache.write_text(json.dumps(ohlcv))
        return ohlcv
    except Exception as e:
        log.error(f"  failed {symbol}: {e}")
        return None


def _equity_curve(trades: list, ohlcv: list[list[float]]) -> tuple[list[datetime], list[float]]:
    pts = [(0, 0.0)]
    for t in trades:
        pts.append((t.exit_ts_ms, pts[-1][1] + t.pnl))
    if len(pts) == 1 and ohlcv:
        pts.append((ohlcv[-1][0], 0.0))
    xs = [datetime.fromtimestamp(ts / 1000, timezone.utc) if ts else datetime.fromtimestamp(ohlcv[0][0] / 1000, timezone.utc) for ts, _ in pts]
    ys = [y for _, y in pts]
    return xs, ys


def _save_equity_chart(symbol: str, trades: list, ohlcv: list[list[float]], path: Path) -> None:
    xs, ys = _equity_curve(trades, ohlcv)
    fig, ax = plt.subplots(figsize=(8, 3))
    color = "#16a34a" if (ys and ys[-1] >= 0) else "#dc2626"
    ax.plot(xs, ys, color=color, linewidth=1.5)
    ax.fill_between(xs, 0, ys, color=color, alpha=0.15)
    ax.axhline(0, color="#9ca3af", linewidth=0.5, linestyle="--")
    ax.set_title(f"{symbol} — equity curve (180d, 15m, scout)", fontsize=10)
    ax.set_ylabel("Cumulative PnL ($)")
    ax.grid(True, alpha=0.3)
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(path, dpi=80)
    plt.close(fig)


def _save_aggregate_chart(per_symbol_curves: list[tuple[str, list[datetime], list[float]]], path: Path) -> None:
    if not per_symbol_curves:
        return
    all_pts: dict[int, float] = {}
    for sym, xs, ys in per_symbol_curves:
        for x, y in zip(xs, ys):
            ms = int(x.timestamp() * 1000)
            all_pts.setdefault(ms, 0.0)
    sorted_ts = sorted(all_pts.keys())

    cum_per_sym: dict[str, float] = {sym: 0.0 for sym, _, _ in per_symbol_curves}
    sym_iters = {sym: iter(zip(xs, ys)) for sym, xs, ys in per_symbol_curves}
    sym_next: dict[str, tuple] = {}
    for sym, it in sym_iters.items():
        try:
            sym_next[sym] = next(it)
        except StopIteration:
            sym_next[sym] = None

    times: list[datetime] = []
    totals: list[float] = []
    for ts in sorted_ts:
        for sym, it in sym_iters.items():
            cur = sym_next.get(sym)
            while cur is not None and int(cur[0].timestamp() * 1000) <= ts:
                cum_per_sym[sym] = cur[1]
                try:
                    cur = next(it)
                except StopIteration:
                    cur = None
            sym_next[sym] = cur
        times.append(datetime.fromtimestamp(ts / 1000, timezone.utc))
        totals.append(sum(cum_per_sym.values()))

    fig, ax = plt.subplots(figsize=(9, 4))
    color = "#16a34a" if (totals and totals[-1] >= 0) else "#dc2626"
    ax.plot(times, totals, color=color, linewidth=2)
    ax.fill_between(times, 0, totals, color=color, alpha=0.18)
    ax.axhline(0, color="#9ca3af", linewidth=0.5, linestyle="--")
    ax.set_title("Aggregate equity curve — 36 symbols, 180d, 15m, scout", fontsize=11)
    ax.set_ylabel("Cumulative PnL ($)")
    ax.grid(True, alpha=0.3)
    fig.autofmt_xdate()
    fig.tight_layout()
    fig.savefig(path, dpi=90)
    plt.close(fig)


def _walk_forward(symbol: str, ohlcv: list[list[float]], n_windows: int = 6) -> list[dict]:
    """Split ohlcv into n_windows equal chunks, run backtest on each."""
    if len(ohlcv) < 1000:
        return []
    chunk_size = len(ohlcv) // n_windows
    out = []
    for i in range(n_windows):
        start = i * chunk_size
        end = (i + 1) * chunk_size if i < n_windows - 1 else len(ohlcv)
        chunk = ohlcv[start:end]
        if len(chunk) < 200:
            continue
        try:
            res = simulate(symbol, chunk, level=get_level(), settings=settings)
            out.append({
                "window": i + 1,
                "trades": res["trades"],
                "wr": res["wr"],
                "net": res["net_pnl"],
                "pf": res["profit_factor"],
                "start_ts": chunk[0][0],
                "end_ts": chunk[-1][0],
            })
        except Exception as e:
            log.warning(f"  walk-forward {symbol} window {i+1} failed: {e}")
    return out


def _money(n: float) -> str:
    return f"${n:+,.0f}"


def _pf(n: float) -> str:
    if n == float("inf"):
        return "∞"
    return f"{n:.2f}"


def main():
    print(f"=== Building 180d report — {len(settings.symbols)} symbols ===")
    print(f"strategy level: {get_level()}")
    print(f"timeframe: {TF_MINUTES}m, lookback: {LOOKBACK_DAYS}d ({CANDLES_NEEDED} candles per symbol)")
    print()

    ex = Exchange(settings)

    # Phase 1: fetch
    print("Phase 1: fetch OHLCV (cached)")
    ohlcv_map: dict[str, list[list[float]]] = {}
    for i, sym in enumerate(settings.symbols, 1):
        ohlcv = _fetch_with_cache(ex, sym)
        if ohlcv:
            ohlcv_map[sym] = ohlcv
            print(f"  [{i:2d}/{len(settings.symbols)}] {sym:<22s} {len(ohlcv)} bars")
        else:
            print(f"  [{i:2d}/{len(settings.symbols)}] {sym:<22s} FAILED")
    print(f"  → {len(ohlcv_map)}/{len(settings.symbols)} viable")
    print()

    # Phase 2: backtest per symbol
    print("Phase 2: per-symbol backtest")
    backtest_results: list[dict] = []
    equity_curves: list[tuple[str, list[datetime], list[float]]] = []
    for sym, ohlcv in ohlcv_map.items():
        try:
            res = simulate(sym, ohlcv, level=get_level(), settings=settings)
            backtest_results.append(res)
            xs, ys = _equity_curve(res["trade_list"], ohlcv)
            equity_curves.append((sym, xs, ys))
            print(f"  {sym:<22s} trades={res['trades']:>3} wr={res['wr']:>5.1f}% net=${res['net_pnl']:>+9.2f} PF={_pf(res['profit_factor'])}")
        except Exception as e:
            log.error(f"backtest failed for {sym}: {e}")
    print()

    # Phase 3: walk-forward
    print("Phase 3: walk-forward 6 × 30d")
    wf_results: dict[str, list[dict]] = {}
    for sym, ohlcv in ohlcv_map.items():
        wf = _walk_forward(sym, ohlcv, n_windows=6)
        wf_results[sym] = wf
    print()

    # Phase 4: charts
    print("Phase 4: generating charts")
    agg_chart = CHART_DIR / "aggregate_equity.png"
    _save_aggregate_chart(equity_curves, agg_chart)

    by_net = sorted(backtest_results, key=lambda r: -r["net_pnl"])
    top5 = by_net[:5]
    bot5 = by_net[-5:]
    chart_paths: dict[str, Path] = {}
    for r in top5 + bot5:
        sym = r["symbol"]
        path = CHART_DIR / f"{sym.replace('/', '_').replace(':', '')}.png"
        _save_equity_chart(sym, r["trade_list"], ohlcv_map[sym], path)
        chart_paths[sym] = path
    print()

    # Phase 5: PDF
    print("Phase 5: building PDF")
    pdf_path = OUT_DIR / "onx_backtest_report.pdf"
    doc = SimpleDocTemplate(
        str(pdf_path), pagesize=A4,
        leftMargin=1.5 * cm, rightMargin=1.5 * cm,
        topMargin=1.5 * cm, bottomMargin=1.5 * cm,
    )

    styles = getSampleStyleSheet()
    h1 = styles["Heading1"]
    h1.textColor = colors.HexColor("#1e3a8a")
    h2 = styles["Heading2"]
    h2.textColor = colors.HexColor("#1e40af")
    body = styles["BodyText"]
    body.fontSize = 9.5
    body.leading = 13
    small = ParagraphStyle("small", parent=body, fontSize=8, textColor=colors.HexColor("#4b5563"))

    story = []

    # Cover
    story.append(Spacer(1, 3 * cm))
    story.append(Paragraph("ONX — Orion Nexus", h1))
    story.append(Paragraph("Backtest & Walk-Forward Report", styles["Heading2"]))
    story.append(Spacer(1, 0.5 * cm))
    cover_meta = [
        ["Generated:", datetime.now().strftime("%Y-%m-%d %H:%M WIB")],
        ["Strategy level:", get_level()],
        ["Timeframe:", f"{TF_MINUTES}m"],
        ["Lookback:", f"{LOOKBACK_DAYS} days"],
        ["Universe size:", f"{len(ohlcv_map)} symbols"],
        ["Per-trade size:", f"${settings.trade_amount_usdt} × {settings.leverage}x"],
        ["Stop-loss:", f"{settings.stop_loss_pct}%"],
        ["Take-profit:", f"{settings.take_profit_pct}%"],
        ["Trailing:", f"+{settings.trailing_activate_pct}% activate / {settings.trailing_distance_pct}% distance"],
        ["Fee model:", "0.06% per side (taker)"],
    ]
    t = Table(cover_meta, colWidths=[5 * cm, 9 * cm])
    t.setStyle(TableStyle([
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("TEXTCOLOR", (0, 0), (0, -1), colors.HexColor("#374151")),
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("ALIGN", (0, 0), (-1, -1), "LEFT"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(t)
    story.append(Spacer(1, 1 * cm))
    story.append(Paragraph(
        "<i>Mean-reversion strategy: fade extremes via 3-tier entry "
        "(RSI+MACD, RSI+Stoch crossover, RSI+BB band reversion). "
        "Universal gates: ADX≥20, vol≥0.5×, BTC 15m ≤0.5%, BTC 1h ADX-weighted bias.</i>",
        small,
    ))
    story.append(PageBreak())

    # Aggregate summary
    story.append(Paragraph("Aggregate Performance", h1))
    total_trades = sum(r["trades"] for r in backtest_results)
    total_wins = sum(r["wins"] for r in backtest_results)
    total_losses = sum(r["losses"] for r in backtest_results)
    total_pnl = sum(r["net_pnl"] for r in backtest_results)
    profitable = sum(1 for r in backtest_results if r["net_pnl"] > 0)
    avg_wr = (total_wins / total_trades * 100) if total_trades else 0.0
    sum_w = sum(t.pnl for r in backtest_results for t in r["trade_list"] if t.pnl > 0)
    sum_l = abs(sum(t.pnl for r in backtest_results for t in r["trade_list"] if t.pnl < 0))
    agg_pf = (sum_w / sum_l) if sum_l else 0.0
    expectancy = (total_pnl / total_trades) if total_trades else 0.0

    summary_rows = [
        ["Metric", "Value"],
        ["Total trades", f"{total_trades:,}"],
        ["Wins / Losses", f"{total_wins:,} / {total_losses:,}"],
        ["Aggregate WR", f"{avg_wr:.1f}%"],
        ["Net PnL", _money(total_pnl)],
        ["Profit factor", _pf(agg_pf)],
        ["Expectancy / trade", f"${expectancy:+.2f}"],
        ["Profitable symbols", f"{profitable}/{len(backtest_results)}"],
    ]
    t = Table(summary_rows, colWidths=[6 * cm, 6 * cm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e3a8a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTNAME", (0, 1), (0, -1), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#d1d5db")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f3f4f6")]),
    ]))
    story.append(t)
    story.append(Spacer(1, 0.5 * cm))
    if agg_chart.exists():
        story.append(Image(str(agg_chart), width=17 * cm, height=8 * cm))
    story.append(PageBreak())

    # Per-symbol table
    story.append(Paragraph("Per-Symbol Backtest Results", h1))
    story.append(Paragraph("<i>Sorted by net PnL (descending). Trades = closed positions only.</i>", small))
    story.append(Spacer(1, 0.3 * cm))

    rows = [["Symbol", "Trades", "WR", "Net PnL", "PF", "Max DD"]]
    for r in by_net:
        sym_short = r["symbol"].replace("/USDT:USDT", "")
        rows.append([
            sym_short,
            f"{r['trades']}",
            f"{r['wr']:.1f}%",
            _money(r["net_pnl"]),
            _pf(r["profit_factor"]),
            f"${r['max_dd']:.0f}",
        ])

    t = Table(rows, colWidths=[3.5 * cm, 2 * cm, 2 * cm, 3 * cm, 2 * cm, 2.5 * cm], repeatRows=1)
    style_cmds = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e3a8a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#d1d5db")),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("ALIGN", (0, 0), (0, -1), "LEFT"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f9fafb")]),
    ]
    for ridx, r in enumerate(by_net, 1):
        if r["net_pnl"] > 0:
            style_cmds.append(("TEXTCOLOR", (3, ridx), (3, ridx), colors.HexColor("#16a34a")))
        elif r["net_pnl"] < 0:
            style_cmds.append(("TEXTCOLOR", (3, ridx), (3, ridx), colors.HexColor("#dc2626")))
    t.setStyle(TableStyle(style_cmds))
    story.append(t)
    story.append(PageBreak())

    # Top 5 charts
    story.append(Paragraph("Top 5 Performers — Equity Curves", h1))
    for r in top5:
        sym = r["symbol"]
        if sym in chart_paths:
            sym_short = sym.replace("/USDT:USDT", "")
            story.append(Paragraph(
                f"<b>{sym_short}</b> — net {_money(r['net_pnl'])}, "
                f"WR {r['wr']:.1f}%, PF {_pf(r['profit_factor'])}, {r['trades']} trades",
                body,
            ))
            story.append(Image(str(chart_paths[sym]), width=16 * cm, height=6 * cm))
            story.append(Spacer(1, 0.2 * cm))
    story.append(PageBreak())

    # Bottom 5 charts
    story.append(Paragraph("Bottom 5 Performers — Equity Curves", h1))
    for r in bot5:
        sym = r["symbol"]
        if sym in chart_paths:
            sym_short = sym.replace("/USDT:USDT", "")
            story.append(Paragraph(
                f"<b>{sym_short}</b> — net {_money(r['net_pnl'])}, "
                f"WR {r['wr']:.1f}%, PF {_pf(r['profit_factor'])}, {r['trades']} trades",
                body,
            ))
            story.append(Image(str(chart_paths[sym]), width=16 * cm, height=6 * cm))
            story.append(Spacer(1, 0.2 * cm))
    story.append(PageBreak())

    # Walk-forward
    story.append(Paragraph("Walk-Forward Analysis (6 × 30d)", h1))
    story.append(Paragraph(
        "<i>180d is split into 6 sequential 30d windows. Per-window stability is the key signal: "
        "consistent positive WR across regimes = robust strategy. High variance = regime-sensitive.</i>",
        small,
    ))
    story.append(Spacer(1, 0.3 * cm))

    wf_rows = [["Symbol", "W1", "W2", "W3", "W4", "W5", "W6", "All net", "Pos. wins"]]
    for r in by_net:
        sym = r["symbol"]
        sym_short = sym.replace("/USDT:USDT", "")
        wf = wf_results.get(sym, [])
        cells = [sym_short]
        pos_count = 0
        total = 0.0
        for i in range(6):
            w = next((w for w in wf if w["window"] == i + 1), None)
            if w is None:
                cells.append("—")
            else:
                cells.append(_money(w["net"]))
                total += w["net"]
                if w["net"] > 0:
                    pos_count += 1
        cells.append(_money(total))
        cells.append(f"{pos_count}/6")
        wf_rows.append(cells)

    t = Table(wf_rows, colWidths=[2.5 * cm, 1.6 * cm, 1.6 * cm, 1.6 * cm, 1.6 * cm, 1.6 * cm, 1.6 * cm, 2 * cm, 1.6 * cm], repeatRows=1)
    wf_style = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e3a8a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 7.5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("GRID", (0, 0), (-1, -1), 0.2, colors.HexColor("#d1d5db")),
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("ALIGN", (0, 0), (0, -1), "LEFT"),
    ]
    for ridx, r in enumerate(by_net, 1):
        sym = r["symbol"]
        wf = wf_results.get(sym, [])
        for i in range(6):
            w = next((w for w in wf if w["window"] == i + 1), None)
            if w is None:
                continue
            col = i + 1
            if w["net"] > 0:
                wf_style.append(("TEXTCOLOR", (col, ridx), (col, ridx), colors.HexColor("#16a34a")))
            elif w["net"] < 0:
                wf_style.append(("TEXTCOLOR", (col, ridx), (col, ridx), colors.HexColor("#dc2626")))
        all_total = sum(w["net"] for w in wf)
        if all_total > 0:
            wf_style.append(("TEXTCOLOR", (7, ridx), (7, ridx), colors.HexColor("#16a34a")))
        elif all_total < 0:
            wf_style.append(("TEXTCOLOR", (7, ridx), (7, ridx), colors.HexColor("#dc2626")))
    t.setStyle(TableStyle(wf_style))
    story.append(t)
    story.append(PageBreak())

    # Verdict
    story.append(Paragraph("Verdict", h1))
    robust = []
    fragile = []
    losers = []
    for r in by_net:
        sym = r["symbol"]
        wf = wf_results.get(sym, [])
        pos_count = sum(1 for w in wf if w["net"] > 0)
        if r["net_pnl"] > 0 and pos_count >= 4:
            robust.append((sym, r, pos_count))
        elif r["net_pnl"] > 0:
            fragile.append((sym, r, pos_count))
        else:
            losers.append((sym, r, pos_count))

    story.append(Paragraph(
        f"<b>Robust:</b> {len(robust)} symbols (positive net + ≥4/6 windows positive)",
        body,
    ))
    if robust:
        names = ", ".join(s.replace("/USDT:USDT", "") for s, _, _ in robust[:20])
        story.append(Paragraph(names, small))
    story.append(Spacer(1, 0.3 * cm))

    story.append(Paragraph(
        f"<b>Fragile (positive but volatile):</b> {len(fragile)} symbols",
        body,
    ))
    if fragile:
        names = ", ".join(s.replace("/USDT:USDT", "") for s, _, _ in fragile[:20])
        story.append(Paragraph(names, small))
    story.append(Spacer(1, 0.3 * cm))

    story.append(Paragraph(
        f"<b>Losers:</b> {len(losers)} symbols (consider removal)",
        body,
    ))
    if losers:
        names = ", ".join(s.replace("/USDT:USDT", "") for s, _, _ in losers[:20])
        story.append(Paragraph(names, small))
    story.append(Spacer(1, 0.5 * cm))

    story.append(Paragraph("<i>Disclaimer:</i>", body))
    story.append(Paragraph(
        "<i>Past performance does not guarantee future results. Backtest assumes ideal fills "
        "(no slippage), 0.06% taker fees, no funding cost, and SL-wins-on-tie when both SL and TP "
        "are hit within the same bar. Live performance will differ.</i>",
        small,
    ))

    doc.build(story)

    print(f"✅ PDF: {pdf_path}")
    print(f"   size: {pdf_path.stat().st_size / 1024:.1f} KB")


if __name__ == "__main__":
    main()
