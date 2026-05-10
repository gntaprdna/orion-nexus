# ONX — Configuration Decisions Log

Key choices made and the data/reasoning behind each.
Read this before changing any setting — most have empirical backing.

Last updated: 2026-05-08

---

## Timeframe — `15m`

**Decision:** Use 15-minute candles, not 5m or 1h.

**Why:**
6-month walk-forward (5 OOS test windows) proved 15m is the only timeframe with positive aggregate edge:

| Timeframe | OOS aggregate (150 days) | Avg/month | Positive months |
|---|---|---|---|
| 5m | −$684 | −$140 | 1/5 |
| **15m** | **+$1,064** | **+$210** | **3/5** |
| 1h | −$763 | −$153 | 1/5 |

5m bleeds on fee drag + noise; 1h fires too rarely to compound.

---

## Stop-Loss / Take-Profit — `-3% / +3%`

**Decision:** Loose stops, not tight (-1/+1) or asymmetric (-2/+3).

**Why:** Walk-forward 6-month aggregate:

| Setup | OOS Net | PF | Positive Steps |
|---|---|---|---|
| -1/+1 (tight) | −$1,692 | 0.79 | 1/5 |
| -2/+2 (baseline) | −$225 | 0.98 | 2/5 |
| -2/+3 (asymmetric) | −$92 | 0.99 | 2/5 |
| **-3/+3 (loose)** | **+$737** | **1.06** | **2/5** ★ |

Counterintuitive but real: wider stops *reduce* worst-month loss because they avoid noise stops on positions that would have mean-reverted.

---

## Trailing Stop — `activate +1.5% / trail 0.75%`

**Decision:** Trailing activates at +1.5%, trails 0.75% behind peak.

**Why:**
- TP is set to +3% but with trailing on, hard TP is **not** placed on Bybit
- Trailing activates at half the TP (+1.5%) — locks profit before it can reverse
- Trail distance 0.75% gives the move room without choking momentum
- Software TP check (`_hard_stop_check`) was modified to skip when trailing is on, so trailing fully owns winning exits

---

## Break-Even SL — `+0.75%`

**Decision:** When pnl crosses +0.75%, move SL to entry price.

**Why:**
Adds a 3-stage stop ladder:
- 0% to +0.75%: standard −3% SL
- +0.75% to +1.5%: SL at entry (loss-proofed via Bybit `set-trading-stop`)
- +1.5%+: trailing takes over

Saves ~$3-7 per regime-shift session on positions that briefly go green then reverse. Tonight's example: LINK and GRT peaked +2-3% then drifted red — without BE they bled to stale-close at small losses; with BE they would close at ~$0.

Tradeoff accepted: occasional whipsaw BE-out on trades that would have continued.

---

## Max Hold — `240 min` (4h)

**Decision:** Stale-close losing positions older than 4h.

**Why:**
- 6h was too patient — positions sat losing for an extra 2h with no statistical recovery
- 4h matches the typical thesis lifespan on 15m (16 bars)
- Tonight's example: 5 longs at 22:30 stayed marginal red through 4h-6h. 4h would have closed them ~$5-10 better than 6h.
- Trade-off: cuts off rare slow-mover winners; accepted.

Stale fires only when **age > 4h AND pnl < 0**. Winners ride forever.

---

## Universe — 36 symbols

**Decision:** Use the 36-symbol curated universe, not the original 41 or smaller subsets.

**Why:**
3-month walk-forward comparison:

| Universe | OOS Aggregate | Step 1 (m1→m2) | Step 2 (m2→m3) |
|---|---|---|---|
| 41 (original broad) | −$684 | bad | bad |
| 24 (top-10 + 9 finds) | +$556 | −$228 | +$785 |
| 25 (+W) | +$961 | −$155 | +$1,116 |
| 31 (+ batch 4: GOAT, MANA, SAND, AXS, GMT, BLUR) | +$961 | −$204 | +$1,165 |
| **36 (+ batch 5: MANTA, KMNO, 1INCH, VET, METIS)** | **+$1,064** | **−$76** | **+$1,140** |

The 36-set:
- Compresses worst-month loss from −$228 (24-set) to −$76 (best variance reduction)
- Maintains best-month upside (+$1,140 vs +$785)
- More symbols competing for top-15 slots = better picks each window

Symbols outside this set (e.g. BOME, EIGEN, DYM, LDO from batch 1, NEAR, FIL, GMX, COMP, AERO, ETHFI, ZK, PNUT, DOT, AR, CHZ) failed walk-forward and were excluded.

---

## Auto-Switch Strategy — `disabled`

**Decision:** Bot stays on `scout` regardless of WR.

**Why:**
The original auto-switch logic would slide scout → smart → safe based on rolling WR. Problem: `safe` fires **0 trades** under our current rules, so once switched there's no path back via WR.

