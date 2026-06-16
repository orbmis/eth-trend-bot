"""Market data: candles -> closes + MAs, mark/mid price, funding, candle staleness."""
from __future__ import annotations

import logging
from dataclasses import dataclass

from src.config import StrategyCfg
from src.exchange_client import ExchangeClient
from src.strategy import sma

log = logging.getLogger("market_data")

# Candle interval string -> milliseconds. v1 strategy uses "1h".
_INTERVAL_MS = {
    "1m": 60_000, "5m": 300_000, "15m": 900_000, "1h": 3_600_000,
    "4h": 14_400_000, "1d": 86_400_000,
}


@dataclass
class MarketSnapshot:
    closes: list[float]
    fast_ma: float
    slow_ma: float
    mark_px: float
    mid_px: float
    oracle_px: float
    funding_rate: float          # current hourly funding rate
    last_candle_close_ms: int
    candle_age_min: float


def interval_ms(interval: str) -> int:
    if interval not in _INTERVAL_MS:
        raise ValueError(f"unsupported interval {interval!r}")
    return _INTERVAL_MS[interval]


def fetch_snapshot(client: ExchangeClient, cfg: StrategyCfg, now_ms: int) -> MarketSnapshot:
    """Pull enough candles for the slow MA (+buffer), compute MAs, read mark/mid/funding."""
    step = interval_ms(cfg.interval)
    lookback = cfg.slow_ma + 10          # buffer beyond slow MA
    start_ms = now_ms - step * lookback
    candles = client.candles(cfg.interval, start_ms, now_ms)
    if len(candles) < cfg.slow_ma:
        raise RuntimeError(
            f"Not enough candles: got {len(candles)}, need >= {cfg.slow_ma}"
        )

    closes = [float(c["c"]) for c in candles]
    last_close_ms = int(candles[-1]["T"])     # candle end time (ms)
    candle_age_min = max(0.0, (now_ms - last_close_ms) / 60_000.0)

    ctx = client.asset_ctx()
    mark = float(ctx["markPx"])
    mid = float(ctx["midPx"])
    oracle = float(ctx.get("oraclePx", mark))
    funding = float(ctx.get("funding", 0.0))

    return MarketSnapshot(
        closes=closes,
        fast_ma=sma(closes, cfg.fast_ma),
        slow_ma=sma(closes, cfg.slow_ma),
        mark_px=mark,
        mid_px=mid,
        oracle_px=oracle,
        funding_rate=funding,
        last_candle_close_ms=last_close_ms,
        candle_age_min=candle_age_min,
    )
