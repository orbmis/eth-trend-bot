"""Reconcile: diff target position vs live position -> place/close orders.

Idempotent by construction — it always re-reads the LIVE position from the exchange
and converges to target. Restart-safe; no reliance on prior in-process state.

Rules (ARCHITECTURE §5):
  target long  + currently flat -> set leverage, market_open buy
  target flat  + currently long -> market_close (reduce-only)
  aligned                       -> no-op
  never flip directly to short  (long-or-flat only)
"""
from __future__ import annotations

import logging
import time

from src.alerts import Alerter
from src.config import Config
from src.exchange_client import ExchangeClient, order_error, parse_fill
from src.market_data import MarketSnapshot
from src.risk import RiskResult
from src.store import Store
from src.strategy import Target

log = logging.getLogger("reconcile")

# Treat |szi| below this as flat (dust).
FLAT_EPS = 1e-9

# Buy-price safety: cross the spread by this fraction above mark, but never price more
# than ORACLE_BAND above the oracle (Hyperliquid rejects orders "too far from oracle").
# On mainnet mark≈oracle so the cap never binds and we fill normally. On testnet the
# oracle feed can sit far from the book; then no in-band price can cross, and we skip the
# entry cleanly (entry_skip_oracle_band) instead of spamming doomed orders + error alerts.
CROSS_FRAC = 0.01
ORACLE_BAND = 0.02


def safe_buy_px(snapshot: MarketSnapshot) -> float | None:
    """Aggressive buy limit that crosses the spread yet stays inside the oracle band.

    Returns None if no in-band price can cross (then we skip the entry this cycle rather
    than send an order the exchange will reject).
    """
    desired = snapshot.mark_px * (1 + CROSS_FRAC)
    cap = snapshot.oracle_px * (1 + ORACLE_BAND)
    px = min(desired, cap)
    if px < snapshot.mid_px:        # capped below the offer -> can't fill in-band
        return None
    return px


def record_market_action(store: Store, resp, now_ms: int, side: str, kind: str,
                         fallback_sz: float, fallback_px: float) -> tuple[bool, float, float]:
    """Persist an order + its fill straight from the order RESPONSE.

    The market order response carries the fill synchronously (filled.totalSz/avgPx/oid),
    so we record from it rather than re-querying user_fills (which lags and races). The
    fills table is for audit; realized PnL/funding for the rails comes from the live API
    independently. Returns (ok, filled_sz, filled_px).
    """
    err = order_error(resp)
    fill = parse_fill(resp)
    success = err is None and fill is not None
    sz = fill["sz"] if fill else fallback_sz
    px = fill["px"] if fill else fallback_px
    oid = fill["oid"] if fill else 0
    store.record_order(now_ms, side, sz, px, oid, kind, "ok" if success else "err", resp)
    if fill:
        # tid keyed to oid keeps audit rows idempotent without a follow-up fills query.
        store.record_fill(now_ms, side, sz, px, 0.0, 0.0, oid, oid, kind)
    return success, sz, px


def reconcile(
    client: ExchangeClient,
    target: Target,
    risk: RiskResult,
    snapshot: MarketSnapshot,
    store: Store,
    alerter: Alerter,
    cfg: Config,
    now_ms: int,
) -> str:
    """Drive live position toward `target`. Returns a short action label for the log."""
    szi = client.position_szi()
    is_long = szi > FLAT_EPS

    # force_flat (a tripped flatten rail) overrides the strategy target entirely.
    want_long = (target.side == "long") and not risk.force_flat

    # --- target flat (or forced flat) while long -> close ---
    if not want_long:
        if is_long:
            log.info("Reconcile: closing long (szi=%s)", szi)
            resp = client.market_close()
            ok, sz, px = record_market_action(
                store, resp, now_ms, "sell", "market_close", abs(szi), snapshot.mark_px
            )
            if ok:
                alerter.exit(sz, px)
                return "closed_long"
            alerter.error(f"market_close failed: {resp}")
            return "close_failed"
        return "noop_flat"

    # --- target long ---
    if is_long:
        return "noop_long"  # already aligned (fixed-notional v1: no resize)

    # currently flat, want long -> open (subject to skip/throttle rails)
    if not risk.tradable:
        log.info("Reconcile: want long but rails block entry this cycle (%s)", risk.breaches)
        return "entry_blocked"

    notional = min(target.notional_usd, risk.clamp_notional_usd)
    leverage = min(cfg.strategy.leverage, risk.clamp_leverage)
    sz = client.round_size(notional / snapshot.mark_px)
    if sz <= 0:
        log.warning("Computed size <= 0 (notional=%s mark=%s)", notional, snapshot.mark_px)
        return "entry_skip_zero_size"

    buy_px = safe_buy_px(snapshot)
    if buy_px is None:
        log.warning("No in-band buy price (mark=%.2f oracle=%.2f mid=%.2f) — skipping entry.",
                    snapshot.mark_px, snapshot.oracle_px, snapshot.mid_px)
        return "entry_skip_oracle_band"

    log.info("Reconcile: opening long sz=%s lev=%dx px<=%.2f (~$%.0f)",
             sz, leverage, buy_px, notional)
    client.set_leverage(leverage)
    resp = client.market_open(True, sz, px=buy_px)
    ok, filled_sz, px = record_market_action(
        store, resp, now_ms, "buy", "market_open", sz, snapshot.mark_px
    )
    if ok:
        alerter.entry(filled_sz, px, filled_sz * px)
        return "opened_long"
    alerter.error(f"market_open failed: {resp}")
    return "open_failed"
