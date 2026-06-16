"""Unit tests for the deterministic risk rails (BUILD_BRIEF Phase 1 acceptance).

Each rail must trip correctly; the flatten rails must force flat + kill-switch.
"""
import dataclasses

from src.config import RiskCfg
from src.risk import RiskInputs, evaluate, free_margin_ratio

CFG = RiskCfg(
    max_notional_usd=150.0,
    max_leverage=3,
    per_trade_loss_limit_usd=25.0,
    daily_loss_limit_usd=50.0,
    margin_ratio_floor=0.15,
    max_orders_per_min=6,
    max_candle_staleness_min=90,
    max_mark_mid_deviation_pct=1.0,
)

# A healthy baseline: long $100, tiny profit, fresh candle, mark==mid, calm order rate.
HEALTHY = RiskInputs(
    position_notional_usd=100.0,
    position_unrealized_pnl_usd=1.0,
    daily_pnl_usd=2.0,
    account_value_usd=100.0,
    maintenance_margin_usd=10.0,
    candle_age_min=5.0,
    mark_px=2000.0,
    mid_px=2000.0,
    orders_last_min=0,
)


def _with(**kw) -> RiskInputs:
    return dataclasses.replace(HEALTHY, **kw)


def test_healthy_is_clean():
    res = evaluate(HEALTHY, CFG)
    assert res.breaches == []
    assert res.tradable is True
    assert not res.force_flat and not res.trip_kill
    assert res.clamp_notional_usd == 150.0
    assert res.clamp_leverage == 3


def test_per_trade_loss_flattens_and_kills():
    res = evaluate(_with(position_unrealized_pnl_usd=-25.0), CFG)
    assert res.force_flat and res.trip_kill
    assert any("per_trade_loss" in b for b in res.breaches)


def test_daily_loss_flattens_and_kills():
    res = evaluate(_with(daily_pnl_usd=-50.0), CFG)
    assert res.force_flat and res.trip_kill
    assert any("daily_loss" in b for b in res.breaches)


def test_margin_floor_flattens_and_kills():
    # account 100, maint 90 -> free ratio 0.10 < 0.15
    res = evaluate(_with(account_value_usd=100.0, maintenance_margin_usd=90.0), CFG)
    assert res.force_flat and res.trip_kill
    assert any("margin_floor" in b for b in res.breaches)


def test_margin_floor_ignored_when_flat():
    res = evaluate(
        _with(position_notional_usd=0.0, account_value_usd=100.0, maintenance_margin_usd=90.0),
        CFG,
    )
    assert not res.force_flat
    assert all("margin_floor" not in b for b in res.breaches)


def test_candle_staleness_skips_cycle():
    res = evaluate(_with(candle_age_min=120.0), CFG)
    assert res.skip_cycle and not res.tradable
    assert not res.force_flat  # staleness never flattens
    assert any("candle_staleness" in b for b in res.breaches)


def test_mark_mid_deviation_skips_cycle():
    # 2% deviation > 1.0% limit
    res = evaluate(_with(mark_px=2040.0, mid_px=2000.0), CFG)
    assert res.skip_cycle and not res.tradable
    assert any("mark_mid_dev" in b for b in res.breaches)


def test_order_rate_throttles():
    res = evaluate(_with(orders_last_min=6), CFG)
    assert res.throttle and not res.tradable
    assert any("order_rate" in b for b in res.breaches)


def test_max_notional_breach_recorded():
    res = evaluate(_with(position_notional_usd=200.0), CFG)
    assert any("max_notional" in b for b in res.breaches)


def test_free_margin_ratio_flat_is_one():
    assert free_margin_ratio(100.0, 0.0) == 1.0
    assert free_margin_ratio(0.0, 0.0) == 0.0
