"""Telegram alerts via the raw Bot API (requests).

Alerts fire on: entry, exit, every rail trip, kill-switch, and errors. Sending must
never crash the trading loop — all failures are swallowed and logged. If Telegram is
disabled or unconfigured, alerts log to stdout only.
"""
from __future__ import annotations

import logging

import requests

from src.config import Config

log = logging.getLogger("alerts")


class Alerter:
    def __init__(self, cfg: Config):
        self.enabled = (
            cfg.alerts.telegram_enabled
            and bool(cfg.secrets.telegram_bot_token)
            and bool(cfg.secrets.telegram_chat_id)
        )
        self.token = cfg.secrets.telegram_bot_token
        self.chat_id = cfg.secrets.telegram_chat_id

    def send(self, text: str) -> None:
        log.info("ALERT: %s", text)
        if not self.enabled:
            return
        try:
            requests.post(
                f"https://api.telegram.org/bot{self.token}/sendMessage",
                json={"chat_id": self.chat_id, "text": text},
                timeout=10,
            )
        except Exception:  # never let an alert failure break the loop
            log.exception("Failed to send Telegram alert")

    # --- semantic helpers ---
    def entry(self, sz: float, px: float, notional: float) -> None:
        self.send(f"🟢 ENTRY long {sz} ETH @ ~{px:.2f} (~${notional:.0f})")

    def exit(self, sz: float, px: float) -> None:
        self.send(f"🔴 EXIT close {sz} ETH @ ~{px:.2f}")

    def rail(self, breach: str) -> None:
        self.send(f"⚠️ RAIL TRIPPED: {breach}")

    def kill(self, reason: str) -> None:
        self.send(f"🛑 KILL-SWITCH SET: {reason}. Flattened + halted until cleared.")

    def error(self, detail: str) -> None:
        self.send(f"❗ ERROR: {detail}")
