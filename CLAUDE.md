# ONX — Orion Nexus Crypto Trading Bot

## Project Overview
**ONX (Orion Nexus)** is a personal automated crypto trading bot for Bybit exchange, powered by a dual LLM agent via OpenRouter (free tier). Part of the **Orion** bot universe alongside **Orion Alpha**.

- **Exchange**: Bybit (Demo → Live)
- **Mode**: Spot and/or Futures (USDT Perpetual)
- **Language**: Python 3.10+
- **LLM**: OpenRouter free models (Gemini, Llama, DeepSeek, Qwen)
- **Notification + Control**: Telegram Bot
- **Deployment**: Koyeb / Render

---

## Project Structure

```
onx/
├── .env                          # API keys — NEVER commit
├── .env.example                  # Template env vars
├── .gitignore
├── requirements.txt
├── CLAUDE.md                     # This file
├── README.md
│
├── main.py                       # Entry point: cron + Telegram polling
│
├── config/
│   ├── __init__.py
│   ├── settings.py               # Load .env + user-config.json
│   └── user-config.json          # Symbol, model, thresholds, trade size
│
├── agents/
│   ├── __init__.py
│   ├── signal_agent.py           # LLM Screening Agent (every 30 min)
│   └── order_agent.py            # LLM Order Manager (every 10 min)
│
├── core/
│   ├── __init__.py
│   ├── exchange.py               # CCXT Bybit: connect, fetch, place order
│   ├── strategy.py               # RSI, MACD, Bollinger Bands logic
│   └── notifier.py               # Telegram send + command handler
│
├── memory/
│   ├── __init__.py
│   ├── lessons.py                # Save/load/inject lessons dari closed trades
│   └── decision_log.py           # Log setiap keputusan agent
│
└── data/                         # Auto-generated runtime files (gitignored)
    ├── lessons.json
    ├── decision-log.json
    └── positions.json            # State posisi terbuka
```

---

## Workflow

```
[STARTUP] main.py
  └── Load config (.env + user-config.json)
  └── Init exchange connection (Bybit Demo/Live)
  └── Init Telegram bot (polling)
  └── Start cron scheduler:
        ├── Signal Agent  → every 30 min
        └── Order Agent   → every 10 min

──────────────────────────────────────────────────

[SIGNAL AGENT — every 30 min]  agents/signal_agent.py
  1. Fetch OHLCV data          → core/exchange.py
  2. Compute RSI, MACD, BB     → core/strategy.py
  3. Load lessons + decisions  → memory/lessons.py
  4. Build prompt + send to OpenRouter LLM (free model)
  5. LLM reasons → returns: BUY / SELL / SKIP
  6. Log decision              → memory/decision_log.py
  7. If BUY/SELL:
       └── Place order         → core/exchange.py
       └── Notify Telegram     → core/notifier.py

──────────────────────────────────────────────────

[ORDER AGENT — every 10 min]   agents/order_agent.py
  1. Fetch open positions + live PnL → core/exchange.py
  2. Load lessons + recent decisions → memory/lessons.py
  3. Build prompt + send to OpenRouter LLM
  4. LLM evaluates each position: HOLD / CLOSE
  5. If CLOSE:
       └── Close order         → core/exchange.py
       └── Save lesson         → memory/lessons.py
       └── Update decision log → memory/decision_log.py
       └── Notify Telegram     → core/notifier.py

──────────────────────────────────────────────────

[TELEGRAM — always listening]  core/notifier.py
  /status    → wallet balance + open positions
  /signal    → trigger Signal Agent manual
  /positions → list posisi terbuka
  /close     → close all positions
  /lessons   → tampilkan learned lessons
  /log       → tampilkan 5 keputusan terakhir
  /stop      → graceful shutdown
  <free chat>→ LLM general model via OpenRouter

──────────────────────────────────────────────────

[LEARNING LOOP — setelah position close]
  Closed trade data
    └── LLM analisis: kenapa profit/loss?
    └── Simpan lesson ke data/lessons.json
    └── Lessons di-inject ke system prompt berikutnya
        → agent belajar dan makin akurat seiring waktu
```

---

## Environment Variables (.env)

```env
# Bybit API
BYBIT_API_KEY=your_api_key_here
BYBIT_API_SECRET=your_api_secret_here
BYBIT_DEMO=true                  # true = demo, false = live

# OpenRouter (free tier — openrouter.ai/keys)
OPENROUTER_API_KEY=sk-or-...
OPENROUTER_BASE_URL=https://openrouter.ai/api/v1

# Telegram
TELEGRAM_BOT_TOKEN=your_telegram_bot_token
TELEGRAM_CHAT_ID=your_chat_id
TELEGRAM_ALLOWED_USER_IDS=your_telegram_user_id

# Bot Mode
DRY_RUN=true                     # true = no real orders
```

