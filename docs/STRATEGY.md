# ONX — Strategy Reference

How the bot decides to enter, exit, and manage positions.

---

## Concept

ONX trades **mean-reversion** on 15-minute crypto futures. The thesis:

> When price reaches an extreme (RSI ≥70 / ≤30) on a liquid alt, with confirming
> momentum signals (StochRSI cross + ADX strength + volume), the price is more
> likely to revert toward its mean than to continue extending.

This works on **ranging** markets (sideways, choppy) and fails on strong **trends**.
Walk-forward shows ~57% WR over 90 days when the universe is curated to
range-friendly symbols.

---

## Three Strategy Levels

The bot supports three filtering strictness levels. Auto-switch is **disabled**
by default — bot stays on `scout`.

### Scout (default, currently active)
- Most permissive entry rules
- Three sub-tiers (RSI extreme, StochRSI cross, BB-band reversion)
- Direction-bias filter applied
- Higher trade frequency, higher edge per current data

### Smart
- Adds trend filter (only buys with trend up, sells with trend down)
- Volume gate stricter (≥1.2× 20-bar avg)
- Lower trade frequency
- Walk-forward results: barely positive

### Safe
- All conditions must align (RSI extreme + Stoch + MACD + trend + volume)
- Pathologically strict — fires ~0 trades in current regimes
- Mostly inactive

**Walk-forward verdict:** scout dominates. Smart and safe were tested but kept as
fallback levels in case regime shifts.

Override manually: `/strategy <scout|smart|safe>`

---

## Indicators Used

All computed on the most recently CLOSED 15m bar (`iloc[-2]` of fetched OHLCV).

| Indicator | Period | Purpose |
|---|---|---|
| **RSI** | 14 | Overbought (>70) / oversold (<30) detection |
| **MACD** | 12/26/9 | Momentum direction (bullish / bearish / flat) |
| **Bollinger Bands** | 20, 2σ | BB position 0–1 (mean-reversion zone) |
| **EMA short** | 21 | Trend filter |
| **EMA long** | 50 | Trend filter |
| **Stochastic RSI** | 14/14 | Confirmation of momentum extreme |
| **ADX** | 14 | Trend strength (used as gate, not direction) |
| **Volume ratio** | 20 | Current volume / 20-bar avg |

---

## Entry Rules (scout level)

A symbol fires **BUY** or **SELL** if any of three tiers triggers:

### Tier 1 — RSI extreme + MACD divergence
- BUY: RSI < 30 AND MACD bullish (histogram rising from negative)
- SELL: RSI > 70 AND MACD bearish (histogram falling from positive)

### Tier 2 — StochRSI cross
- BUY: StochRSI K < 20 AND K crossing above D
- SELL: StochRSI K > 80 AND K crossing below D

### Tier 3 — BB reversion (trend-gated)
- BUY: Price below lower BB AND trend = up (only allow BUY when not fighting trend)
- SELL: Price above upper BB AND trend = down

### Universal gates (all must pass)
- ADX ≥ 20 (filter out dead/no-trend chop where mean-rev fails — walk-forward optimized)
- Volume ratio ≥ 0.5 (zombie-volume floor — walk-forward proven; see DECISIONS.md)
- BTC 15m % change ≤ 0.5% (cascade-day protection — skip alts when BTC moving fast)
- Direction bias allows the action (auto-bias from BTC 1h trend)
- Symbol not already held
- Symbol not in cooldown (60 min after a recent SL)
- Position count < `maxPositions` (7)

If any gate fails, signal becomes SKIP with a reason.

---

## Exit Rules (in priority order)

When `order_agent` runs (every 15 min), each open position is checked:

### 1. Hard stop-loss (always fires)
If `pnl_pct ≤ -3%` → close immediately at market.

### 2. Hard take-profit (skipped when trailing on)
If `pnl_pct ≥ +3%` AND `useTrailingStop = false` → close at market.
With trailing on, this is disabled so trailing can ratchet.

### 3. Stale timeout
If `age > 4h` AND `pnl < 0` → close at market.
Reason: thesis stale, free the slot.

### 4. Rule reversal (`rule_close`)
If RSI/MACD strongly flip against the position → close.
e.g., long opened on RSI 28 but now RSI 70 → momentum gone, exit.

### 5. Bybit-side stops (always running)
- **Stop-loss** at -3% (set on entry)
- **Trailing stop** activates at +1.5%, trails 0.75% behind peak
- **Break-even SL** moved to entry when pnl crosses +0.75% (one-shot)

These run server-side and can fire between bot scans. The bot reconciles
them on the next `order_agent` run.

### Exit priority example

```
Entry @ +0% → -3% SL placed
Move to +0.75% → BE SL moves to entry
Move to +1.5% → trailing activates at peak - 0.75%
Continue to +3% → trailing locks at +2.25%
Continue to +4% → trailing locks at +3.25%
Reverse to +3.25% → trailing fires, close at +3.25%
```

---

## Direction Bias

