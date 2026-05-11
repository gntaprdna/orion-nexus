"""Bybit wrapper via CCXT. Handles demo mode and DRY_RUN gating on writes."""
from __future__ import annotations

import logging
import time
from typing import Any

import ccxt


log = logging.getLogger(__name__)


class Exchange:
    def __init__(self, settings: Any) -> None:
        self._s = settings
        self.client = ccxt.bybit({
            "apiKey": settings.bybit_api_key,
            "secret": settings.bybit_api_secret,
            "enableRateLimit": True,
            "options": {
                "defaultType": "spot" if settings.trading_mode == "spot" else "swap",
            },
        })
        if settings.bybit_demo:
            self.client.enable_demo_trading(True)
            log.info("Bybit DEMO mode enabled")

        if settings.trading_mode != "spot" and settings.leverage > 1:
            self._load_markets_with_retry()
            for sym in settings.symbols:
                try:
                    self.client.set_leverage(settings.leverage, sym)
                    log.info("set_leverage %sx for %s", settings.leverage, sym)
                except Exception as e:
                    msg = str(e).lower()
                    if "leverage not modified" in msg or "110043" in msg:
                        continue
                    log.warning("set_leverage failed for %s: %s", sym, e)

    def _retry(self, fn, *args, **kwargs):
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                return fn(*args, **kwargs)
            except Exception as e:
                last_err = e
                if attempt < 2:
                    time.sleep(0.5 * (attempt + 1))
        assert last_err is not None
        raise last_err

    def _load_markets_with_retry(self) -> None:
        try:
            self._retry(self.client.load_markets)
        except Exception as e:
            log.warning("load_markets failed after retries: %s", e)

    # ----- reads -----
    def fetch_ohlcv(self, symbol: str, limit: int = 200, timeframe: str | None = None) -> list[list[float]]:
        tf = timeframe or self._s.timeframe
        return self._retry(self.client.fetch_ohlcv, symbol, tf, limit=limit)

    def fetch_ohlcv_paginated(self, symbol: str, target: int, timeframe: str | None = None) -> list[list[float]]:
        """Fetch up to `target` candles by paginating Bybit's 1000-per-call limit."""
        if target <= 1000:
            return self.fetch_ohlcv(symbol, limit=target, timeframe=timeframe)
        tf = timeframe or self._s.timeframe
        tf_ms = int(self.client.parse_timeframe(tf) * 1000)
        now_ms = int(time.time() * 1000)
        start_ms = now_ms - target * tf_ms

        all_candles: list[list[float]] = []
        cursor = start_ms
        while len(all_candles) < target:
            try:
                batch = self._retry(
                    self.client.fetch_ohlcv, symbol, tf, since=cursor, limit=1000,
                )
            except Exception as e:
                log.warning("paginated fetch %s @%s: %s", symbol, cursor, e)
                break
            if not batch:
                break
            if all_candles and batch[0][0] <= all_candles[-1][0]:
                batch = [b for b in batch if b[0] > all_candles[-1][0]]
            if not batch:
                break
            all_candles.extend(batch)
            if len(batch) < 1000:
                break
            cursor = batch[-1][0] + tf_ms
        return all_candles[-target:]

    def fetch_ticker(self, symbol: str) -> dict[str, Any]:
        return self._retry(self.client.fetch_ticker, symbol)

    def fetch_balance(self) -> dict[str, Any]:
        return self._retry(self.client.fetch_balance)

    def fetch_closed_pnl(self, limit: int = 50) -> list[dict[str, Any]]:
        """Realized PnL per closed position from Bybit V5. Most-recent first."""
        try:
            r = self._retry(
                self.client.privateGetV5PositionClosedPnl,
                {"category": "linear", "limit": min(limit, 100)},
            )
        except Exception as e:
            log.warning("fetch_closed_pnl failed: %s", e)
            return []
        items = r.get("result", {}).get("list", []) or []
        out = []
        for it in items:
            try:
                close_side = it.get("side")  # closing direction
                position_side = "short" if close_side == "Buy" else "long"
                out.append({
                    "ts_ms": int(it.get("updatedTime") or 0),
                    "symbol": it.get("symbol", ""),
                    "side": position_side,
                    "qty": float(it.get("qty") or 0),
                    "entry": float(it.get("avgEntryPrice") or 0),
                    "exit": float(it.get("avgExitPrice") or 0),
                    "pnl": float(it.get("closedPnl") or 0),
                })
            except Exception:
                continue
        return out

    def _parse_closed_pnl_items(self, items: list[dict]) -> list[dict[str, Any]]:
        rows = []
        for it in items:
            try:
                close_side = it.get("side")
                position_side = "short" if close_side == "Buy" else "long"
                rows.append({
                    "ts_ms": int(it.get("updatedTime") or 0),
                    "symbol": it.get("symbol", ""),
                    "side": position_side,
                    "qty": float(it.get("qty") or 0),
                    "entry": float(it.get("avgEntryPrice") or 0),
                    "exit": float(it.get("avgExitPrice") or 0),
                    "pnl": float(it.get("closedPnl") or 0),
                })
            except Exception:
                continue
        return rows

    def fetch_closed_pnl_range(self, start_ms: int, end_ms: int) -> list[dict[str, Any]]:
        """Paginated closedPnl between start_ms and end_ms.

        Bybit V5 caps each query to 7-day windows, so we chunk automatically.
        """
        WEEK_MS = 7 * 24 * 3600 * 1000
        all_rows: list[dict[str, Any]] = []
        chunk_start = start_ms

        while chunk_start < end_ms:
            chunk_end = min(chunk_start + WEEK_MS - 1, end_ms)
            cursor: str | None = None
            for _ in range(20):
                params: dict[str, Any] = {
                    "category": "linear",
                    "limit": 100,
                    "startTime": str(chunk_start),
                    "endTime": str(chunk_end),
                }
                if cursor:
                    params["cursor"] = cursor
                try:
                    r = self._retry(self.client.privateGetV5PositionClosedPnl, params)
                except Exception as e:
                    log.warning("fetch_closed_pnl_range: %s", e)
                    break
                result = r.get("result", {})
                items = result.get("list", []) or []
                all_rows.extend(self._parse_closed_pnl_items(items))
                cursor = result.get("nextPageCursor")
                if not cursor or len(items) < 100:
                    break
            chunk_start = chunk_end + 1
        return all_rows

    def fetch_unified_wallet(self) -> dict[str, Any]:
        try:
            r = self._retry(
                self.client.privateGetV5AccountWalletBalance,
                {"accountType": "UNIFIED"},
            )
        except Exception as e:
            return {"error": f"{type(e).__name__}: {e}", "coins": []}
        rows = r.get("result", {}).get("list", [])
        if not rows:
            return {"totalEquity": 0.0, "totalWalletBalance": 0.0, "coins": []}
        row = rows[0]
        coins = []
        for c in row.get("coin", []):
            wallet = float(c.get("walletBalance") or 0)
            if wallet > 0:
                coins.append({
                    "coin": c["coin"],
                    "wallet": wallet,
                    "equity": float(c.get("equity") or 0),
                    "usd_value": float(c.get("usdValue") or 0),
                })
        return {
            "totalEquity": float(row.get("totalEquity") or 0),
            "totalWalletBalance": float(row.get("totalWalletBalance") or 0),
            "totalAvailableBalance": float(row.get("totalAvailableBalance") or 0),
            "coins": sorted(coins, key=lambda c: -c["usd_value"]),
        }

    def fetch_positions(self) -> list[dict[str, Any]]:
        if self._s.trading_mode == "spot":
            bal = self.fetch_balance()
            positions = []
            for sym in self._s.symbols:
                base = sym.split("/")[0]
                qty = float(bal.get(base, {}).get("free", 0) or 0)
                if qty <= 0:
                    continue
                try:
                    tk = self.fetch_ticker(sym)
                    mark = tk.get("last")
                except Exception:
                    mark = None
                positions.append({
                    "symbol": sym,
                    "side": "long",
                    "contracts": qty,
                    "entryPrice": None,
                    "markPrice": mark,
                    "unrealizedPnl": None,
                })
            return positions
        raw = self._retry(self.client.fetch_positions)
        # Manage any open position, even if its symbol is no longer in config.
        # Lets the bot wind down orphans from a previous universe cleanly.
        return [p for p in raw if float(p.get("contracts") or 0) > 0]

    # ----- writes (DRY_RUN aware) -----
    def _sl_tp_params(self, symbol: str, side: str) -> dict[str, Any]:
        """Stop-loss (always) + take-profit (only when trailing is off).

        Trailing stop must be attached AFTER fill via set-trading-stop endpoint —
        Bybit V5 doesn't accept it on the entry order.
        """
        if self._s.trading_mode == "spot":
            return {}
        try:
            ref = float(self.fetch_ticker(symbol).get("last") or 0)
        except Exception as e:
            log.warning("could not fetch ref price for SL/TP on %s: %s", symbol, e)
            return {}
        if ref <= 0:
            return {}

        sl_pct = self._s.stop_loss_pct
        if side == "long":
            sl = ref * (1 + sl_pct / 100)
        else:
            sl = ref * (1 - sl_pct / 100)
        params: dict[str, Any] = {
            "stopLoss": float(self.client.price_to_precision(symbol, sl)),
        }

        if not self._s.use_trailing_stop:
            tp_pct = self._s.take_profit_pct
            if side == "long":
                tp = ref * (1 + tp_pct / 100)
            else:
                tp = ref * (1 - tp_pct / 100)
            params["takeProfit"] = float(self.client.price_to_precision(symbol, tp))

        return params

    def set_stop_loss_be(self, symbol: str, entry_price: float) -> bool:
        """Move SL to break-even (entry price) for an existing position.
        Returns True on success, False otherwise."""
        if self._s.dry_run or self._s.trading_mode == "spot":
            return False
        bybit_sym = symbol.replace("/", "").split(":")[0]
        try:
            self.client.privatePostV5PositionTradingStop({
                "category": "linear",
                "symbol": bybit_sym,
                "stopLoss": str(self.client.price_to_precision(symbol, entry_price)),
                "tpslMode": "Full",
            })
            log.info("SL moved to BE for %s @ %s", symbol, entry_price)
            return True
        except Exception as e:
            log.warning("set_stop_loss_be failed for %s: %s", symbol, e)
            return False

    def _attach_trailing(self, symbol: str, side: str) -> None:
        """Bybit V5 set-trading-stop — attach trailing stop after position is open."""
        if not self._s.use_trailing_stop or self._s.trading_mode == "spot":
            return
        try:
            ref = float(self.fetch_ticker(symbol).get("last") or 0)
        except Exception:
            return
        if ref <= 0:
            return
        activate_pct = self._s.trailing_activate_pct
        trail_pct = self._s.trailing_distance_pct
        if side == "long":
            activate = ref * (1 + activate_pct / 100)
        else:
            activate = ref * (1 - activate_pct / 100)
        trail = ref * trail_pct / 100
        bybit_sym = symbol.replace("/", "").split(":")[0]
        try:
            self.client.privatePostV5PositionTradingStop({
                "category": "linear",
                "symbol": bybit_sym,
                "trailingStop": str(self.client.price_to_precision(symbol, trail)),
                "activePrice": str(self.client.price_to_precision(symbol, activate)),
                "tpslMode": "Full",
            })
        except Exception as e:
            log.warning("set_trading_stop failed for %s: %s", symbol, e)

    def market_buy(self, symbol: str, qty: float) -> dict[str, Any]:
        if self._s.dry_run:
            log.info("[DRY_RUN] market_buy %s %s", qty, symbol)
            return {"dryRun": True, "side": "buy", "amount": qty, "symbol": symbol}
        params = self._sl_tp_params(symbol, "long")
        result = self.client.create_market_buy_order(symbol, qty, params=params)
        self._attach_trailing(symbol, "long")
        # Track open time locally — CCXT position.timestamp is unreliable.
        try:
            from memory.positions import record_open
            entry = float((result.get("info") or {}).get("avgPrice") or 0) or float(self.fetch_ticker(symbol).get("last") or 0)
            record_open(symbol, "long", qty, entry)
            log.info("ENTRY FILLED: BUY %s qty=%s entry=%s", symbol, qty, entry)
        except Exception as e:
            log.warning("record_open failed for %s: %s", symbol, e)
        return result

    def market_sell(self, symbol: str, qty: float) -> dict[str, Any]:
        if self._s.dry_run:
            log.info("[DRY_RUN] market_sell %s %s", qty, symbol)
            return {"dryRun": True, "side": "sell", "amount": qty, "symbol": symbol}
        params = self._sl_tp_params(symbol, "short")
        result = self.client.create_market_sell_order(symbol, qty, params=params)
        self._attach_trailing(symbol, "short")
        try:
            from memory.positions import record_open
            entry = float((result.get("info") or {}).get("avgPrice") or 0) or float(self.fetch_ticker(symbol).get("last") or 0)
            record_open(symbol, "short", qty, entry)
            log.info("ENTRY FILLED: SELL %s qty=%s entry=%s", symbol, qty, entry)
        except Exception as e:
            log.warning("record_open failed for %s: %s", symbol, e)
        return result

    def close_position(self, position: dict[str, Any]) -> dict[str, Any]:
        side = position.get("side")
        qty = float(position.get("contracts") or 0)
        symbol = position.get("symbol")
        if not symbol or qty <= 0:
            return {"skipped": "no qty or symbol"}
        if self._s.dry_run:
            log.info("[DRY_RUN] close %s %s qty=%s", side, symbol, qty)
            return {"dryRun": True, "close": side, "amount": qty, "symbol": symbol}
        params = {"reduceOnly": True} if self._s.trading_mode != "spot" else {}
        if side == "long":
            r = self.client.create_market_sell_order(symbol, qty, params=params)
        else:
            r = self.client.create_market_buy_order(symbol, qty, params=params)
        # Drop from local tracking on close
        try:
            from memory.positions import record_close
            record_close(symbol)
        except Exception as e:
            log.warning("record_close failed for %s: %s", symbol, e)
        return r

    def quantity_for_usdt(self, symbol: str, usdt_amount: float) -> float:
        tk = self.fetch_ticker(symbol)
        price = float(tk.get("last") or 0)
        if price <= 0:
            return 0.0
        qty = usdt_amount / price
        market = self.client.markets.get(symbol) or {}
        min_qty = ((market.get("limits") or {}).get("amount") or {}).get("min") or 0
        if min_qty and qty < min_qty:
            log.warning(
                "%s: $%.2f buys %.6f, below Bybit min %.6f (≈$%.2f)",
                symbol, usdt_amount, qty, min_qty, min_qty * price,
            )
            return 0.0
        return float(self.client.amount_to_precision(symbol, qty))
