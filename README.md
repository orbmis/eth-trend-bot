# eth-trend-bot

A deliberately minimal, autonomous bot that runs **one fixed strategy** on
**Hyperliquid ETH perpetuals**, **testnet first**. The point of v1 is to harden the
*system* — the loop, the risk rails, the kill-switch, the monitoring — **not** to
capture alpha. The strategy is a placeholder chosen for implementation simplicity.

> ⚠️ **Not financial advice.** The strategy is illustrative and is not expected to be
> profitable. The bot trades on **testnet only** until the [Phase 3 promotion
> checklist](docs/PHASE3_CHECKLIST.md) passes.

## Status

| Phase | What | State |
|---|---|---|
| Step 0 | Auth → order → reconcile spike | ✅ passed on testnet |
| Phase 1 | Deterministic core + idempotent loop | ✅ built, 33 tests |
| Phase 2 | State bridge + soft-pause + cloud Monitor | ✅ built |
| Phase 3 | Mainnet promotion gate | ⏳ checklist + tooling; gate not yet cleared |

## Design in one screen

- **Deterministic core, advisory LLM.** The component that signs orders (the
  **Executor**) is plain, auditable Python with **no LLM calls**. The "agentic" layer
  is an external, read-only cloud Claude Routine (the **Monitor**) that may at most
  request a pause — it never holds the agent key and never opens or sizes a position.
- **Idempotent loop.** Each cycle computes a *target position* and reconciles
  actual → target by re-reading **live** exchange state. Restart-safe; no double-entry.
- **Deterministic rails are the real safety net.** Hard stops (loss limits, margin
  floor, staleness, etc.) are local, synchronous, model-free, and run before every
  reconcile. The Monitor's pause is a soft overlay on top.

```
Hyperliquid testnet (Info + Exchange, EIP-712)
        ▲ reads / signs
   ┌────┴───────────────────────────────┐
   │ EXECUTOR (VPS, systemd, holds agent │  Trust Zone A
   │ key): read → decide → guard → recon │
   │ → record (SQLite) → publish state   │
   └──────────────┬──────────────────────┘
        state.json │ ▲ control.json
                   ▼ │
            Google Drive bridge
                   ▲ │
   ┌───────────────┴─┴───────────────────┐
   │ MONITOR (hourly cloud Claude Routine │  Trust Zone B
   │ — observe only, may soft-pause)      │
   └──────────────────────────────────────┘
```

Strategy (v1): single-asset **MA crossover, long-or-flat, fixed notional** on ETH 1h
candles — `fast > slow → long`, else `flat`. No shorting. Funding is part of PnL from
day one.

## Layout

```
src/        config, exchange_client, market_data, strategy (pure), risk (rails),
            reconcile, store (SQLite), alerts (Telegram), state_publish, control, loop
scripts/    step0_spike, flatten, clear_kill, verify_alerts, verify_revocation
deploy/     eth-trend-bot.service (systemd)
monitor/    routine_prompt.md (cloud Monitor prompt)
tests/      test_strategy, test_risk, test_reconcile, test_control_state
docs/       PHASE3_CHECKLIST.md
```

## Quick start (testnet)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -U pip && pip install -r requirements.txt

cp config.toml.example config.toml      # keep env = "testnet"
cp .env.example .env                     # then fill in the secrets below
```

`.env` (gitignored):
```
AGENT_PRIVATE_KEY=0x...     # the AGENT key (trade-only), approved under your main wallet
MAIN_WALLET_ADDRESS=0x...   # your MAIN wallet public address (used for ALL account reads)
TELEGRAM_BOT_TOKEN=...      # optional; alerts log to stdout if unset
TELEGRAM_CHAT_ID=...
```

Prerequisites you set up manually: generate an agent keypair, **approve the agent**
under your main wallet at `app.hyperliquid-testnet.xyz/API`, and **fund** the testnet
perp account (faucet → spot → transfer spot→perp in the UI; agents can't move funds).

Validate the full path end-to-end, then run a single loop cycle:
```bash
python scripts/step0_spike.py     # auth → order → cancel → fill → flatten
python -m src.loop --once         # one strategy cycle (smoke test)
python -m src.loop                # supervised loop, forever
```

## Operating

```bash
python -m scripts.flatten         # emergency: close position + LATCH kill-switch
python -m scripts.clear_kill      # clear kill-switch + pause → resume next cycle
```

- **Deploy** the Executor under systemd with `deploy/eth-trend-bot.service`
  (`Restart=always`). Testnet only — `loop.py` refuses to start on mainnet.
- **Monitor** (Phase 2): the loop publishes `state.json` to `[state].bridge_dir` each
  cycle; sync that folder to Google Drive and set up the hourly **cloud** Routine from
  `monitor/routine_prompt.md` (at `claude.ai/code/routines`, **not** the desktop
  scheduler). It reads `state.json` and may write `control.json {"pause": true}`, which
  the loop honours within one poll interval.

See [`RUNBOOK.md`](RUNBOOK.md) for full operations and the safety model.

## Tests

```bash
python -m pytest tests/ -q        # 33 tests: pure strategy, every risk rail,
                                  # order/fill recording, control/state plumbing
```

## Configuration

All tunables live in `config.toml` (committed example: `config.toml.example`); secrets
in `.env`. The testnet↔mainnet switch is the single `[exchange].env` value. Key knobs:
strategy `fast_ma`/`slow_ma`/`notional_usd`/`leverage`, the `[risk]` rail thresholds,
`[loop].poll_interval_sec`, and `[state]` bridge settings.

## Invariants (see [`CLAUDE.md`](CLAUDE.md))

1. Build strictly in brief order; Step 0 gates Phase 1.
2. The Executor contains **no LLM calls** in v1.
3. The loop is idempotent — always re-read live state from the exchange.
4. Verify Hyperliquid SDK method signatures against the installed package before use.
5. **Testnet only** until the Phase 3 checklist passes.
6. Query account data with the **MAIN** wallet address, never the agent address.

## Known caveat

Hyperliquid **testnet's** ETH oracle can sit several % from the order book; marketable
buys "too far from oracle" are rejected, so the loop skips entries cleanly
(`entry_skip_oracle_band`) until the feed reconverges. This does not occur on mainnet
(oracle ≈ mid).

## Documents

- [`ARCHITECTURE.md`](ARCHITECTURE.md) — design, trust zones, rails, custody
- [`BUILD_BRIEF.md`](BUILD_BRIEF.md) — build sequence + acceptance criteria
- [`RUNBOOK.md`](RUNBOOK.md) — run / emergency / monitoring ops + safety model
- [`docs/VPS_SETUP.md`](docs/VPS_SETUP.md) — provision + deploy the Executor on a VPS
- [`docs/PHASE3_CHECKLIST.md`](docs/PHASE3_CHECKLIST.md) — mainnet promotion gate
- [`monitor/routine_prompt.md`](monitor/routine_prompt.md) — cloud Monitor prompt
- [`CLAUDE.md`](CLAUDE.md) — non-negotiable invariants for contributors