Disabled via `autoSwitchStrategy: false`. Manual override via `/strategy <level>` still works.

---

## Indicators Read `iloc[-2]` (last closed bar)

**Decision:** Strategy reads the most recently CLOSED 15m bar, not the in-progress one.

**Why:**
At scan time, OHLCV array's last element is the partial bar (e.g. 30s into a 15min candle). RSI/MACD/BB on a partial bar are noisy and flicker between scans. Reading `iloc[-2]` (the just-closed bar) gives stable signals that match backtest assumptions.

Combined with cron-aligned scheduler (fires 30s after each bar close), entry decisions are based on definitive bar-close metrics.

---

## Scheduler — Cron-Aligned

**Decision:** APScheduler uses `CronTrigger(minute="*/15", second=30)` instead of fixed-interval.

**Why:**
Interval-based scheduling drifts with bot start time (scans could fire at xx:06:30, xx:21:30, etc.). Cron-aligned forces firing at 30s after each 15m candle boundary (xx:00:30, xx:15:30, xx:30:30, xx:45:30).

Combined with `iloc[-2]` indicator read, this means decisions use the just-closed bar and entries happen ~30s into the next bar — minimal price drift between signal and execution.

---

## Position Tracker (`memory/positions.py`)

**Decision:** Track open-time locally, not via CCXT `position.timestamp`.

**Why:**
Discovered that CCXT's `position.timestamp` for Bybit V5 perpetuals returns a stale value (often the first-ever-trade time on the symbol, not the current position's open time). This caused the stale_check to false-fire on positions that were only minutes old.

Local tracker (`data/positions.json`) records `record_open(symbol, ...)` at each `market_buy/sell`, then `_stale_check` reads from the tracker first. Truly accurate position age.

Also tracks `be_locked` flag to prevent re-modifying SL on every scan.

---

## Position Sizing — $500 notional / 10× leverage

**Decision:** Trade $500 notional per position at 10× leverage.

**Why:**
- $500 × 3% SL = $15 max loss per trade
- 7 positions × $50 margin = $350 deployed (manageable on $1k+ equity)
- 10× leverage liquidation distance: ~9% adverse — far above SL trigger of 3%
- Daily max loss cap of −10% ($112 on $1,118 equity) sits comfortably above worst-realistic-day (−7×$15 = −$105)
- Lower leverage doesn't change SL loss; only changes margin used and liq distance

---

## Daily Max Loss — `-10%`

**Decision:** Auto-pause if today's realized PnL drops below −10% of equity.

**Why:**
Circuit breaker for cascade days. Set to −10% (not −5%) to avoid daily auto-pauses on normal worst-day variance with $500 notional.

If demo equity drops, the cap stays as % so dollar-amount adapts automatically.

---

## Volume Floor (scout) — `≥ 0.5×`

**Decision:** Skip BUY/SELL signals when `volume_ratio < 0.5×` 20-bar avg.

**Why:**
Audit on 2 days closed PnL (n=81) showed low-vol entries severely underperformed. Walk-forward 90d / 36-symbol / 15m comparison:

| Threshold | OOS net (60d) | OOS PF | Trades | WR | Step1 (worst-month) |
|---|---|---|---|---|---|
| baseline (no gate) | +$802 | 1.19 | 629 | 56.3% | -$126 |
| **vol ≥ 0.5×** | **+$1,129** ★ | **1.30** | 585 | **58.5%** | **-$44** |
| vol ≥ 0.7× | +$684 | 1.20 | 502 | 56.6% | -$233 |
| vol ≥ 1.0× | +$729 | 1.30 | 376 | 58.5% | -$53 |
| vol ≥ 1.2× | +$526 | 1.23 | 339 | 57.2% | +$170 |

**Vol ≥ 0.5× sweet spot:**
- +41% OOS net vs baseline
- PF 1.30 (vs 1.19) — quality lift
- Worst-month damage cut 66% (-$44 vs -$126)
- Best-month upside +26% (+$1,172 vs +$928)
- Only -7% trade count (585 vs 629)

Tighter gates (≥1.0, ≥1.2) lose too many wins; sample shrinks faster than improvement gains. The 0.5× floor blocks only true zombie volume (dead market) while preserving normal-activity signals.

Constant: `SCOUT_VOLUME_FLOOR = 0.5` in `core/rules.py`.

---

## ADX Chop Gate — `≥ 20`

**Decision:** Skip BUY/SELL signals when ADX(14) < 20.

**Why:**
Walk-forward 90d / 36-symbol comparison:

