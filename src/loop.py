"""Main supervised trading loop (entrypoint).

A plain `while True` + sleep loop — no agent framework, NO LLM. Meant to run under
systemd (Restart=always). Each cycle: Read -> Decide -> Guard -> Reconcile -> Record
-> Publish (Publish is a Phase 2 no-op here). Idempotent: every cycle re-reads live
exchange state and reconciles to target, so restarts never double-enter.

Usage:
    python -m src.loop            # run forever
    python -m src.loop --once     # run a single cycle then exit (smoke test)
"""
from __future__ import annotations

import argparse
import logging
import sys
import time

from tenacity import retry, stop_after_attempt, wait_exponential

from src.alerts import Alerter
from src.config import Config, load_config
from src.control import read_control
from src.exchange_client import ExchangeClient
from src.market_data import fetch_snapshot
from src.reconcile import reconcile
from src.risk import RiskInputs, evaluate
from src.state_publish import build_state, publish_state
from src.store import Store
from src.strategy import Target, decide_target

log = logging.getLogger("loop")


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s  %(levelname)-5s  %(name)-12s %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )


def _day_start_ms(now_ms: int) -> int:
    """UTC midnight (ms) for the day containing now_ms."""
    return now_ms - (now_ms % 86_400_000)


@retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=20), reraise=True)
def _read_snapshot(client: ExchangeClient, cfg: Config, now_ms: int):
    """Reads wrapped in retry/backoff — transient network errors shouldn't kill a cycle."""
    return fetch_snapshot(client, cfg.strategy, now_ms)


def run_cycle(cfg: Config, client: ExchangeClient, store: Store, alerter: Alerter) -> str:
    now_ms = int(time.time() * 1000)

    # 1. READ — live market + account state (always re-read; never assume prior state).
    snap = _read_snapshot(client, cfg, now_ms)
    szi, upnl = client.position_detail()
    account_value, maint_margin = client.margin_summary()
    pnl = client.daily_pnl(now_ms, _day_start_ms(now_ms))
    position_notional = abs(szi) * snap.mark_px

    # External soft-pause from the Monitor's control.json (Phase 2). Mirror it into the
    # store's pause flag so transitions are detected/alerted and persisted. The Monitor
    # can only ever pause (more conservative) — never open or size a position.
    ext = read_control(cfg)
    control = store.get_control()
    if ext.pause and not control.paused:
        store.set_pause(True, f"monitor pause ({ext.source})")
        alerter.send("⏸️ Monitor requested PAUSE (control.json) — flattening + holding.")
        control = store.get_control()
    elif not ext.pause and control.paused:
        store.set_pause(False, "monitor resume")
        alerter.send("▶️ Monitor pause cleared — resuming on strategy.")
        control = store.get_control()

    # 2. DECIDE — pure strategy target (forced flat if kill-switch latched or paused).
    if control.kill_switch or control.paused:
        target = Target(side="flat", notional_usd=0.0)
        log.info("Control active (kill=%s pause=%s): forcing flat.",
                 control.kill_switch, control.paused)
    else:
        target = decide_target(snap.closes, cfg.strategy)

    # 3. GUARD — deterministic risk rails (before reconcile).
    risk = evaluate(
        RiskInputs(
            position_notional_usd=position_notional,
            position_unrealized_pnl_usd=upnl,
            daily_pnl_usd=pnl.total_usd,
            account_value_usd=account_value,
            maintenance_margin_usd=maint_margin,
            candle_age_min=snap.candle_age_min,
            mark_px=snap.mark_px,
            mid_px=snap.mid_px,
            orders_last_min=store.orders_in_last_minute(now_ms),
        ),
        cfg.risk,
    )
    if risk.breaches:
        for b in risk.breaches:
            alerter.rail(b)
    if risk.trip_kill and not control.kill_switch:
        reason = "; ".join(risk.breaches) or "risk rail"
        store.set_kill_switch(True, reason)
        alerter.kill(reason)
        control = store.get_control()

    # 4. RECONCILE — drive live position toward target.
    action = reconcile(client, target, risk, snap, store, alerter, cfg, now_ms)

    # 5. RECORD — decision + daily PnL.
    store.record_decision(
        now_ms, snap.fast_ma, snap.slow_ma, target.side, target.notional_usd,
        szi, action, "; ".join(risk.breaches),
    )
    day = time.strftime("%Y-%m-%d", time.gmtime(now_ms / 1000))
    store.upsert_pnl_daily(day, pnl.realized_usd, pnl.funding_usd, pnl.unrealized_usd)

    # 6. PUBLISH — state.json to the Drive bridge for the cloud Monitor.
    try:
        payload = build_state(
            cfg, now_ms, snap, szi, position_notional, pnl, risk, control,
            ext.pause, store.recent_fills(5), target.side, action,
        )
        publish_state(cfg, payload)
    except Exception:
        log.exception("state publish failed (non-fatal)")

    log.info(
        "cycle done: fast=%.2f slow=%.2f mark=%.2f szi=%s dayPnL=%.2f action=%s kill=%s",
        snap.fast_ma, snap.slow_ma, snap.mark_px, szi, pnl.total_usd, action,
        control.kill_switch,
    )
    return action


def main() -> int:
    setup_logging()
    parser = argparse.ArgumentParser(description="ETH trend bot — supervised loop")
    parser.add_argument("--once", action="store_true", help="run a single cycle then exit")
    args = parser.parse_args()

    cfg = load_config()

    # Invariant: testnet only until the Phase 3 checklist passes.
    if not cfg.exchange.is_testnet:
        log.error("Refusing to run on mainnet — Phase 3 gate not implemented in v1.")
        return 2

    client = ExchangeClient(cfg)
    store = Store()
    alerter = Alerter(cfg)
    log.info("Loop starting: env=%s asset=%s poll=%ss once=%s",
             cfg.exchange.env, cfg.exchange.asset, cfg.loop.poll_interval_sec, args.once)

    if args.once:
        try:
            run_cycle(cfg, client, store, alerter)
            return 0
        finally:
            store.close()

    while True:
        try:
            run_cycle(cfg, client, store, alerter)
        except Exception as exc:  # do not trade blind — alert and retry next cycle
            log.exception("Cycle failed")
            alerter.error(f"cycle exception: {exc}")
        time.sleep(cfg.loop.poll_interval_sec)


if __name__ == "__main__":
    sys.exit(main())
