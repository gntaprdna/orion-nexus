# ONX — Strategy Specification

> Mean-reversion crypto perp trading bot for Bybit.
> Fades extreme RSI states with multi-indicator confirmation + universal gates.

---

## 1. Core Philosophy

**Mean-reversion, not trend-following.** Bot enters when price has moved *too far, too fast* in one direction (extreme RSI), expecting price to revert toward its mean.

- BUY at oversold extremes (RSI low)
- SELL at overbought extremes (RSI high)
- Never chase momentum

---

## 2. Universe & Timeframe

| Field | Value |
|---|---|
| Exchange | Bybit V5 (USDT Perpetual) |
| Timeframe | **15m** |
| Symbols | 36 hand-curated alts (mean-reverting characteristics) |
| BTC role | Reference only (NOT traded) — used for direction bias + cascade gate |
| Indicator window | 200 bars (50 warmup) |
| Decision basis | Last *closed* bar (`iloc[-2]`) — never the live forming bar |

### Symbol List (36)
```
AVAX  LTC   STX   1000FLOKI POPCAT TIA   LINK  ATOM  LDO   1000PEPE
ETH   SHIB1000 1000BONK TAO   ENS   POL   JUP   GRT   DYDX  GALA
GOAT  MANA  SAND  AXS   BLUR  MANTA VET   METIS SOL   MEW
SUI   VIRTUAL MOODENG ICP   BRETT BIO
```

---

## 3. Indicator Parameters

| Indicator | Parameters |
|---|---|
| RSI | period = 14 (Wilder smoothing via EWM α=1/14) |
| MACD | fast=12, slow=26, signal=9 (state: bullish if hist>0 & line>signal, bearish if hist<0 & line<signal, else flat) |
| Bollinger Bands | period=20, std=2.0 (`bb_position` = (close - lower) / (upper - lower)) |
| ADX | period=14 (Wilder) |
| EMA short | 21 (trend) |
| EMA long | 50 (trend) |
| Trend state | `up` if EMA21 > EMA50 × 1.001, `down` if EMA21 < EMA50 × 0.999, else `flat` |
| StochRSI | rsi_period=14, stoch_period=14, K-smooth=3, D-smooth=3 |
| Volume ratio | current vol / 20-bar SMA volume |

---

## 4. Entry Rules — 3 Tiers (any tier matches → entry)

> **Active level: "scout"** (most aggressive). Two stricter levels available: `smart` adds trend-gate + higher vol, `safe` requires all 3 indicators aligned.

### Tier 1 — Highest conviction (RSI extreme + MACD aligned)
```
BUY  : RSI < 30  AND  MACD = bullish
SELL : RSI > 70  AND  MACD = bearish
```

### Tier 2 — StochRSI cross confirmation
```
BUY  : RSI < 35  AND  StochK < 20  AND  StochK > StochD  AND  MACD ≠ bearish
SELL : RSI > 65  AND  StochK > 80  AND  StochK < StochD  AND  MACD ≠ bullish
```

### Tier 3 — BB-band reversion (trend-gated)
```
BUY  : RSI < 35  AND  BB_pos < 0.15  AND  MACD ≠ bearish  AND  trend ≠ down
SELL : RSI > 65  AND  BB_pos > 0.85  AND  MACD ≠ bullish  AND  trend ≠ up
```

---

## 5. Universal Gates (ALL must pass before any entry)

Order: gates checked first, then tier rules.

| Gate | Threshold | Reason |
|---|---|---|
| **ADX chop floor** | ADX ≥ 20 | Below = pure chop, indicators unreliable |
| **Volume floor** | vol_ratio ≥ 0.5× | Zombie volume = false signals |
| **BTC cascade gate** | abs(BTC 15m Δ%) ≤ 0.5% | BTC dump pulls all alts down |
| **Direction bias** | from BTC 1h ADX-weighted trend | If ADX > 25 + trend up → long-only; ADX > 25 + trend down → short-only; else both allowed |
| **Higher-TF gate** | optional | If set, suppress entries opposing higher-TF trend |

Walk-forward optimization findings (60d OOS):
- ADX gate 15→20: **+$99**
- Volume gate 0→0.5×: **+41% net**
- BTC corr gate (0.5%): **+$188**

