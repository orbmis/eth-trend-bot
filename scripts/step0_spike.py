#!/usr/bin/env python3
"""
Step 0 gating spike — eth-trend-bot.

Proves the auth -> order -> reconcile path end-to-end on Hyperliquid TESTNET,
before any strategy logic exists. See BUILD_BRIEF.md §5 Step 0.

Acceptance criteria (all six must pass):
  1. Construct Info + Exchange with the AGENT key; read user_state for the MAIN
     address successfully.
  2. Pull ETH 1h candles and print the last few closes.
  3. Place a tiny resting limit order far from mid; confirm it appears in open
     orders; cancel it; confirm it's gone.
  4. Place a tiny market order; confirm the fill appears in user_state.
  5. market_close to flatten; confirm position is zero.
  6. Everything logged to stdout.

This script holds NO LLM logic. Testnet only. Account reads use the MAIN wallet
address, never the agent address (querying with the agent returns empty).

SDK note (verified against installed hyperliquid-python-sdk 0.24.0):
  - candles method is `candles_snapshot(name, interval, startTime, endTime)`
    (the brief's `candle_snapshot` name is stale).
"""

import logging
import os
import sys
import time
from pathlib import Path

from eth_account import Account
from hyperliquid.exchange import Exchange
from hyperliquid.info import Info
from hyperliquid.utils import constants

REPO_ROOT = Path(__file__).resolve().parent.parent
COIN = "ETH"
INTERVAL = "1h"
TARGET_NOTIONAL_USD = 12.0  # tiny, but above Hyperliquid's ~$10 min order value
LEVERAGE = 2

log = logging.getLogger("step0")


# --------------------------------------------------------------------------- #
# Setup helpers
# --------------------------------------------------------------------------- #
def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-5s  %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )


def load_env() -> dict:
    """Minimal .env loader (no python-dotenv dependency for Step 0)."""
    env = dict(os.environ)
    env_file = REPO_ROOT / ".env"
    if env_file.exists():
        for raw in env_file.read_text().splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, val = line.partition("=")
            env.setdefault(key.strip(), val.strip())
    return env


def require(env: dict, key: str) -> str:
    val = env.get(key)
    if not val or val.startswith("0x...") or val.endswith("..."):
        log.error("Missing required env var %s. Populate .env (see .env.example).", key)
        sys.exit(2)
    return val


def round_size(sz: float, sz_decimals: int) -> float:
    return round(sz, sz_decimals)


def round_price(px: float, sz_decimals: int) -> float:
    """Hyperliquid perp price: <=5 significant figures and <= (6 - szDecimals)
    decimal places."""
    sig = float(f"{px:.5g}")
    return round(sig, 6 - sz_decimals)


def get_eth_meta(info: Info) -> tuple[int, int]:
    """Return (asset_index, sz_decimals) for ETH from meta()."""
    meta = info.meta()
    for idx, asset in enumerate(meta["universe"]):
        if asset["name"] == COIN:
            return idx, int(asset["szDecimals"])
    raise RuntimeError(f"{COIN} not found in meta universe")


def eth_position_size(info: Info, address: str) -> float:
    """Signed ETH position size (szi) from user_state; 0.0 if flat."""
    state = info.user_state(address)
    for ap in state.get("assetPositions", []):
        pos = ap["position"]
        if pos["coin"] == COIN:
            return float(pos["szi"])
    return 0.0


def ok(resp) -> bool:
    """True if a Hyperliquid action response is status=ok."""
    return isinstance(resp, dict) and resp.get("status") == "ok"


def extract_oid(resp) -> int | None:
    """Pull the oid of a resting order out of a bulk_orders response."""
    try:
        statuses = resp["response"]["data"]["statuses"]
        for st in statuses:
            if "resting" in st:
                return int(st["resting"]["oid"])
            if "filled" in st:
                return int(st["filled"]["oid"])
            if "error" in st:
                log.error("Order rejected by exchange: %s", st["error"])
        return None
    except (KeyError, TypeError, IndexError):
        return None


