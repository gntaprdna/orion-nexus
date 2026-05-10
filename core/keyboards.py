"""Inline keyboards for the Telegram bot.

Callback-data scheme:
  cmd:<name>    — run a command (status, positions, etc.)
  menu:<name>   — show a submenu
  lvl:<name>    — set strategy level
"""
from __future__ import annotations

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup


def main_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📂 Portfolio", callback_data="cmd:portfolio"),
            InlineKeyboardButton("📊 Status", callback_data="cmd:status"),
        ],
        [
            InlineKeyboardButton("📈 Stats", callback_data="cmd:stats"),
            InlineKeyboardButton("📍 Positions", callback_data="cmd:positions"),
        ],
        [
            InlineKeyboardButton("🗒 History", callback_data="cmd:history"),
            InlineKeyboardButton("📅 Today", callback_data="cmd:today"),
        ],
        [
            InlineKeyboardButton("📡 Scan", callback_data="cmd:signal"),
            InlineKeyboardButton("🔥 Heatmap", callback_data="cmd:heatmap"),
        ],
        [
            InlineKeyboardButton("📅 Calendar", callback_data="cmd:calendar"),
        ],
        [
            InlineKeyboardButton("⚙️ Strategy", callback_data="menu:strategy"),
            InlineKeyboardButton("⏸ Pause / ▶️ Resume", callback_data="cmd:pause_toggle"),
        ],
    ])


def strategy_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🦅 Scout", callback_data="lvl:scout"),
            InlineKeyboardButton("⚖️ Smart", callback_data="lvl:smart"),
            InlineKeyboardButton("🛡 Safe", callback_data="lvl:safe"),
        ],
        [InlineKeyboardButton("← Menu", callback_data="menu:main")],
    ])


def back_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("← Menu", callback_data="menu:main")],
    ])


def panic_kb() -> InlineKeyboardMarkup:
    """Quick-action buttons attached to scan/event messages — tap to run common
    operations without typing a command. Used for fills, scan summaries, etc."""
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📊 Status", callback_data="panic:status"),
            InlineKeyboardButton("📍 Pos", callback_data="panic:positions"),
            InlineKeyboardButton("🛑 Halt", callback_data="panic:halt"),
        ],
    ])


MENU_HEADER = (
    "🤖 <b>ONX Menu</b>\n"
    "<i>tap a button below or use slash commands</i>"
)


# ── Persistent reply keyboard (bottom bar) ─────────────────────────
# Maps button label → slash command name (without /)
REPLY_KB_MAP: dict[str, str] = {
    "📊 Status": "status",
    "📅 Today": "today",
    "📍 Positions": "positions",
    "❌ Close": "close",
    "📅 Calendar": "calendar",
    "📈 Stats": "stats",
    "📡 Signal": "signal",
    "ℹ️ Help": "help",
}


def reply_kb() -> ReplyKeyboardMarkup:
    """Persistent bottom keyboard — always visible, no need to type commands."""
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton("📊 Status"), KeyboardButton("📅 Today")],
            [KeyboardButton("📍 Positions"), KeyboardButton("❌ Close")],
            [KeyboardButton("📅 Calendar"), KeyboardButton("📈 Stats")],
            [KeyboardButton("📡 Signal"), KeyboardButton("ℹ️ Help")],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )
