"""
Uptime Sentinel - alerts.py
Handles all outbound alerting channels.
Currently implements Telegram Bot API.
Designed to be easily extended with Email, Slack, PagerDuty, etc.
"""

import logging
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Optional

import requests

logger = logging.getLogger("sentinel.alerts")


# ─── Abstract base for alert channels ─────────────────────────────────────────

class AlertChannel(ABC):
    """Abstract interface every alerting backend must implement."""

    @abstractmethod
    def send(self, message: str) -> bool:
        """Send a plain-text (or Markdown) message. Returns True on success."""
        ...


# ─── Telegram implementation ──────────────────────────────────────────────────

class TelegramChannel(AlertChannel):
    """
    Sends messages via the Telegram Bot API using MarkdownV2 formatting.

    Setup:
      1. Create a bot with @BotFather → get BOT_TOKEN
      2. Send a message to your bot, then call
         https://api.telegram.org/bot<token>/getUpdates to find your CHAT_ID
    """

    API_BASE = "https://api.telegram.org/bot{token}/sendMessage"
    TIMEOUT = 10

    def __init__(self, bot_token: str, chat_id: str):
        if not bot_token or not chat_id:
            raise ValueError("Telegram bot_token and chat_id must not be empty.")
        self._token = bot_token
        self._chat_id = chat_id
        self._url = self.API_BASE.format(token=bot_token)
        logger.info("TelegramChannel initialised (chat_id=%s)", chat_id)

    def send(self, message: str) -> bool:
        """POST message to Telegram. Returns True on HTTP 200 OK."""
        payload = {
            "chat_id": self._chat_id,
            "text": message,
            "parse_mode": "MarkdownV2",
            "disable_web_page_preview": True,
        }
        try:
            resp = requests.post(self._url, json=payload, timeout=self.TIMEOUT)
            if resp.status_code == 200:
                logger.debug("Telegram message sent successfully.")
                return True
            else:
                logger.error(
                    "Telegram API error %d: %s", resp.status_code, resp.text[:200]
                )
                return False
        except requests.exceptions.RequestException as e:
            logger.error("Failed to reach Telegram API: %s", e)
            return False


# ─── Message formatting ────────────────────────────────────────────────────────

_ESCAPE_CHARS = r"\_*[]()~`>#+-=|{}.!"


def _escape_md(text: str) -> str:
    """Escape special characters for Telegram MarkdownV2."""
    for ch in _ESCAPE_CHARS:
        text = text.replace(ch, f"\\{ch}")
    return text


def _format_down_alert(state, result) -> str:
    """
    Build a DOWN alert message.
    Example:
    🔴 *SERVICE DOWN*
    ━━━━━━━━━━━━━━━━━━━━
    📛 Service : My API
    🌐 Target  : https://api.example.com
    🕐 Time    : 2024-01-15 14:32:11 UTC
    ❌ Error   : Connection error: ...
    📊 Failures: 3 consecutive
    ━━━━━━━━━━━━━━━━━━━━
    """
    now = _escape_md(result.checked_at.strftime("%Y-%m-%d %H:%M:%S UTC"))
    name = _escape_md(state.name)
    target = _escape_md(state.target)
    error = _escape_md(str(result.error_message or "Unknown error"))
    failures = _escape_md(str(state.consecutive_failures))

    rt_line = ""
    if result.response_time_ms is not None:
        rt = _escape_md(f"{result.response_time_ms}ms")
        rt_line = f"\n⏱️ RT       : `{rt}`"

    code_line = ""
    if result.status_code:
        code_line = f"\n🔢 HTTP     : `{_escape_md(str(result.status_code))}`"

    return (
        f"🔴 *SERVICE DOWN*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📛 Service  : `{name}`\n"
        f"🌐 Target   : `{target}`\n"
        f"🕐 Time     : `{now}`\n"
        f"❌ Error    : {error}\n"
        f"📊 Failures : `{failures}` consecutive"
        f"{code_line}"
        f"{rt_line}\n"
        f"━━━━━━━━━━━━━━━━━━━━"
    )


