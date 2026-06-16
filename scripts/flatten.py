#!/usr/bin/env python3
"""Manual emergency flatten + halt.

Closes any open ETH position and LATCHES the kill-switch so the loop stays flat and
halted until manually cleared (scripts/clear_kill.py). Run from the repo root:

    python -m scripts.flatten
"""
import logging
import sys
import time

import time as _time

from src.alerts import Alerter
from src.config import load_config
from src.exchange_client import ExchangeClient
from src.reconcile import record_market_action
from src.store import Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-5s  %(message)s",
                    datefmt="%H:%M:%S", stream=sys.stdout)
log = logging.getLogger("flatten")


def main() -> int:
    cfg = load_config()
    client = ExchangeClient(cfg)
    store = Store()
    alerter = Alerter(cfg)

    szi = client.position_szi()
    log.info("Current ETH position szi=%s", szi)
    if abs(szi) > 1e-9:
        mark = float(client.asset_ctx()["markPx"])
        resp = client.market_close()
        log.info("market_close response: %s", resp)
        ok, sz, px = record_market_action(
            store, resp, int(_time.time() * 1000), "sell", "market_close", abs(szi), mark
        )
        if not ok:
            alerter.error(f"manual flatten: market_close failed: {resp}")
            log.error("market_close FAILED — kill-switch NOT set; investigate.")
            return 1
        alerter.exit(sz, px)
        time.sleep(1.0)
        log.info("Position after close: szi=%s", client.position_szi())
    else:
        log.info("Already flat.")

    store.set_kill_switch(True, "manual flatten")
    alerter.kill("manual flatten")
    log.info("Kill-switch LATCHED. Loop will stay halted until cleared.")
    store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
