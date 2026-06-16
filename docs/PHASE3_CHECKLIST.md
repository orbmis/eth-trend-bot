# Phase 3 — mainnet promotion gate

> **Do not flip `env = "mainnet"` until every box below is true.** Then promote at
> **trivial size** (ARCHITECTURE §11, BUILD_BRIEF §5). The Executor refuses to start on
> mainnet by design until this gate is cleared and that guard is removed.

Legend: **[auto]** = runnable check provided · **[drill]** = manual procedure on testnet
· **[time]** = requires soak duration · **[manual]** = real-world / wallet action.

| # | Gate item | How to verify | Status |
|---|-----------|---------------|--------|
| 1 | N consecutive days testnet uptime, no unhandled crashes | **[time]** Run under systemd (`deploy/eth-trend-bot.service`); watch `journalctl -u eth-trend-bot` and the hourly Monitor briefings for N days. | ☐ |
| 2 | Kill-switch fired in anger → flatten + halt | **[drill]** `python -m scripts.flatten` while in a position → confirm flat + subsequent cycles stay `noop_flat`; `python -m scripts.clear_kill` resumes. (Path proven in Phase 1.) | ☐ |
| 3 | Per-trade & daily loss limits each trigger | **[drill]** See "Loss-limit drill" below — temporarily lower the limit, open, observe rail trip → flatten + kill + alert, restore. (Rails unit-tested in `tests/test_risk.py`.) | ☐ |
| 4 | Reconcile after a forced crash (no double-entry) | **[drill]** See "Crash-recovery drill" below — `kill -9` mid-position, restart, confirm a single position. (Idempotency proven in Phase 1.) | ☐ |
| 5 | Agent-wallet revocation tested | **[auto]** Revoke the agent in the app, then `python -m scripts.verify_revocation` → expect REJECTED. | ☐ |
| 6 | Secrets moved to Tier 1 | **[manual]** Move `AGENT_PRIVATE_KEY` to a secrets manager / OS keychain; keep the **main** key on hardware (it only signs the one-time `approveAgent`); set the agent **expiry**; revoke when idle. | ☐ |
| 7 | Alerting verified end-to-end | **[auto]** `python -m scripts.verify_alerts` → confirm entry/exit/rail/kill/error all arrive in Telegram. | ☐ |
| 8 | Funding correctly included in PnL | **[drill]** Hold a position across a funding hour; confirm `state.json` `daily_pnl.funding_usd` becomes non-zero and matches `user_funding_history`. | ☐ |

## Loss-limit drill (item 3)

Verifies the loss rails flatten + latch the kill-switch in the real loop, without needing
a large adverse price move:

1. In `config.toml`, temporarily set a tiny limit, e.g. `per_trade_loss_limit_usd = 0.01`.
2. Run `python -m src.loop --once` to open a position (needs an oracle window where entries
   aren't skipped). The position's normal spread/fee loss immediately exceeds `0.01`.
3. Next `python -m src.loop --once` (or wait one cycle): the `per_trade_loss` rail trips →
   loop flattens, sets the kill-switch, and fires rail + kill alerts. Confirm `state.json`
   shows `kill_switch: true` and `rail_status.per_trade_loss: false`.
4. `python -m scripts.clear_kill`, then **restore** `config.toml`.
5. Repeat with `daily_loss_limit_usd` for item 3's daily half.

## Crash-recovery drill (item 4)

Verifies idempotency — a restart re-reads live state and does **not** double-enter:

1. Open a position: `python -m src.loop --once` (oracle window permitting).
2. Start the continuous loop: `python -m src.loop &` then `kill -9 %1` mid-cycle (or pull
   power on the VPS) to simulate an unclean crash.
3. Restart: `python -m src.loop --once`. Confirm the action is `noop_long` (already aligned)
   and `user_state` shows exactly **one** position of the expected size — no double-entry.

## Promotion (only after all boxes are checked)

1. Remove the mainnet start-guard in `src/loop.py` (the `is_testnet` refusal).
2. Set `config.toml` `[exchange].env = "mainnet"` and reduce `[strategy].notional_usd` to a
   **trivial** size.
3. Re-approve a fresh agent under the main wallet on **mainnet** with an expiry; load the
   secret from the Tier 1 store.
4. Start under systemd; watch the first live cycles and the Monitor closely.
