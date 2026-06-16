"""SQLite persistence: decisions, orders, fills, daily PnL, control (kill-switch).

Because the loop is idempotent, persistence is for AUDIT and PnL, not correctness —
a fresh start re-reads live exchange state and re-converges to target. The one piece
of real state here is the kill-switch latch (control table), the single source of
truth in Phase 1 (control.json is a Phase 2 addition).
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from src.config import REPO_ROOT

DEFAULT_DB_PATH = REPO_ROOT / "data" / "bot.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_ms INTEGER NOT NULL,
    fast_ma REAL, slow_ma REAL,
    target_side TEXT, target_notional REAL,
    position_szi REAL,
    action TEXT,
    note TEXT
);
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_ms INTEGER NOT NULL,
    side TEXT, sz REAL, px REAL,
    oid INTEGER, kind TEXT, status TEXT,
    raw TEXT
);
CREATE TABLE IF NOT EXISTS fills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts_ms INTEGER NOT NULL,
    side TEXT, sz REAL, px REAL,
    closed_pnl REAL, fee REAL,
    oid INTEGER, tid INTEGER UNIQUE, dir TEXT
);
CREATE TABLE IF NOT EXISTS pnl_daily (
    day TEXT PRIMARY KEY,
    realized_usd REAL, funding_usd REAL, unrealized_usd REAL, total_usd REAL,
    updated_ms INTEGER
);
CREATE TABLE IF NOT EXISTS control (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    kill_switch INTEGER NOT NULL DEFAULT 0,
    paused INTEGER NOT NULL DEFAULT 0,
    reason TEXT,
    updated_ms INTEGER
);
"""


@dataclass
class ControlState:
    kill_switch: bool
    paused: bool
    reason: str | None


class Store:
    def __init__(self, db_path: Path | str = DEFAULT_DB_PATH):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.db_path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.execute(
            "INSERT OR IGNORE INTO control (id, kill_switch, paused) VALUES (1, 0, 0)"
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # --- audit writes ---
    def record_decision(self, ts_ms, fast_ma, slow_ma, target_side, target_notional,
                        position_szi, action, note=""):
        self.conn.execute(
            "INSERT INTO decisions (ts_ms, fast_ma, slow_ma, target_side, target_notional, "
            "position_szi, action, note) VALUES (?,?,?,?,?,?,?,?)",
            (ts_ms, fast_ma, slow_ma, target_side, target_notional, position_szi, action, note),
        )
        self.conn.commit()

    def record_order(self, ts_ms, side, sz, px, oid, kind, status, raw=""):
        self.conn.execute(
            "INSERT INTO orders (ts_ms, side, sz, px, oid, kind, status, raw) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (ts_ms, side, sz, px, oid, kind, status, str(raw)),
        )
        self.conn.commit()

    def record_fill(self, ts_ms, side, sz, px, closed_pnl, fee, oid, tid, direction):
        self.conn.execute(
            "INSERT OR IGNORE INTO fills (ts_ms, side, sz, px, closed_pnl, fee, oid, tid, dir) "
            "VALUES (?,?,?,?,?,?,?,?,?)",
            (ts_ms, side, sz, px, closed_pnl, fee, oid, tid, direction),
        )
        self.conn.commit()

    def upsert_pnl_daily(self, day, realized, funding, unrealized):
        total = realized + funding + unrealized
        self.conn.execute(
            "INSERT INTO pnl_daily (day, realized_usd, funding_usd, unrealized_usd, total_usd, "
            "updated_ms) VALUES (?,?,?,?,?, strftime('%s','now')*1000) "
            "ON CONFLICT(day) DO UPDATE SET realized_usd=excluded.realized_usd, "
            "funding_usd=excluded.funding_usd, unrealized_usd=excluded.unrealized_usd, "
            "total_usd=excluded.total_usd, updated_ms=excluded.updated_ms",
            (day, realized, funding, unrealized, total),
        )
        self.conn.commit()

    def recent_fills(self, limit: int = 5) -> list[dict]:
        rows = self.conn.execute(
            "SELECT ts_ms, side, sz, px, closed_pnl, dir FROM fills ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def orders_in_last_minute(self, now_ms: int) -> int:
        cur = self.conn.execute(
            "SELECT COUNT(*) AS n FROM orders WHERE ts_ms >= ?", (now_ms - 60_000,)
        )
        return int(cur.fetchone()["n"])

    # --- control / kill-switch ---
    def get_control(self) -> ControlState:
        row = self.conn.execute(
            "SELECT kill_switch, paused, reason FROM control WHERE id = 1"
        ).fetchone()
        return ControlState(bool(row["kill_switch"]), bool(row["paused"]), row["reason"])

    def set_kill_switch(self, on: bool, reason: str = "") -> None:
        self.conn.execute(
            "UPDATE control SET kill_switch=?, reason=?, updated_ms=strftime('%s','now')*1000 "
            "WHERE id=1",
            (1 if on else 0, reason),
        )
        self.conn.commit()

    def set_pause(self, on: bool, reason: str = "") -> None:
        self.conn.execute(
            "UPDATE control SET paused=?, reason=?, updated_ms=strftime('%s','now')*1000 WHERE id=1",
            (1 if on else 0, reason),
        )
        self.conn.commit()
