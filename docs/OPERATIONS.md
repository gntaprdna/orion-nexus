# ONX — Operations Guide

Daily reference for running the bot. All commands are Telegram unless noted.

---

## Quick Status Checks

| Command | Purpose |
|---|---|
| `/portfolio` | Full snapshot — equity, positions, today/week PnL |
| `/status` | Wallet balance + flags (paused/quiet/demo) |
| `/positions` | Open positions only |
| `/today` | Today's realized PnL summary |
| `/stats` | Multi-period stats (today / 7d / all) |
| `/monitor` | Rolling WR & strategy level info |
| `/heatmap` | All symbols at a glance |

## Performance Analysis

| Command | Purpose |
|---|---|
| `/perf` | Per-symbol PnL since checkpoint, paginated |
| `/equity` | Cumulative PnL line chart (PNG) |
| `/calendar` | Monthly heatmap (PNG) |
| `/history` | Last 10 closed PnL from Bybit |
| `/log` | Last 5 decisions made by bot |
| `/lessons` | Closed-trade lessons (for LLM context) |

## Pre-Trade Inspection

| Command | Purpose |
|---|---|
| `/scan <sym>` | Live indicators for one symbol |
| `/why <sym>` | Last decision + reasoning for a symbol |
| `/preview_close` | Show SL/TP distance for ALL open positions before closing |

## Control

