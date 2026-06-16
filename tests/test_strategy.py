"""Unit tests for the pure strategy function (BUILD_BRIEF Phase 1 acceptance)."""
import pytest

from src.config import StrategyCfg
from src.strategy import Target, decide_target, sma

CFG = StrategyCfg(interval="1h", fast_ma=3, slow_ma=5, notional_usd=100.0, leverage=2)


def test_sma_basic():
    assert sma([1, 2, 3], 3) == 2
    assert sma([10, 20, 30, 40], 2) == 35  # last 2


def test_sma_needs_enough_values():
    with pytest.raises(ValueError):
        sma([1, 2], 3)


def test_crossover_up_is_long():
    # Rising series -> fast(last 3) > slow(last 5) -> long
    closes = [10, 11, 12, 14, 16, 18, 20]
    target = decide_target(closes, CFG)
    assert target == Target(side="long", notional_usd=100.0)


def test_crossover_down_is_flat():
    # Falling series -> fast < slow -> flat
    closes = [20, 18, 16, 14, 12, 11, 10]
    target = decide_target(closes, CFG)
    assert target == Target(side="flat", notional_usd=0.0)


def test_equal_mas_is_flat():
    # Constant series -> fast == slow -> flat (fast > slow is strict)
    closes = [100, 100, 100, 100, 100, 100]
    target = decide_target(closes, CFG)
    assert target.side == "flat"
    assert target.notional_usd == 0.0


def test_is_pure_repeatable():
    closes = [10, 11, 12, 14, 16, 18, 20]
    assert decide_target(closes, CFG) == decide_target(closes, CFG)
    # input not mutated
    snapshot = list(closes)
    decide_target(closes, CFG)
    assert closes == snapshot


def test_never_returns_short():
    for closes in ([20, 18, 16, 14, 12, 11, 10], [10, 11, 12, 14, 16, 18, 20]):
        assert decide_target(closes, CFG).side in ("long", "flat")