# --------------------------------------------------------------------------- #
# The spike
# --------------------------------------------------------------------------- #
def main() -> int:
    setup_logging()
    env = load_env()

    if env.get("HL_ENV", "testnet") == "mainnet":
        log.error("Refusing to run: Step 0 is TESTNET only.")
        return 2
    base_url = constants.TESTNET_API_URL

    agent_key = require(env, "AGENT_PRIVATE_KEY")
    main_address = require(env, "MAIN_WALLET_ADDRESS")
    agent = Account.from_key(agent_key)

    results: dict[str, bool] = {}

    # --- Criterion 1: construct Info + Exchange, read user_state (MAIN addr) --- #
    log.info("[1] Constructing Info + Exchange on TESTNET (%s)", base_url)
    log.info("    Agent (signing) address : %s", agent.address)
    log.info("    Main (account) address  : %s", main_address)
    info = Info(base_url, skip_ws=True)
    exchange = Exchange(agent, base_url, account_address=main_address)

    state = info.user_state(main_address)  # MAIN address, never agent
    withdrawable = state.get("withdrawable", "?")
    acct_value = state.get("marginSummary", {}).get("accountValue", "?")
    log.info("[1] user_state OK. accountValue=%s  withdrawable=%s", acct_value, withdrawable)
    results["1_auth_userstate"] = True

    asset_idx, sz_decimals = get_eth_meta(info)
    log.info("    ETH asset_index=%d  szDecimals=%d", asset_idx, sz_decimals)

    # --- Criterion 2: pull ETH 1h candles, print last few closes --- #
    now_ms = int(time.time() * 1000)
    start_ms = now_ms - 60 * 60 * 1000 * 60  # ~60 hours back
    candles = info.candles_snapshot(COIN, INTERVAL, start_ms, now_ms)
    if not candles:
        log.error("[2] No candles returned.")
        return 1
    closes = [float(c["c"]) for c in candles]
    log.info("[2] Pulled %d ETH %s candles. Last 5 closes: %s",
             len(candles), INTERVAL, [round(c, 2) for c in closes[-5:]])
    results["2_candles"] = True

    # Reference price from all_mids
    mids = info.all_mids()
    mid = float(mids[COIN])
    log.info("    Current ETH mid: %.2f", mid)

    # --- Criterion 3: resting limit far from mid -> confirm open -> cancel --- #
    limit_px = round_price(mid * 0.70, sz_decimals)  # 30% below mid: won't fill
    rest_sz = round_size(TARGET_NOTIONAL_USD / limit_px, sz_decimals)
    log.info("[3] Placing resting BUY limit: sz=%s @ %s (mid=%.2f)", rest_sz, limit_px, mid)
    resp = exchange.order(COIN, True, rest_sz, limit_px, {"limit": {"tif": "Gtc"}})
    log.info("    order response: %s", resp)
    oid = extract_oid(resp)
    if not ok(resp) or oid is None:
        log.error("[3] Failed to place resting limit order.")
        return 1
    log.info("    Resting order oid=%d", oid)

    open_oids = [int(o["oid"]) for o in info.open_orders(main_address)]
    if oid not in open_oids:
        log.error("[3] oid %d not found in open orders %s", oid, open_oids)
        return 1
    log.info("[3] Confirmed oid=%d is OPEN. open_orders count=%d", oid, len(open_oids))

    cresp = exchange.cancel(COIN, oid)
    log.info("    cancel response: %s", cresp)
    if not ok(cresp):
        log.error("[3] Cancel failed.")
        return 1
    open_oids_after = [int(o["oid"]) for o in info.open_orders(main_address)]
    if oid in open_oids_after:
        log.error("[3] oid %d still open after cancel.", oid)
        return 1
    log.info("[3] Confirmed oid=%d is GONE after cancel.", oid)
    results["3_limit_open_cancel"] = True

    # --- Criterion 4: tiny market order -> confirm fill in user_state --- #
    lev_resp = exchange.update_leverage(LEVERAGE, COIN, True)
    log.info("[4] update_leverage(%dx cross) response: %s", LEVERAGE, lev_resp)

    mkt_sz = round_size(TARGET_NOTIONAL_USD / mid, sz_decimals)
    log.info("[4] Placing tiny MARKET BUY: sz=%s (~$%.2f notional)", mkt_sz, mkt_sz * mid)
    mresp = exchange.market_open(COIN, True, mkt_sz)
    log.info("    market_open response: %s", mresp)
    if not ok(mresp):
        log.error("[4] market_open failed.")
        return 1
    time.sleep(1.0)
    pos = eth_position_size(info, main_address)
    log.info("[4] Position after market_open: szi=%s", pos)
    if abs(pos) < 1e-12:
        log.error("[4] Expected non-zero position after market buy.")
        return 1
    log.info("[4] Confirmed FILL: ETH position szi=%s in user_state.", pos)
    results["4_market_fill"] = True

    # --- Criterion 5: market_close to flatten -> confirm zero --- #
    log.info("[5] Flattening via market_close...")
    clresp = exchange.market_close(COIN)
    log.info("    market_close response: %s", clresp)
    if not ok(clresp):
        log.error("[5] market_close failed.")
        return 1
    time.sleep(1.0)
    pos_after = eth_position_size(info, main_address)
    log.info("[5] Position after market_close: szi=%s", pos_after)
    if abs(pos_after) > 1e-12:
        log.error("[5] Position not flat after market_close: szi=%s", pos_after)
        return 1
    log.info("[5] Confirmed FLAT: ETH position is zero.")
    results["5_flatten"] = True

    # --- Criterion 6: everything logged (implicit; this is stdout) --- #
    results["6_logged"] = True

    # --- Report --- #
    log.info("=" * 60)
    log.info("STEP 0 RESULTS")
    labels = {
        "1_auth_userstate": "1. Auth + user_state (MAIN addr)",
        "2_candles":        "2. ETH 1h candles + closes",
        "3_limit_open_cancel": "3. Resting limit: open + cancel",
        "4_market_fill":    "4. Market order fill in user_state",
        "5_flatten":        "5. market_close -> flat",
        "6_logged":         "6. Everything logged to stdout",
    }
    all_pass = True
    for key, label in labels.items():
        passed = results.get(key, False)
        all_pass &= passed
        log.info("   [%s] %s", "PASS" if passed else "FAIL", label)
    log.info("=" * 60)
    log.info("STEP 0 %s", "PASSED — all six criteria met." if all_pass else "FAILED.")
    return 0 if all_pass else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        log.exception("Step 0 spike crashed with an unhandled exception.")
        sys.exit(1)