| ADX gate | OOS Net | PF | Trades | WR | Δ vs 15 |
|---|---|---|---|---|---|
| ≥ 15 (prior) | +$887 | 1.23 | 587 | 57.1% | --- |
| ≥ 18 | +$901 | 1.23 | 590 | 57.1% | +$13 |
| **≥ 20** ★ | **+$986** | **1.26** | 573 | **57.8%** | **+$99** |
| ≥ 25 | +$868 | 1.23 | 554 | 57.2% | -$20 |

ADX 20 cuts low-conviction chop without sacrificing too many wins. 25 too tight. Constant: `ADX_CHOP_GATE = 20` in `core/rules.py`.

---

## ADX-Weighted Auto-Bias — `BTC 1h ADX > 25 enforces direction`

**Decision:** Auto-bias enforces BTC trend direction ONLY when BTC 1h ADX > 25. Below that = bias "both" (chop regime, mean-rev free both directions).

**Why:**
Walk-forward (2026-05-09):

| Variant | OOS Net | PF | WR | Trades | Δ |
|---|---|---|---|---|---|
| Baseline (always both) | +$1,026 | 1.27 | 57.9% | 582 | --- |
| Always enforce | +$899 | 1.58 | 63.1% | 271 | -$127 |
| ADX > 20 enforce | +$794 | 1.36 | 59.5% | 351 | -$232 |
| **ADX > 25 enforce** ★ | **+$1,122** | **1.46** | **61.2%** | 405 | **+$96** |
| ADX > 30 enforce | +$1,012 | 1.37 | 59.8% | 440 | -$14 |

ADX > 25 = sweet spot. Strict enough to filter clear-trend regimes (where fading wrong direction = expensive), loose enough to keep edge in mid-strength trends.

Implementation: `_refresh_auto_bias()` in `agents/signal_agent.py` checks BTC 1h ADX. If ≤25, set bias to "both" (override trend signal). If >25, enforce trend direction (long/short/both).

**Effect during pump regime:**
- Before: All SELL setups fire even when BTC strongly trending up → cluster losses
- After: Bias = "long" during strong uptrend → SELL signals blocked, only oversold BUY allowed
- Saves cascade losses during overnight 04 WIB style cluster events.

---

## BTC Correlation Gate — `≤ 0.5% / 15m`

**Decision:** Skip alt entries when BTC's last closed 15m bar moved more than 0.5% in either direction.

**Why:**
Cascade days: BTC pumps/dumps drag all alts together regardless of mean-rev setup. Strong moves on BTC override symbol-level signals.

Walk-forward 90d / 36-symbol comparison (BTC max % per 15m bar):

| Threshold | OOS Net | PF | Trades | Δ vs no-gate |
|---|---|---|---|---|
| no gate | +$972 | 1.26 | 570 | --- |
| **≤ 0.5%** ★ | **+$1,161** | **1.33** | 556 | **+$188** |
| ≤ 0.75% | +$1,004 | 1.26 | 593 | -$8 |
| ≤ 1.0% | +$998 | 1.26 | 578 | -$14 |
| ≤ 1.5% | +$1,012 | 1.27 | 579 | $0 |

Tight threshold (0.5%) is sweet spot. Cuts only 14 trades (-2.5%) but lifts +$188 OOS by avoiding cascade days.

Demo phase rationale: this is the only validator applied for now (others — wick filter, time-of-day — would cut 25-44% of trades, slowing data collection). BTC corr is mechanism-level (cascade physics) not regime-specific, so robust against overfit.

Constants: `BTC_CORR_MAX_PCT = 0.5` in `core/rules.py`. Implemented in `_apply_btc_corr_gate()`.

---

## Cooldown After Loss — `60 min`

**Decision:** After a stop-loss closes a position, that symbol can't re-enter for 60 min.

**Why:**
- Originally 30 min — too short, same setup re-fired and lost again immediately
- 60 min = 4 bars on 15m → enough for the noise that caused the SL to dissipate
- Doesn't apply to TP/trailing/manual closes — only after a losing exit

---

## Direction Bias — `auto`

**Decision:** Bot tracks BTC's 1h trend and auto-sets bias to `long`/`short`/`both`.

**Why:**
- BTC trend up → favor longs (only allow BUY signals)
- BTC trend down → favor shorts (only allow SELL signals)
- BTC trend flat → both directions allowed
- Refreshes every signal_agent run

Prevents fighting the macro tide. Manual override available via `/bias <long|short|both>`.

---

## Stats Anchor — May 6, 2026 at 20:49 WIB

**Decision:** All `/stats`, `/today`, `/perf`, `/equity`, `/calendar` views are anchored to this checkpoint.

**Why:**
Set when serious config testing began. Pre-checkpoint trades (older config experiments) excluded from current performance metrics so the data reflects the current strategy, not legacy noise.

Stored as `stats_start_ts_ms` in `data/runtime.json`.
