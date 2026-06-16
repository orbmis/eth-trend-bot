#!/usr/bin/env python3
"""Phase 3 check: alerting end-to-end (entry, exit, rail, kill-switch, error).

Fires one of every alert type through the real Alerter so you can confirm they arrive
in Telegram. Sends nothing live to the exchange. Set TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID
in .env and [alerts].telegram_enabled = true first; otherwise alerts only log to stdout.

    python -m scripts.verify_alerts
"""
import logging
import sys
import time

from src.alerts import Alerter
from src.config import load_config

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-5s  %(message)s",
                    datefmt="%H:%M:%S", stream=sys.stdout)
log = logging.getLogger("verify_alerts")


def main() -> int:
    cfg = load_config()
    alerter = Alerter(cfg)
    log.info("Telegram enabled: %s", alerter.enabled)
    if not alerter.enabled:
        log.warning("Telegram NOT configured — alerts will only log below, not deliver.")

    log.info("Firing one of each alert type (with a TEST marker)...")
    alerter.send("🧪 verify_alerts: start of end-to-end alert test")
    time.sleep(0.5)
    alerter.entry(sz=0.05, px=1875.0, notional=93.75)
    time.sleep(0.5)
    alerter.exit(sz=0.05, px=1880.0)
    time.sleep(0.5)
    alerter.rail("per_trade_loss: uPnL -25.00 <= -25.00 (TEST)")
    time.sleep(0.5)
    alerter.kill("TEST kill-switch")
    time.sleep(0.5)
    alerter.error("TEST error path")

    log.info("Done. Confirm all six messages arrived in Telegram (if enabled).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
