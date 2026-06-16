"""Tests for order/fill recording + honest success detection (record_market_action).

These don't touch the network — they feed simulated Hyperliquid responses through the
recorder and assert what lands in SQLite. Covers the bug where a per-order rejection
(top-level status "ok" but an {"error": ...} status) must NOT count as success.
"""
from src.exchange_client import order_error, parse_fill
from src.reconcile import record_market_action, safe_buy_px
from src.market_data import MarketSnapshot
from src.store import Store


def _filled(sz, px, oid):
    return {"status": "ok", "response": {"type": "order",
            "data": {"statuses": [{"filled": {"totalSz": str(sz), "avgPx": str(px), "oid": oid}}]}}}


def _rejected(msg="Price too far from oracle asset=4"):
    return {"status": "ok", "response": {"type": "order",
            "data": {"statuses": [{"error": msg}]}}}


def _store(tmp_path):
    return Store(db_path=tmp_path / "t.db")


def test_filled_records_order_and_fill(tmp_path):
    store = _store(tmp_path)
    ok, sz, px = record_market_action(store, _filled(0.0065, 1841.7, 123), 1000,
                                      "buy", "market_open", 0.0065, 1840.0)
    assert ok is True and sz == 0.0065 and px == 1841.7
    orders = store.conn.execute("SELECT status, sz, px FROM orders").fetchall()
    fills = store.conn.execute("SELECT side, sz, px FROM fills").fetchall()
    assert len(orders) == 1 and orders[0]["status"] == "ok"
    assert len(fills) == 1 and fills[0]["sz"] == 0.0065


def test_rejected_is_not_success_and_records_no_fill(tmp_path):
    store = _store(tmp_path)
    ok, sz, px = record_market_action(store, _rejected(), 1000,
                                      "buy", "market_open", 0.05, 1875.0)
    assert ok is False
    orders = store.conn.execute("SELECT status FROM orders").fetchall()
    fills = store.conn.execute("SELECT * FROM fills").fetchall()
    assert len(orders) == 1 and orders[0]["status"] == "err"
    assert len(fills) == 0  # nothing filled -> no fill row, no false entry


def test_order_error_detects_inner_error():
    assert order_error(_rejected()) is not None
    assert order_error(_filled(0.01, 1800, 1)) is None
    assert order_error({"status": "err", "response": "boom"}) is not None


def test_parse_fill_extracts_fields():
    fl = parse_fill(_filled(0.02, 1900.5, 77))
    assert fl == {"sz": 0.02, "px": 1900.5, "oid": 77}
    assert parse_fill(_rejected()) is None


def _snap(mark, oracle, mid):
    return MarketSnapshot(closes=[1.0], fast_ma=1, slow_ma=1, mark_px=mark, mid_px=mid,
                          oracle_px=oracle, funding_rate=0.0, last_candle_close_ms=0,
                          candle_age_min=0.0)


def test_safe_buy_px_fills_when_healthy():
    # oracle ~= mark -> a crossable in-band price exists
    px = safe_buy_px(_snap(mark=2000.0, oracle=2000.0, mid=2000.5))
    assert px is not None and px >= 2000.5


def test_safe_buy_px_skips_when_oracle_far():
    # book ~4% above a stale oracle -> no in-band price can cross -> skip
    assert safe_buy_px(_snap(mark=1875.0, oracle=1804.0, mid=1876.0)) is None
