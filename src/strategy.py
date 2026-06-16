"""Strategy: a PURE function of market state -> target position.

v1 is a single-asset moving-average crossover, long-or-flat, fixed notional.
No I/O, no SDK calls, no randomness — trivially unit-testable and swappable.
"""
from __future__ import annotations

from dataclasses import dataclass

from src.config import StrategyCfg


@dataclass(frozen=True)
class Target:
    side: str            # "long" | "flat"
    notional_usd: float


def sma(values: list[float], period: int) -> float:
    """Simple moving average of the last `period` values."""
    if period <= 0:
        raise ValueError("period must be positive")
    if len(values) < period:
        raise ValueError(f"need >= {period} values for SMA, got {len(values)}")
    window = values[-period:]
    return sum(window) / period


def decide_target(closes: list[float], cfg: StrategyCfg) -> Target:
    """fast > slow -> long (fixed notional); fast <= slow -> flat.

    Pure function: same inputs always yield the same Target. Never returns short.
    """
    fast = sma(closes, cfg.fast_ma)
    slow = sma(closes, cfg.slow_ma)
    if fast > slow:
        return Target(side="long", notional_usd=cfg.notional_usd)
    return Target(side="flat", notional_usd=0.0)
