#!/usr/bin/env python3
"""Phase 3 check: agent-wallet revocation.

Run this AFTER you revoke the bot's agent wallet on the Hyperliquid app
(app.hyperliquid-testnet.xyz/API). It attempts a tiny resting limit order far from mid
(so it can never fill) and reports whether the exchange accepted or rejected it:

  - rejected  -> revocation CONFIRMED (the agent can no longer sign orders). PASS.
  - accepted  -> agent is STILL ACTIVE (not revoked). The order is cancelled immediately.

    python -m scripts.verify_revocation

Testnet only. No position is ever opened (the order rests far below mid).
"""
import logging
import sys

from src.config import load_config
from src.exchange_client import ExchangeClient, order_error, parse_fill

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-5s  %(message)s",
                    datefmt="%H:%M:%S", stream=sys.stdout)
log = logging.getLogger("verify_revocation")


def main() -> int:
    cfg = load_config()
    if not cfg.exchange.is_testnet:
        log.error("Testnet only.")
        return 2
    client = ExchangeClient(cfg)

    mid = float(client.asset_ctx()["midPx"])
    px = client.round_price(mid * 0.5)          # 50% below mid: never fills
    sz = client.round_size(12.0 / px)            # ~$12 notional, above min order value
    log.info("Probing with a resting BUY limit sz=%s @ %s (mid=%.2f)", sz, px, mid)

    resp = client.place_limit(is_buy=True, sz=sz, px=px)
    log.info("order response: %s", resp)
    err = order_error(resp)

    if err is not None:
        log.info("RESULT: order REJECTED (%s)", err)
        log.info("PASS — revocation confirmed: the agent can no longer place orders.")
        return 0

    # Accepted -> agent still active. Clean up the resting order.
    fill = parse_fill(resp)
    oid = fill["oid"] if fill else None
    if oid is None:
        try:
            oid = int(resp["response"]["data"]["statuses"][0]["resting"]["oid"])
        except (KeyError, TypeError, IndexError):
            oid = None
    if oid is not None:
        log.info("Cancelling probe order oid=%s", oid)
        log.info("cancel response: %s", client.cancel(oid))
    log.warning("RESULT: order ACCEPTED — agent is STILL ACTIVE (not revoked). FAIL.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