Bot tracks BTC's 1-hour trend and adjusts which signals are allowed:

| BTC 1h trend | Allowed signals |
|---|---|
| up | BUY only (long bias) |
| down | SELL only (short bias) |
| flat | both |

Refreshed at startup and at each signal_agent run. Manual override: `/bias <long|short|both|auto>`.

---

## Universe Selection

The 36 symbols were chosen via:
1. Started with 41 broadly-traded Bybit perpetuals
2. Walk-forward 90-day backtest on 15m identified top performers
3. Tested 50+ additional candidates across batches; 21 passed individual filter
4. Walk-forward validated each addition; kept symbols that improved aggregate OOS

Current 36-symbol universe (in priority order):

```
Top-14 (proven mean-reverters):
  AVAX, LTC, STX, 1000FLOKI, POPCAT, TIA, LINK, ATOM, LDO,
  1000PEPE, ETH, SHIB1000, 1000BONK, TAO

Tier-B finds (PF 1.1–1.7 in walk-forward):
  ENS, POL, JUP, GRT, DYDX, GALA

Recent additions (passed batch 4-5 + walk-forward):
  GOAT, MANA, SAND, AXS, BLUR,
  MANTA, VET, METIS

Batch 6 (proven both walk-forward steps post vol-gate):
  SOL, MEW, SUI

Batch 7 (proven both walk-forward steps in 38-sym test, 2026-05-08):
  VIRTUAL, MOODENG, ICP, BRETT, BIO
```

**Dropped (failed drop-audit walk-forward, 2026-05-08):**
- INJ (-$95, 3/3 windows neg), IO (-$90, 3/3), KMNO (-$178, 2/3),
  SUSHI (-$78, 2/3), 1INCH (-$56), BCH (-$24), GMT (-$10), W (-$5)
- Cumulative drag removal: +$535 / 90 days lift

**Rejected by batch-7 walk-forward (2026-05-08):**
- LRC (-$97 OOS), ZRO (-$109 OOS) — looked good in 30d static, failed WF

Re-audit cadence: monthly. Re-run walk-forward, reconsider symbols that
have slipped (drop) or new candidates (add).

---

## Walk-Forward Methodology

To avoid overfitting on past data, the bot's universe is validated via
walk-forward analysis:

1. Pull 90 days of 15m OHLCV per symbol
2. Split into three 30-day windows
3. Step 1: train on month 1 → pick top-15 → test on month 2 (out-of-sample)
4. Step 2: train on month 2 → pick top-15 → test on month 3 (out-of-sample)
5. Aggregate OOS results across both steps

A symbol "earns its slot" if it appears in training picks across multiple
windows AND the OOS aggregate is positive.

Current 36-set walk-forward results:
- OOS aggregate: +$1,064 over 60 days (~$530/month avg)
- Best month (regime favorable): +$1,140
- Worst month (regime adverse): -$76 (variance compressed via universe selection)

---

## Expected Performance Profile

Based on walk-forward across 6 months on the original 24-set:

| Metric | Value |
|---|---|
| Avg monthly net | +$150 to +$300 (varies with regime) |
| Best month | up to +$1,140 |
| Worst month | -$76 to -$378 |
| Positive months | 2-3 of every 5 |
| WR | 50-65% (regime-dependent) |
| PF | 1.0-1.5 |

**This is high-variance.** Some weeks will lose. The strategy survives by
having more good months than bad and by capping bad-month damage via stale
+ BE protection.

**Don't extrapolate from single days.** A +$30/day pace doesn't sustain.
A -$10/day pace doesn't doom the strategy.

---

## Why This Strategy Doesn't Work in All Conditions

Mean-reversion edges fail when:
- **Strong trends** — price reaches "extreme" RSI but keeps going
- **News-driven moves** — sentiment override prices into trends
- **High volatility regimes** — gaps blow through SL faster than the strategy can adjust
- **Coordinated correlation events** — BTC dump drags all alts together

In these regimes, expect:
- More frequent SL hits
- More stale-closes on losing positions
- Lower WR (down to 40-45%)
- Negative monthly net

Auto-bias (BTC 1h trend) partially compensates by favoring trades aligned
with the macro tide. ADX gate (≥15) skips truly chop-less regimes.

For strong trend regimes, a different strategy (momentum follower) would
be better. ONX is intentionally specialized for ranging markets.

---

## When NOT to Trust the Bot

Manual override is appropriate when:
- **Major news event imminent** (CPI, FOMC, exchange hack) — pause until volatility settles
- **BTC moves >2% in 5 minutes** — liquidation cascade, mean-rev assumptions break
- **Bot equity drops >10% in 24h** — daily loss cap should fire, but prepare to halt manually
- **Demo testing of new params** — test in DRY_RUN before applying live

In all other "I sense something" cases — **trust the SL.** Manual closes have
historically cost more than letting the system handle it.

See `DECISIONS.md` for the post-mortem analysis of the May 7 morning manual
close (~$65 opportunity cost from panic-closing positions that all would
have hit TP within 6 hours).
