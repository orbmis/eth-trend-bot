"""Publish state.json to the Drive bridge each cycle (ARCHITECTURE §7).

The cloud Monitor is stateless and can't see the Executor's SQLite, so the Executor
writes a small JSON snapshot to a local `bridge_dir`; the operator points a Google
Drive sync (Drive desktop / rclone) at that dir, and the Monitor reads it via the
Drive connector.

publish_target:
  "drive" | "file" -> write bridge_dir/state_filename (atomic)
  "none"           -> no-op (Phase 1 behaviour)

This module only writes JSON to disk — it never trades and holds no keys.
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

from src.config import Config
from src.market_data import MarketSnapshot
from src.risk import RiskResult
from src.store import ControlState

log = logging.getLogger("state_publish")


def build_state(
    cfg: Config,
    now_ms: int,
    snap: MarketSnapshot,
    szi: float,
    position_notional: float,
    pnl,                       # exchange_client.DailyPnl
    risk: RiskResult,
    control: ControlState,
    external_pause: bool,
    recent_fills: list[dict],
    target_side: str,
    action: str,
) -> dict:
    """Assemble the state.json payload the Monitor reads (matches routine_prompt.md)."""
    side = "long" if szi > 1e-9 else "flat"
    return {
        "env": cfg.exchange.env,
        "asset": cfg.exchange.asset,
        "price": round(snap.mark_px, 2),
        "mid": round(snap.mid_px, 2),
        "oracle": round(snap.oracle_px, 2),
        "fast_ma": round(snap.fast_ma, 2),
        "slow_ma": round(snap.slow_ma, 2),
        "position": {"side": side, "szi": szi, "notional_usd": round(position_notional, 2)},
        "daily_pnl": {
            "realized_usd": round(pnl.realized_usd, 4),
            "funding_usd": round(pnl.funding_usd, 4),
            "unrealized_usd": round(pnl.unrealized_usd, 4),
            "total_usd": round(pnl.total_usd, 4),
        },
        "funding_rate": snap.funding_rate,
        "rail_status": risk.rail_status,
        "rail_breaches": risk.breaches,
        "kill_switch": control.kill_switch,
        "paused": control.paused or external_pause,
        "candle_age_min": round(snap.candle_age_min, 1),
        "target_side": target_side,
        "last_action": action,
        "recent_fills": recent_fills,
        "last_update_ms": now_ms,
        "last_update_time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ms / 1000)),
    }


def publish_state(cfg: Config, payload: dict) -> Path | None:
    """Atomically write the state payload to the bridge dir. No-op if target is 'none'."""
    if cfg.state.publish_target == "none":
        return None
    bridge = Path(cfg.state.bridge_dir)
    bridge.mkdir(parents=True, exist_ok=True)
    dest = bridge / cfg.state.state_filename
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2))
    os.replace(tmp, dest)  # atomic on POSIX — Monitor never reads a half-written file
    log.debug("Published state.json -> %s", dest)
    return dest