---

## 6. Exit Rules (4 layers)

Exits checked every 15 min on order_agent cycle. Order matters — first match wins.

### Layer 1 — Hard Stop-Loss (Bybit-side)
```
SL: -3% from entry (placed on exchange, fires intra-bar)
```

### Layer 2 — Break-Even Arming
```
At +0.75% PnL → SL moves to entry price (loss-proof from there)
```

### Layer 3 — Trailing Stop (Bybit-side)
```
Activate at +1.5% PnL
Trail distance: 0.75% (locks peak − 0.75%)
```

### Layer 4 — Momentum Reversal (rule-based)
```
LONG  exit: RSI > 70  AND  MACD = bearish  (target hit + reversal signal)
SHORT exit: RSI < 30  AND  MACD = bullish
```

### Layer 5 — Stale Timeout
```
Position held > 4 hours AND still in loss → close at market
```

### Take-Profit (configured but rarely hits before trailing)
```
TP: +3% (Bybit-side limit)
```

---

## 7. Position Sizing & Risk

| Parameter | Value |
|---|---|
| Per-trade notional | $500 USDT |
| Leverage | 10× |
| Margin per trade | $50 |
| Max concurrent positions | 7 |
| Max single trade loss | $15 (3% of notional) |
| Daily loss cap | -10% of equity → bot auto-pauses |
| Cooldown after loss | 60 min on same symbol |
| Fee model | 0.06% taker per side (entry + exit = 0.12% round-trip) |

---

## 8. Scheduler

| Job | Cadence | Purpose |
|---|---|---|
| `signal_agent` | every 15m at xx:**45** | Scan 36 symbols → fire entries |
| `order_agent` | every 15m at xx:**30** | Manage opens (BE arm, trailing, momentum, stale) |

The 15-min stagger means signal scans use bars that just closed, and management runs on the next half-bar so stops/trailing are updated before the next scan.

---

## 9. Auto Level-Switching (Hysteresis)

Bot adapts strictness based on rolling WR (last ≥20 trades):

```
smart → safe   if WR < 50%
smart → scout  if WR ≥ 70%
safe  → smart  if WR ≥ 60%
scout → smart  if WR < 60%
```

`scout` (current default): aggressive — fires Tier 1/2/3.
`smart`: scout + trend gate + higher vol (1.2×).
`safe`: only deep extremes — RSI<25 + BB<0.15 + MACD aligned + trend ok + vol ≥ 1.2×.

---

## 10. Decision Logging & Learning

Every signal/manage decision logged with full context to `data/decision-log.json`. Closed trades become **lessons** stored to `data/lessons.json` and injected into future decisions (memory loop).

---

## 11. Critical Implementation Notes

1. **Use last CLOSED bar** for indicators (`df.iloc[-2]`), not the live forming bar — prevents repaint.
2. **Bybit-side stops** (SL/TP/trailing) — never rely on bot polling to fire stops, exchange handles intra-bar fills.
3. **Reconcile loop** — every cycle, fetch closed-PnL from Bybit and dedupe vs local tracker, save lessons.
4. **Demo first** — Bybit Demo (api-demo.bybit.com) for ≥1 week before live; same prices as live.
5. **Direction bias from BTC, not symbol** — alts are too volatile/illiquid for stable bias signal.
6. **ADX-weighted bias** — only enforce direction-only when BTC 1h ADX > 25 (real trend, not noise).

---

## 12. Walk-Forward Validation (180d, 6×30d windows)

See companion PDF (`onx_backtest_report.pdf`) for full per-symbol walk-forward results across 6 sequential 30d windows.

Pass criteria:
- Net positive across full 180d
- ≥4 of 6 windows positive (regime stability)
- PF ≥ 1.2 aggregate
- Max DD ≤ 30% of net profit

---

## 13. Disclaimer

Past performance does not guarantee future results. Crypto trading involves substantial risk. This spec is provided for educational/personal use. Always:
- Test in DRY_RUN or demo before live
- Start with very small position sizes
- Never risk capital you cannot afford to lose
- Monitor actively — automated ≠ unsupervised

---

*Generated: 2026-05-10 — ONX (Orion Nexus) project*
