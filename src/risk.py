"""Deterministic risk rails — evaluated BEFORE reconcile every cycle.

Model-free, local, synchronous. This is the real safety net (the LLM Monitor is a
soft overlay added in Phase 2). Inputs are a plain dataclass decoupled from the SDK
so the rails are trivially unit-testable.

Rail -> action (per ARCHITECTURE §6):
  max position notional   -> clamp / refuse new entry
  max leverage            -> clamp
  per-trade loss limit    -> flatten + kill-switch
  daily loss limit        -> flatten + kill-switch
  margin-ratio floor      -> flatten + kill-switch
  candle staleness        -> skip cycle (no trade)
  mark vs mid deviation   -> skip cycle (no trade)
  max orders / minute     -> throttle (no new order this cycle)
"""
from __future__ import annotations

from dataclasses import dataclass, field

from src.config import RiskCfg


@dataclass
class RiskInputs:
    position_notional_usd: float      # abs notional of current position (0 if flat)
    position_unrealized_pnl_usd: float
    daily_pnl_usd: float              # realized + funding + unrealized, today
    account_value_usd: float
    maintenance_margin_usd: float
    candle_age_min: float
    mark_px: float
    mid_px: float
    orders_last_min: int


@dataclass
class RiskResult:
    skip_cycle: bool = False          # staleness / deviation -> do not trade this cycle
    force_flat: bool = False          # loss / margin -> flatten now
    trip_kill: bool = False           # latch the kill-switch
    throttle: bool = False            # order-rate exceeded -> no new order this cycle
    clamp_notional_usd: float = 0.0   # max entry notional allowed
    clamp_leverage: int = 0           # max leverage allowed
    breaches: list[str] = field(default_factory=list)

    @property
    def tradable(self) -> bool:
        """True if a NEW entry may be placed this cycle."""
        return not (self.skip_cycle or self.force_flat or self.throttle)


def free_margin_ratio(account_value: float, maintenance_margin: float) -> float:
    """Fraction of equity that is free above maintenance. 1.0 when flat."""
    if account_value <= 0:
        return 0.0
    return (account_value - maintenance_margin) / account_value


def evaluate(inp: RiskInputs, cfg: RiskCfg) -> RiskResult:
    res = RiskResult(
        clamp_notional_usd=cfg.max_notional_usd,
        clamp_leverage=cfg.max_leverage,
    )

    # --- clamps (always applied) ---
    if inp.position_notional_usd > cfg.max_notional_usd:
        res.breaches.append(
            f"max_notional: position {inp.position_notional_usd:.2f} > {cfg.max_notional_usd:.2f}"
        )

    # --- flatten + kill rails ---
    if inp.position_unrealized_pnl_usd <= -cfg.per_trade_loss_limit_usd:
        res.force_flat = True
        res.trip_kill = True
        res.breaches.append(
            f"per_trade_loss: uPnL {inp.position_unrealized_pnl_usd:.2f} <= "
            f"-{cfg.per_trade_loss_limit_usd:.2f}"
        )

    if inp.daily_pnl_usd <= -cfg.daily_loss_limit_usd:
        res.force_flat = True
        res.trip_kill = True
        res.breaches.append(
            f"daily_loss: dayPnL {inp.daily_pnl_usd:.2f} <= -{cfg.daily_loss_limit_usd:.2f}"
        )

    if inp.position_notional_usd > 0:
        fmr = free_margin_ratio(inp.account_value_usd, inp.maintenance_margin_usd)
        if fmr < cfg.margin_ratio_floor:
            res.force_flat = True
            res.trip_kill = True
            res.breaches.append(
                f"margin_floor: free_margin_ratio {fmr:.3f} < {cfg.margin_ratio_floor:.3f}"
            )

    # --- skip-cycle rails (no trade this cycle) ---
    if inp.candle_age_min > cfg.max_candle_staleness_min:
        res.skip_cycle = True
        res.breaches.append(
            f"candle_staleness: {inp.candle_age_min:.1f}min > {cfg.max_candle_staleness_min}min"
        )

    if inp.mid_px > 0:
        dev_pct = abs(inp.mark_px - inp.mid_px) / inp.mid_px * 100.0
        if dev_pct > cfg.max_mark_mid_deviation_pct:
            res.skip_cycle = True
            res.breaches.append(
                f"mark_mid_dev: {dev_pct:.3f}% > {cfg.max_mark_mid_deviation_pct:.3f}%"
            )

    # --- throttle ---
    if inp.orders_last_min >= cfg.max_orders_per_min:
        res.throttle = True
        res.breaches.append(
            f"order_rate: {inp.orders_last_min} >= {cfg.max_orders_per_min}/min"
        )

    return res