---

## User Config (config/user-config.json)

```json
{
  "symbol": "BTC/USDT",
  "timeframe": "5m",
  "tradingMode": "spot",
  "tradeAmountUsdt": 10,
  "leverage": 1,
  "stopLossPct": -3,
  "takeProfitPct": 5,
  "signalIntervalMin": 30,
  "manageIntervalMin": 10,
  "screeningModel": "google/gemini-2.0-flash-exp:free",
  "managementModel": "meta-llama/llama-3.3-70b-instruct:free",
  "generalModel": "deepseek/deepseek-r1:free"
}
```

---

## Free OpenRouter Models (Recommended)

| Model | Used For | Context Window |
|---|---|---|
| `google/gemini-2.0-flash-exp:free` | Signal screening | 1M tokens |
| `meta-llama/llama-3.3-70b-instruct:free` | Order management | 131K tokens |
| `deepseek/deepseek-r1:free` | Reasoning & analysis | 164K tokens |
| `qwen/qwen3-235b-a22b:free` | General / Telegram chat | 262K tokens |

> Rate limit: ~50 req/day free, ~1000 req/day setelah top-up $10 sekali.
> Bot jalan tiap 10–30 menit = maks ~144 req/day → aman di free tier.

---

## Trading Modes

### Spot Trading
- Beli aset langsung (BTC dengan USDT), no leverage
- CCXT: `defaultType: "spot"` | Symbol: `BTC/USDT`
- Risiko lebih rendah, cocok untuk mulai

### Futures Trading (USDT Perpetual)
- Long/short dengan leverage, risiko lebih tinggi
- CCXT: `defaultType: "swap"` | Symbol: `BTC/USDT:USDT`
- Aktifkan setelah strategi terbukti di spot dulu

---

## Demo vs Live Switch

```python
# Demo mode (Bybit Demo Account)
exchange.enable_demo_trading(True)
# Endpoint otomatis: https://api-demo.bybit.com

# Live mode → comment out baris di atas
# Ganti BYBIT_API_KEY + BYBIT_API_SECRET di .env dengan key live
```

> ⚠️ API key demo dan live BERBEDA. Harga demo = harga live market real.

---

## Deposit & Network Recommendation

| Jaringan | Fee | Kecepatan | Rekomendasi |
|---|---|---|---|
| **TRC20 (Tron)** | ~$1 | ~1 menit | ✅ Paling umum & stabil |
| **Solana (SPL)** | < $0.1 | < 5 detik | ✅ Termurah & tercepat |
| **BEP20 (BSC)** | < $0.5 | ~15 detik | ✅ Alternatif |
| **ERC20** | $5–$30 | ~1 menit | ❌ Hindari |

---

## Decision Log Format

```json
{
  "timestamp": "2026-05-05T14:30:00",
  "actor": "signal_agent",
  "symbol": "BTC/USDT",
  "action": "BUY",
  "reason": "RSI oversold 28, MACD bullish crossover, LLM confidence: high",
  "metrics": { "rsi": 28.3, "macd": "bullish", "price": 95240 },
  "outcome": null
}
```

---

## Telegram Commands

| Command | Action |
|---|---|
| `/status` | Wallet balance + open positions |
| `/signal` | Trigger signal scan manual |
| `/positions` | List posisi terbuka |
| `/close` | Close semua posisi |
| `/lessons` | Lihat lessons dari trade lalu |
| `/log` | Lihat 5 keputusan terakhir |
| `/stop` | Graceful shutdown |
| `<free chat>` | Chat dengan LLM general model |

---

## Deployment (Koyeb / Render)

1. Push ke GitHub — pastikan `.env` dan `data/` ada di `.gitignore`
2. Set semua env vars di dashboard Koyeb/Render
3. Start command: `python main.py`
4. Enable **always-on** agar bot tidak sleep

---

## Safety Rules

- ❌ Jangan commit `.env` ke GitHub
- ❌ Jangan beri izin **withdraw** pada API key Bybit
- ✅ Test `DRY_RUN=true` minimal 1–2 minggu sebelum live
- ✅ Mulai live dengan posisi kecil (< $20 USDT)
- ✅ Monitor via Telegram setiap saat
- ✅ Selalu set stop-loss di setiap order

---

## Related Projects

| Bot | Singkatan | Fungsi |
|---|---|---|
| Orion Alpha | OA | Stock/signal trading bot (predecessor) |
| Orion Nexus | ONX | Crypto auto trading — Bybit (this project) |

---

## Disclaimer
Software ini untuk keperluan personal. Trading crypto mengandung risiko finansial nyata.
Selalu mulai dengan DRY_RUN=true. Tidak ada jaminan profit. Bukan saran finansial.
Terinspirasi dari arsitektur Meridian (yunus-0x/meridian).
