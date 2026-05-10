# ONX — Orion Nexus

> Mean-reversion crypto trading bot for Bybit USDT Perpetual Futures.
> 36-symbol curated universe · 15m timeframe · Telegram-controlled.

[![Strategy](https://img.shields.io/badge/strategy-mean--reversion-blue)]()
[![Exchange](https://img.shields.io/badge/exchange-Bybit-yellow)]()
[![Python](https://img.shields.io/badge/python-3.10%2B-blue)]()
[![License](https://img.shields.io/badge/license-personal--use-lightgrey)]()

---

## What it does

ONX fades extremes. When alts pump or dump too far, too fast, bot enters counter-trend bets that price will revert toward its mean.

```
PUMP too far → SHORT (fade)
DUMP too far → LONG  (fade)
```

Three entry tiers (any matches → fire):

| Tier | Trigger |
|---|---|
| **1** RSI extreme + MACD aligned | RSI<30 & MACD bull (BUY) · RSI>70 & MACD bear (SELL) |
| **2** StochRSI cross confirmation | RSI±35 + StochRSI 20/80 cross + MACD non-opposing |
| **3** BB-band reversion (trend-gated) | RSI±35 + BB extreme + trend not opposing |

Plus universal gates: ADX ≥ 20 (no chop), volume ≥ 0.5×, BTC cascade ≤ 0.5%/15m, ADX-weighted direction bias from BTC 1h.

Exits: 5 layers — Bybit-side SL (-3%) → break-even arm at +0.75% → trailing stop activate at +1.5% → momentum reversal → stale timeout (4h losing).

📄 Full spec: [`docs/onx_strategy_spec.md`](docs/onx_strategy_spec.md)
📊 180d backtest: [`docs/onx_backtest_report.pdf`](docs/onx_backtest_report.pdf)

---

## Quick Start

### 1. Clone & install
```bash
git clone https://github.com/gencode22/orion-nexus.git
cd orion-nexus
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. Configure `.env`
```bash
cp .env.example .env
# Edit .env with your keys:
#   - BYBIT_API_KEY / BYBIT_API_SECRET (start with demo: demo.bybit.com)
#   - TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID (BotFather + @userinfobot)
#   - OPENROUTER_API_KEY (optional, for /ai chat)
```

### 3. Adjust `config/user-config.json`
Set `tradeAmountUsdt`, `leverage`, symbol list, intervals.

### 4. Run
```bash
python main.py
```

Use Telegram to monitor + control:

```
/status     wallet + open positions
/positions  detail open positions
/signal     trigger manual scan
/close      close all positions
/stats      today/7d/all-time
/lessons    learned lessons from closed trades
/log        recent decisions
/explain    plain-language bot status
/stop       graceful shutdown
```

---

## Architecture

```
main.py                     Entry: APScheduler + Telegram polling
├── agents/
│   ├── signal_agent.py     Scan 36 symbols every 15m → fire entries
│   └── order_agent.py      Manage opens every 15m → BE/trail/stale
├── core/
│   ├── exchange.py         CCXT wrapper for Bybit (demo + live)
│   ├── strategy.py         Indicators: RSI, MACD, BB, ADX, Stoch, EMA
│   ├── rules.py            3-tier entry rules + universal gates
│   ├── notifier.py         Telegram bot + commands + chat
│   ├── format.py           Message formatting (digest, scan, positions)
│   └── runtime.py          Bias state, daily cap, cooldowns
└── memory/
    ├── lessons.py          Save/load/inject closed-trade lessons
    ├── decision_log.py     Log every signal + manage decision
    ├── positions.py        Local position tracker (BE/trailing flags)
    └── stats.py            WR, PnL, multi-period stats, streak
```

---

## Backtest Validation

180-day backtest at 15m on 36 symbols (scout level):

```
Profitable: 31/36 (86%)
Top:    BRETT +$385  ENS +$345  SUI +$362  AXS +$337
Avg WR: 56% across universe
PF:     ~1.2 aggregate
```

Walk-forward 6×30d windows confirm regime stability — see PDF report for per-symbol breakdown.

---

## Project Structure

```
.env.example         Template environment variables
config/              user-config.json + settings loader
docs/                Strategy spec, ops manual, backtest PDFs
data/                Runtime state (gitignored: lessons, positions, logs)
scripts/
├── backtest.py          Run quick backtest on universe
└── build_report.py      Generate 180d PDF report (matplotlib + reportlab)
```

---

## Trading Modes

**Spot:** simple buy/sell, no leverage. Set `tradingMode: "spot"`, symbols like `BTC/USDT`.

**Futures (USDT Perpetual):** long/short with leverage. Set `tradingMode: "futures"`, symbols like `BTC/USDT:USDT`. Default config is futures.

---

## Demo vs Live

Bybit Demo and Live use **different API keys**. Get demo keys from [demo.bybit.com](https://demo.bybit.com). Demo prices = live market prices.

Switch via `.env`:
```
BYBIT_DEMO=true   # demo
BYBIT_DEMO=false  # live (replace API keys with live)
```

---

## Safety

- ❌ Never commit `.env` — it has API keys
- ❌ Never grant **withdraw** permission on Bybit API keys (read + trade only)
- ✅ Test `DRY_RUN=true` for ≥1 week before live
- ✅ Start live with very small position ($10-20)
- ✅ Monitor via Telegram constantly
- ✅ Always have a SL on every order

---

## Disclaimer

This software is for personal/educational use. Crypto trading involves substantial financial risk. Past backtest performance does not guarantee future results. Not financial advice. The author is not responsible for any financial losses incurred.

---

## License

Personal use only. Inspired by Meridian-style mean-reversion architecture.

---

*Part of the **Orion** bot family alongside Orion Alpha (stock signal bot).*
