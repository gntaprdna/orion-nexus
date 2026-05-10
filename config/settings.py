"""Settings: merge .env and config/user-config.json into one typed object."""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import List

from dotenv import load_dotenv


ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _int_list(name: str) -> List[int]:
    raw = os.getenv(name, "")
    return [int(x) for x in raw.split(",") if x.strip()]


@dataclass
class Settings:
    bybit_api_key: str
    bybit_api_secret: str
    bybit_demo: bool

    openrouter_api_key: str
    openrouter_base_url: str

    telegram_bot_token: str
    telegram_chat_id: str
    telegram_allowed_user_ids: List[int]

    dry_run: bool
    log_level: str

    symbols: List[str]
    timeframe: str
    trading_mode: str
    trade_amount_usdt: float
    leverage: int
    stop_loss_pct: float
    take_profit_pct: float
    use_trailing_stop: bool
    trailing_activate_pct: float
    trailing_distance_pct: float
    cooldown_minutes_after_loss: int
    daily_max_loss_pct: float
    higher_timeframe: str
    max_positions: int
    max_hold_minutes: int
    break_even_at: float
    auto_switch_strategy: bool
    signal_interval_min: int
    manage_interval_min: int
    screening_model: str
    management_model: str
    general_model: str

    @classmethod
    def load(cls) -> "Settings":
        cfg_path = ROOT / "config" / "user-config.json"
        cfg = json.loads(cfg_path.read_text()) if cfg_path.exists() else {}
        symbols = cfg.get("symbols")
        if not symbols:
            single = cfg.get("symbol")
            symbols = [single] if single else ["BTC/USDT"]
        return cls(
            bybit_api_key=os.getenv("BYBIT_API_KEY", ""),
            bybit_api_secret=os.getenv("BYBIT_API_SECRET", ""),
            bybit_demo=_bool("BYBIT_DEMO", True),
            openrouter_api_key=os.getenv("OPENROUTER_API_KEY", ""),
            openrouter_base_url=os.getenv(
                "OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"
            ),
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
            telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", ""),
            telegram_allowed_user_ids=_int_list("TELEGRAM_ALLOWED_USER_IDS"),
            dry_run=_bool("DRY_RUN", True),
            log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
            symbols=symbols,
            timeframe=cfg.get("timeframe", "5m"),
            trading_mode=cfg.get("tradingMode", "spot"),
            trade_amount_usdt=float(cfg.get("tradeAmountUsdt", 10)),
            leverage=int(cfg.get("leverage", 1)),
            stop_loss_pct=float(cfg.get("stopLossPct", -3)),
            take_profit_pct=float(cfg.get("takeProfitPct", 5)),
            use_trailing_stop=bool(cfg.get("useTrailingStop", False)),
            trailing_activate_pct=float(cfg.get("trailingActivatePct", 1.0)),
            trailing_distance_pct=float(cfg.get("trailingDistancePct", 0.5)),
            cooldown_minutes_after_loss=int(cfg.get("cooldownMinutesAfterLoss", 0)),
            daily_max_loss_pct=float(cfg.get("dailyMaxLossPct", 0)),
            higher_timeframe=cfg.get("higherTimeframe", ""),
            max_positions=int(cfg.get("maxPositions", 10)),
            max_hold_minutes=int(cfg.get("maxHoldMinutes", 0)),
            break_even_at=float(cfg.get("breakEvenAt", 0)),
            auto_switch_strategy=bool(cfg.get("autoSwitchStrategy", False)),
            signal_interval_min=int(cfg.get("signalIntervalMin", 30)),
            manage_interval_min=int(cfg.get("manageIntervalMin", 10)),
            screening_model=cfg.get(
                "screeningModel", "google/gemini-2.0-flash-exp:free"
            ),
            management_model=cfg.get(
                "managementModel", "meta-llama/llama-3.3-70b-instruct:free"
            ),
            general_model=cfg.get("generalModel", "deepseek/deepseek-r1:free"),
        )


settings = Settings.load()

# Track config file mtime for hot-reload
_config_mtime: float = 0.0
try:
    _config_mtime = (ROOT / "config" / "user-config.json").stat().st_mtime
except Exception:
    pass


def reload_settings() -> dict | None:
    """Re-read user-config.json if changed; mutate `settings` in place for
    safe-reloadable fields. Returns dict of changed fields, or None if no change.

    Skipped (require restart): timeframe, signalIntervalMin, manageIntervalMin,
    tradingMode (would need scheduler/exchange reconfig).
    """
    global _config_mtime
    cfg_path = ROOT / "config" / "user-config.json"
    if not cfg_path.exists():
        return None
    try:
        mtime = cfg_path.stat().st_mtime
    except Exception:
        return None
    if mtime <= _config_mtime:
        return None

    try:
        cfg = json.loads(cfg_path.read_text())
    except Exception:
        return None

    changed: dict = {}
    safe_map = {
        "symbols": ("symbols", lambda v: list(v)),
        "tradeAmountUsdt": ("trade_amount_usdt", float),
        "leverage": ("leverage", int),
        "stopLossPct": ("stop_loss_pct", float),
        "takeProfitPct": ("take_profit_pct", float),
        "useTrailingStop": ("use_trailing_stop", bool),
        "trailingActivatePct": ("trailing_activate_pct", float),
        "trailingDistancePct": ("trailing_distance_pct", float),
        "cooldownMinutesAfterLoss": ("cooldown_minutes_after_loss", int),
        "dailyMaxLossPct": ("daily_max_loss_pct", float),
        "maxPositions": ("max_positions", int),
        "maxHoldMinutes": ("max_hold_minutes", int),
        "breakEvenAt": ("break_even_at", float),
        "autoSwitchStrategy": ("auto_switch_strategy", bool),
        "screeningModel": ("screening_model", str),
        "managementModel": ("management_model", str),
        "generalModel": ("general_model", str),
        "higherTimeframe": ("higher_timeframe", str),
    }
    for json_key, (attr, caster) in safe_map.items():
        if json_key not in cfg:
            continue
        new_val = caster(cfg[json_key])
        old_val = getattr(settings, attr)
        if new_val != old_val:
            setattr(settings, attr, new_val)
            changed[attr] = (old_val, new_val)

    _config_mtime = mtime
    return changed if changed else {}