def _format_recovery_alert(state, result, downtime_seconds: Optional[int]) -> str:
    """
    Build a RECOVERY alert message.
    """
    now = _escape_md(result.checked_at.strftime("%Y-%m-%d %H:%M:%S UTC"))
    name = _escape_md(state.name)
    target = _escape_md(state.target)

    dt_line = ""
    if downtime_seconds is not None:
        mins, secs = divmod(downtime_seconds, 60)
        hours, mins = divmod(mins, 60)
        if hours:
            dt_str = f"{hours}h {mins}m {secs}s"
        elif mins:
            dt_str = f"{mins}m {secs}s"
        else:
            dt_str = f"{secs}s"
        dt_line = f"\n⏳ Downtime : `{_escape_md(dt_str)}`"

    rt_line = ""
    if result.response_time_ms is not None:
        rt = _escape_md(f"{result.response_time_ms}ms")
        rt_line = f"\n⏱️ RT       : `{rt}`"

    return (
        f"✅ *SERVICE RECOVERED*\n"
        f"━━━━━━━━━━━━━━━━━━━━\n"
        f"📛 Service  : `{name}`\n"
        f"🌐 Target   : `{target}`\n"
        f"🕐 Time     : `{now}`"
        f"{dt_line}"
        f"{rt_line}\n"
        f"━━━━━━━━━━━━━━━━━━━━"
    )


# ─── Alert Manager ────────────────────────────────────────────────────────────

class AlertManager:
    """
    Central hub for dispatching alerts to one or more channels.
    Instantiated with the 'alerts' block from config.json.

    Responsible for:
      - Building channel instances from config
      - Formatting messages
      - Dispatching to every enabled channel
      - Logging alert outcomes
    """

    def __init__(self, alerts_config: dict):
        self._channels: list[AlertChannel] = []
        self._enabled = alerts_config.get("enabled", True)

        # ── Build Telegram channel ──────────────────────────────────────────
        tg_cfg = alerts_config.get("telegram", {})
        if tg_cfg.get("enabled", False):
            token = tg_cfg.get("bot_token", "")
            chat_id = tg_cfg.get("chat_id", "")
            if token and chat_id:
                try:
                    self._channels.append(TelegramChannel(token, chat_id))
                except ValueError as e:
                    logger.error("Could not init Telegram channel: %s", e)
            else:
                logger.warning(
                    "Telegram enabled but bot_token or chat_id missing in config."
                )

        if not self._channels:
            logger.warning(
                "AlertManager: no active alert channels configured. "
                "Alerts will be logged only."
            )

    # ── Public API ─────────────────────────────────────────────────────────

    def send_down_alert(self, state, result) -> None:
        """Format and dispatch a DOWN alert."""
        if not self._enabled:
            logger.info("Alerting disabled; skipping DOWN alert for %s", state.name)
            return

        message = _format_down_alert(state, result)
        self._dispatch(message, label=f"DOWN [{state.name}]")

    def send_recovery_alert(
        self, state, result, downtime_seconds: Optional[int] = None
    ) -> None:
        """Format and dispatch a RECOVERY alert."""
        if not self._enabled:
            logger.info("Alerting disabled; skipping RECOVERY alert for %s", state.name)
            return

        message = _format_recovery_alert(state, result, downtime_seconds)
        self._dispatch(message, label=f"RECOVERY [{state.name}]")

    # ── Internal helpers ───────────────────────────────────────────────────

    def _dispatch(self, message: str, label: str) -> None:
        """Send the message to every registered channel; log outcomes."""
        if not self._channels:
            logger.warning("[NO CHANNEL] Would have sent: %s", label)
            return

        for channel in self._channels:
            channel_name = type(channel).__name__
            try:
                success = channel.send(message)
                if success:
                    logger.info("Alert dispatched via %s: %s", channel_name, label)
                else:
                    logger.error("Alert FAILED via %s: %s", channel_name, label)
            except Exception as e:
                logger.exception(
                    "Unhandled error dispatching alert via %s: %s", channel_name, e
                )