| Command | Purpose |
|---|---|
| `/signal` | Run a scan now (don't wait for cron) |
| `/strategy <scout\|smart\|safe>` | Override strategy level |
| `/bias <long\|short\|both\|auto>` | Set direction filter |
| `/quiet` | Mute scan messages (entries/closes still notify) |
| `/loud` | Re-enable scan messages |
| `/pause` | Stop new entries (existing positions still managed) |
| `/resume` | Re-enable entries |

## Closing Positions

| Command | Purpose |
|---|---|
| `/close` (no args) | Show preview screen + confirm button before mass close |
| `/close <SYMBOL>` | Close one symbol immediately (skips preview) |
| `/halt` | Close all + pause (panic button) |

## Backtesting

| Command | Purpose |
|---|---|
| `/backtest` | Replay rules over recent candles (no args = 500 candles, current level) |
| `/backtest 8640` | 30 days at 15m on configured universe |
| `/backtest 17280` | 6 months max (cap) |
| `/backtest <SYM>` | One symbol only |
| `/backtest scout 8640` | Force a specific level + candles |

## Daily Auto-Digest

| Trigger | Time | Content |
|---|---|---|
| Morning brief | 08:00 WIB | Yesterday + 7-day avg + open positions |
| Evening recap | 22:00 WIB | Today + open going into night + BTC regime |

---

## Common Workflows

### Morning routine
1. Wait for 08:00 WIB auto-digest (no clicks needed)
2. If anything stands out, `/portfolio` for deeper detail
3. Continue with day

### Mid-day check
1. `/today` — quick PnL snapshot
2. `/positions` — what's open
3. `/perf` — which symbols are working

### Before manually closing
1. `/preview_close` — see SL/TP distance + trailing status
2. Decide: confirm or cancel
3. Tap inline button

### Monthly audit
1. `/calendar` — visual recap
2. `/perf` — per-symbol breakdown
3. (host-side) `python /tmp/onx_wf_15m_24.py` — re-run walk-forward on universe
4. Decide if symbol list needs rotation

### When bot does something unexpected
1. `/log` — last 5 decisions
2. `/why <sym>` — explanation for a specific symbol
3. `/scan <sym>` — current indicator state

### Stress event (BTC dumping fast)
1. `/halt` — close all + pause
2. Wait for the move to settle
3. `/resume` — re-enable when ready

---

## Notification Reference

### Bot-initiated close (`close_msg`)
```
✅ STX  short closed  $+6.20  (+3.20%)
   exit @ $0.2628  ·  ⚡ hard TP
   ✓ filled
```
Bot's order_agent decided to close. Reason in the ⚡ line.

### Bybit-side close (`reconciled_close_msg`)
```
✅ GALA  short closed  $+6.72  (+3.37%)
   exit @ $0.003730  ·  ⚡ Bybit-side (trail/TP/SL)
```
Server-side stop fired. Bot found out during next reconciliation (0–15 min lag).

### Multi-close digest
```
✅ 3 positions closed  (Bybit-side, reconciled)
   net: $+12.53

   ✅ GALA       short  $+6.72
   ✅ AVAX        long  $+6.50
   ❌ BCH         long  -$0.69
```
Multiple positions closed in the same reconciliation window.

### Break-even lock
```
🔒 SL moved to break-even  (loss-proofed)
   🟢 LINK long  ·  +0.85% locked at entry
```
Position crossed +0.75% — SL moved from -3% to entry. Position is now loss-proof.

### Scan summary (combined)
```
📡 Scan  ·  1 filled  ·  2 blocked  ·  21 no-signal

🔴 1000FLOKI  SELL  @ $0.0276
   ✓ filled  ·  14,792  (≈$408)
   RSI 68  ·  Stoch 98  ·  ADX 25  ·  ↗ up  ·  vol 0.3×
```
Per scan, shows what fired, what was blocked, what had no signal.

### Auto-bias change
```
🔄 Auto-bias  ·  BTC 1h trend up
   ↔️ both → 🟢 long
```
BTC's 1h trend changed → bot adjusted direction filter.

### Daily loss circuit breaker
```
🚨 Daily loss limit hit
   today: $-115.40  (-10.31% of equity)
   limit: -10.0%
   auto-paused — /resume when ready
```
Cap tripped. Bot paused to prevent cascade losses.

---

## Restart Procedure

If you need to restart the bot manually:

```bash
PID=$(pgrep -f "^.venv/bin/python main\.py$" | head -1)
kill -TERM $PID
# wait 2-10s for graceful shutdown
sleep 5
setsid .venv/bin/python main.py >> /tmp/onx.log 2>&1 < /dev/null &
disown
```

Verify ready: `grep "ONX ready" /tmp/onx.log | tail -1`

Telegram will receive an "🟢 ONX online" message once startup completes.

---

## Data Storage

| File | Purpose | Reset by |
|---|---|---|
| `data/runtime.json` | Pause flag, bias, stats checkpoint, quiet flag | `/reset_stats` (clears checkpoint) |
| `data/positions.json` | Local open-time + BE-locked tracker | startup sync, on close |
| `data/lessons.json` | Closed-trade lessons (for LLM prompts) | `/reset_stats` (wipes file) |
| `data/decision-log.json` | All decisions made by bot | manual delete only |
| `data/strategy.json` | Current strategy level | `/strategy` command |
| `config/user-config.json` | All settings | manual edit + restart |
| `/tmp/onx.log` | Process log (stdout) | rotates per restart |

---

## Common Issues

### Bot not firing entries
1. Check `/status` — paused?
2. Check `/positions` — at maxPositions cap?
3. Check `/scan <sym>` — does any symbol meet RSI extreme + Stoch + ADX?
4. Maybe just a quiet market — wait 1–2 hours

### Telegram messages timing out
- Indonesian ISP routing flakiness, usually transient
- Bot caught it, just retry the command
- Persistent? Check `/tmp/onx.log` for `TimedOut` patterns

### `fetch_closed_pnl failed` warnings
- Bybit demo API blip, harmless
- Reconciliation skips this cycle, picks up next cycle (15 min later)

### Stale-close fired on a fresh position
- This was a bug from CCXT's unreliable timestamp — fixed via `memory/positions.py` local tracker
- If it recurs, check `data/positions.json` for the symbol's recorded ts

### "I forgot to /resume"
- Auto-resume not built. Manual `/resume` required after `/pause` or `/halt`
- Future: `/snooze 2h` would auto-resume

---

## Configuration Quick Reference

See `CONFIG.md` (TODO) or `config/user-config.json` directly.

Key settings:
- `symbols`: 36 curated tickers
- `timeframe`: `15m` (do not change without re-walk-forward)
- `tradeAmountUsdt`: $500 per position
- `leverage`: 10× (don't exceed 25× — would liq before -3% SL)
- `stopLossPct`: -3
- `takeProfitPct`: 3 (with trailing on, hard TP not placed)
- `useTrailingStop`: true
- `trailingActivatePct`: 1.5
- `trailingDistancePct`: 0.75
- `breakEvenAt`: 0.75
- `maxHoldMinutes`: 240 (4h)
- `cooldownMinutesAfterLoss`: 60
- `dailyMaxLossPct`: -10
- `maxPositions`: 7
- `signalIntervalMin`: 15
- `manageIntervalMin`: 15
- `autoSwitchStrategy`: false
