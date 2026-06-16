"""Info/Exchange construction + auth, and a thin read/write wrapper.

Holds the agent (signing) key; constructs Exchange with account_address = the MAIN
wallet. ALL account reads use the MAIN address — querying with the agent address
returns empty (a Hyperliquid pitfall). No LLM here, ever.

SDK method names verified against installed hyperliquid-python-sdk 0.24.0:
  reads:  candles_snapshot, user_state, meta_and_asset_ctxs, name_to_asset,
          open_orders, user_fills_by_time, user_funding_history
  writes: update_leverage, market_open, market_close, order, cancel
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from eth_account import Account
from hyperliquid.exchange import Exchange
from hyperliquid.info import Info

from src.config import Config

log = logging.getLogger("exchange")


@dataclass
class DailyPnl:
    realized_usd: float
    funding_usd: float
    unrealized_usd: float

    @property
    def total_usd(self) -> float:
        return self.realized_usd + self.funding_usd + self.unrealized_usd


class ExchangeClient:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.coin = cfg.exchange.asset
        self.main_address = cfg.secrets.main_wallet_address
        base_url = cfg.exchange.base_url

        self._agent = Account.from_key(cfg.secrets.agent_private_key)
        self.info = Info(base_url, skip_ws=True)
        self.exchange = Exchange(self._agent, base_url, account_address=self.main_address)
        self.asset_idx = self.info.name_to_asset(self.coin)
        self.sz_decimals = self._lookup_sz_decimals()
        log.info(
            "ExchangeClient ready: coin=%s idx=%d szDecimals=%d agent=%s main=%s base=%s",
            self.coin, self.asset_idx, self.sz_decimals, self._agent.address,
            self.main_address, base_url,
        )

    @property
    def agent_address(self) -> str:
        return self._agent.address

    def _lookup_sz_decimals(self) -> int:
        meta = self.info.meta()
        for asset in meta["universe"]:
            if asset["name"] == self.coin:
                return int(asset["szDecimals"])
        raise RuntimeError(f"{self.coin} not in meta universe")

    # --- rounding ---
    def round_size(self, sz: float) -> float:
        return round(sz, self.sz_decimals)

    def round_price(self, px: float) -> float:
        sig = float(f"{px:.5g}")  # <=5 significant figures
        return round(sig, 6 - self.sz_decimals)

    # --- reads (MAIN address) ---
    def user_state(self) -> dict:
        return self.info.user_state(self.main_address)

    def position_szi(self) -> float:
        """Signed ETH position size; 0.0 if flat."""
        for ap in self.user_state().get("assetPositions", []):
            pos = ap["position"]
            if pos["coin"] == self.coin:
                return float(pos["szi"])
        return 0.0

    def position_detail(self) -> tuple[float, float]:
        """(szi, unrealizedPnl_usd) for the ETH position; (0,0) if flat."""
        for ap in self.user_state().get("assetPositions", []):
            pos = ap["position"]
            if pos["coin"] == self.coin:
                return float(pos["szi"]), float(pos.get("unrealizedPnl", 0.0))
        return 0.0, 0.0

    def margin_summary(self) -> tuple[float, float]:
        """(account_value_usd, maintenance_margin_used_usd)."""
        st = self.user_state()
        av = float(st.get("marginSummary", {}).get("accountValue", 0.0))
        mm = float(st.get("crossMaintenanceMarginUsed", 0.0))
        return av, mm

    def asset_ctx(self) -> dict:
        """Per-asset context: markPx, midPx, oraclePx, funding (hourly rate)."""
        meta, ctxs = self.info.meta_and_asset_ctxs()
        return ctxs[self.asset_idx]

    def candles(self, interval: str, start_ms: int, end_ms: int) -> list[dict]:
        return self.info.candles_snapshot(self.coin, interval, start_ms, end_ms)

    def open_orders(self) -> list[dict]:
        return self.info.open_orders(self.main_address)

    def daily_pnl(self, now_ms: int, day_start_ms: int) -> DailyPnl:
        """Realized (closedPnl - fees) + funding for the day, plus current unrealized."""
        realized = 0.0
        for f in self.info.user_fills_by_time(self.main_address, day_start_ms, now_ms):
            if f.get("coin") != self.coin:
                continue
            realized += float(f.get("closedPnl", 0.0)) - float(f.get("fee", 0.0))
        funding = 0.0
        for e in self.info.user_funding_history(self.main_address, day_start_ms, now_ms):
            delta = e.get("delta", {})
            if delta.get("coin") in (None, self.coin):
                funding += float(delta.get("usdc", 0.0))
        _, upnl = self.position_detail()
        return DailyPnl(realized_usd=realized, funding_usd=funding, unrealized_usd=upnl)

    # --- writes ---
    def set_leverage(self, leverage: int):
        return self.exchange.update_leverage(leverage, self.coin, True)

    def market_open(self, is_buy: bool, sz: float, px: float | None = None):
        # When px is given, send it as-is (slippage=0); the caller is responsible for a
        # price that both crosses the spread and stays inside the oracle band.
        if px is not None:
            return self.exchange.market_open(self.coin, is_buy, sz, px=self.round_price(px),
                                             slippage=0.0)
        return self.exchange.market_open(self.coin, is_buy, sz)

    def market_close(self):
        return self.exchange.market_close(self.coin)

    def place_limit(self, is_buy: bool, sz: float, px: float, reduce_only: bool = False):
        return self.exchange.order(
            self.coin, is_buy, sz, px, {"limit": {"tif": "Gtc"}}, reduce_only=reduce_only
        )

    def cancel(self, oid: int):
        return self.exchange.cancel(self.coin, oid)


# --- response helpers (shared with the spike's conventions) ---
def resp_ok(resp) -> bool:
    return isinstance(resp, dict) and resp.get("status") == "ok"


def order_error(resp) -> str | None:
    """Return a per-order rejection message if any status carries one.

    A rejected order still comes back with top-level status "ok" and an
    {"error": ...} entry in statuses, so resp_ok() alone is NOT sufficient to
    conclude an order succeeded.
    """
    if not resp_ok(resp):
        return str(resp)
    try:
        for st in resp["response"]["data"]["statuses"]:
            if isinstance(st, dict) and "error" in st:
                return st["error"]
    except (KeyError, TypeError, IndexError):
        return None
    return None


def parse_fill(resp) -> dict | None:
    """Extract {sz, px, oid} from a market order's filled status, if present."""
    try:
        for st in resp["response"]["data"]["statuses"]:
            if "filled" in st:
                fl = st["filled"]
                return {"sz": float(fl["totalSz"]), "px": float(fl["avgPx"]), "oid": int(fl["oid"])}
            if "error" in st:
                log.error("Order error: %s", st["error"])
    except (KeyError, TypeError, IndexError):
        pass
    return None
