"""Tests for Phase 2: control.json parsing, state.json publishing, rail_status."""
import json

from src.config import (AlertsCfg, Config, ExchangeCfg, LoopCfg, RiskCfg, Secrets,
                        StateCfg, StrategyCfg)
from src.control import read_control
from src.exchange_client import DailyPnl
from src.market_data import MarketSnapshot
from src.risk import RiskInputs, evaluate
from src.state_publish import build_state, publish_state
from src.store import ControlState


def _cfg(tmp_path, publish_target="file") -> Config:
    return Config(
        exchange=ExchangeCfg(env="testnet", asset="ETH"),
        strategy=StrategyCfg("1h", 20, 50, 100.0, 2),
        risk=RiskCfg(150.0, 3, 25.0, 50.0, 0.15, 6, 90, 1.0),
        loop=LoopCfg(300),
        state=StateCfg(publish_target=publish_target, state_filename="state.json",
                       control_filename="control.json", bridge_dir=str(tmp_path)),
        alerts=AlertsCfg(False),
        secrets=Secrets("0xkey", "0x" + "a" * 40, None, None),
    )


# --- control.json ---
def test_control_absent_is_no_pause(tmp_path):
    assert read_control(_cfg(tmp_path)).pause is False


def test_control_pause_true(tmp_path):
    (tmp_path / "control.json").write_text(json.dumps({"pause": True}))
    assert read_control(_cfg(tmp_path)).pause is True


def test_control_pause_false(tmp_path):
    (tmp_path / "control.json").write_text(json.dumps({"pause": False}))
    assert read_control(_cfg(tmp_path)).pause is False


def test_control_malformed_is_no_pause(tmp_path):
    (tmp_path / "control.json").write_text("{ not json")
    assert read_control(_cfg(tmp_path)).pause is False


def test_control_disabled_target(tmp_path):
    (tmp_path / "control.json").write_text(json.dumps({"pause": True}))
    assert read_control(_cfg(tmp_path, publish_target="none")).pause is False


# --- state.json ---
def _snap():
    return MarketSnapshot(closes=[10.0] * 60, fast_ma=1850.0, slow_ma=1820.0,
                          mark_px=1875.0, mid_px=1875.5, oracle_px=1804.0,
                          funding_rate=0.0004, last_candle_close_ms=0, candle_age_min=3.0)


def _risk():
    return evaluate(
        RiskInputs(0.0, 0.0, 0.0, 100.0, 0.0, 3.0, 1875.0, 1875.5, 0),
        RiskCfg(150.0, 3, 25.0, 50.0, 0.15, 6, 90, 1.0),
    )


def test_build_state_has_monitor_fields(tmp_path):
    payload = build_state(
        _cfg(tmp_path), now_ms=1_700_000_000_000, snap=_snap(), szi=0.05,
        position_notional=93.75, pnl=DailyPnl(1.0, 0.2, -0.3), risk=_risk(),
        control=ControlState(False, False, None), external_pause=False,
        recent_fills=[{"side": "B", "sz": 0.05, "px": 1875.0}],
        target_side="long", action="opened_long",
    )
    for key in ("price", "fast_ma", "slow_ma", "position", "daily_pnl", "funding_rate",
                "rail_status", "kill_switch", "paused", "recent_fills", "last_update_time"):
        assert key in payload
    assert payload["position"]["side"] == "long"
    assert payload["daily_pnl"]["total_usd"] == 0.9
    assert set(payload["rail_status"]) >= {"per_trade_loss", "daily_loss", "margin_floor"}


def test_publish_state_writes_atomically(tmp_path):
    cfg = _cfg(tmp_path)
    payload = build_state(
        cfg, 1_700_000_000_000, _snap(), 0.0, 0.0, DailyPnl(0, 0, 0), _risk(),
        ControlState(True, False, "manual"), False, [], "flat", "noop_flat",
    )
    dest = publish_state(cfg, payload)
    assert dest is not None and dest.exists()
    on_disk = json.loads(dest.read_text())
    assert on_disk["kill_switch"] is True
    assert (tmp_path / "state.json.tmp").exists() is False  # temp cleaned up


def test_publish_none_is_noop(tmp_path):
    cfg = _cfg(tmp_path, publish_target="none")
    assert publish_state(cfg, {"x": 1}) is None
    assert not (tmp_path / "state.json").exists()


# --- rail_status ---
def test_rail_status_all_ok_when_healthy():
    res = _risk()
    assert all(res.rail_status.values())


def test_rail_status_flags_tripped_rail():
    res = evaluate(
        RiskInputs(100.0, -30.0, 0.0, 100.0, 10.0, 3.0, 1875.0, 1875.5, 0),
        RiskCfg(150.0, 3, 25.0, 50.0, 0.15, 6, 90, 1.0),
    )
    assert res.rail_status["per_trade_loss"] is False
    assert res.rail_status["daily_loss"] is True
