# RUNBOOK — eth-trend-bot (v1, testnet)

Operational notes for running and supervising the Executor + cloud Monitor.

## Safety model (read first)

The **deterministic risk rails + SQLite kill-switch in the Executor are the primary
safety net** — local, synchronous, model-free, evaluated every cycle before any order.
The cloud Monitor Routine is a **soft overlay**: it observes and may at most request a
*pause* via `control.json`; it never holds keys, never trades, and can only ever make
the system more conservative. Its pause is best-effort (cron cadence, plan quota, AI can
be wrong). Never rely on the Monitor as the real net.

## Run the Executor (Trust Zone A)

```bash
source .venv/bin/activate
python -m src.loop            # supervised loop, forever (use systemd in prod)
python -m src.loop --once     # single cycle (smoke test)
```

Production: install `deploy/eth-trend-bot.service` (systemd, `Restart=always`).
Testnet only — `loop.py` refuses to start on mainnet until the Phase 3 gate is built.

## Emergency controls

```bash
python -m scripts.flatten     # close any position + LATCH the kill-switch (halts trading)
python -m scripts.clear_kill  # clear kill-switch + pause -> loop resumes next cycle
```

The kill-switch is a latch in SQLite (`data/bot.db`, `control` table). Once set, the
loop forces flat and will not re-enter until cleared — even across restarts.

## Monitoring (Trust Zone B, Phase 2)

- The Executor writes `state.json` to `[state].bridge_dir` each cycle (atomic).
- Point a Google Drive sync (Drive desktop or rclone) at `bridge_dir` so the file lands
  in Drive.
- Set up the **cloud** Routine using `monitor/routine_prompt.md` at
  `claude.ai/code/scheduled` (NOT the desktop scheduler). Schedule hourly.
- The Monitor may write `control.json` `{"pause": true}` to the Drive folder; the
  Executor honours it within one poll interval (flatten + hold). `{"pause": false}`
  resumes. Manual kill-switch (`scripts/flatten.py`) is independent and stronger.

## State bridge files

- `bridge_dir/state.json` — Executor → Monitor (price, MAs, position, daily PnL incl.
  funding, recent fills, per-rail status, kill-switch, pause, freshness timestamp).
- `bridge_dir/control.json` — Monitor → Executor (`{"pause": true|false}`).

## Known testnet quirk

Hyperliquid testnet's ETH oracle can sit several % from the order book. Marketable buys
"too far from oracle" are rejected, so the loop skips entries cleanly
(`entry_skip_oracle_band`) until the feed reconverges. This does not occur on mainnet
(oracle ≈ mid).
