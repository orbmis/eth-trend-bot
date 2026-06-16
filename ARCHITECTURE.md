# ARCHITECTURE.md — ETH Perp Trend Bot (v1)

> Working name: `eth-trend-bot`. Rename freely.

## 1. Purpose & scope

v1 is a deliberately minimal, autonomous bot that runs **one fixed strategy** on
**Hyperliquid ETH perpetuals**, on **testnet first**. The point of v1 is to harden
the *system* — the loop, the risk rails, the kill-switch, the monitoring — **not**
to capture alpha. The strategy below is a placeholder chosen for implementation
simplicity; replacing it later is a single-module change.

This is a software-architecture document, not financial advice. The chosen strategy
is illustrative and is not expected to be profitable.

**v1 non-goals (deferred):** shorting, multiple assets, backtesting, LLM-driven
parameter tuning, advanced order types (TWAP / post-only), dashboards.

## 2. Core design principles

1. **Deterministic core, advisory LLM.** The component that signs orders is plain,
   auditable Python. The LLM never holds the agent key and never opens or sizes a
   position.
2. **Idempotent loop.** Each cycle computes a *target position* and reconciles
   actual → target, rather than reacting to events. Restart-safe; removes a whole
   class of double-entry bugs. State is for audit and PnL, not for correctness.
3. **Two trust zones.** The **Executor** signs; the **Monitor** only observes and
   may, at most, *pause*. The Monitor can only ever make the system **more**
   conservative — never more aggressive.
4. **Rails are the safety net, not the LLM.** Hard stops are deterministic, local,
   synchronous, and model-free. The LLM pause is a soft overlay on top of them.

## 3. System overview

```
                          Hyperliquid testnet API
                          (Info + Exchange, EIP-712)
                                   ▲   │
                          signs    │   │  reads candles / account
                          orders   │   ▼
   ┌──────────────────────────────────────────────────────┐
   │  EXECUTOR  (long-running process on a VPS)             │   TRUST ZONE A
   │  • reads market + account state                        │   (holds agent key,
   │  • computes target position (pure strategy fn)         │    signs, trades)
   │  • runs deterministic risk rails  ── trips kill-switch │
   │  • reconciles actual → target                          │
   │  • writes SQLite (audit/PnL) + Telegram alerts         │
   │  • publishes state.json  ───────────┐                  │
   │  • polls control.json   ◄───────────┼──────┐           │
   └─────────────────────────────────────┼──────┼──────────┘
                                          ▼      │
                               Google Drive (state bridge)
                                          ▲      │
                                   reads  │      │ writes (optional, Phase 2)
   ┌──────────────────────────────────────┼──────┼──────────┐
   │  MONITOR  (cloud Claude Code Routine, claude.ai/code)   │  TRUST ZONE B
   │  • hourly, runs on Anthropic infra (laptop off)         │  (observe only;
   │  • reads state.json, assesses vs thresholds             │   may soft-pause;
   │  • writes a health briefing → you (Slack/app)           │   NO agent key)
   │  • may web-search for ETH news context                  │
   │  • optional: writes control.json pause=true on anomaly  │
   └─────────────────────────────────────────────────────────┘
```

## 4. The trading loop

Runs every `poll_interval_sec` (default 300s; strategy evaluated on 1h candles):

1. **Read** — candles, mark price, account state, funding (`Info` API).
2. **Decide** — compute MAs → target position (pure function).
3. **Guard** — run risk rails. If any trip, or `control.json` says pause →
   force target = flat and set the kill-switch.
4. **Reconcile** — diff target vs actual position → place/close orders (`Exchange`).
5. **Record** — write decision, orders, fills to SQLite.
6. **Publish** — write `state.json` (price, MAs, position, PnL, fills, funding,
   rail status) to the Drive bridge for the Monitor.

Wrapped in `tenacity` retry/backoff. On unrecoverable error → alert + halt (do not
trade blind).

## 5. Strategy spec (v1)

Single-asset **moving-average crossover, long-or-flat, fixed notional**.

- Asset: **ETH** perp. Timeframe: **1h** candles.
- Fast SMA **20**, slow SMA **50** (configurable).
- Target position is a pure function of state:
  - `fast > slow` → target = **long**, fixed `notional_usd`.
  - `fast <= slow` → target = **flat**.
- **No shorting.** Long-or-flat caps downside to the open position and avoids the
  unbounded-inventory problem a grid has in a trend.
- Funding is paid/earned while the perp is open → **funding is part of PnL from day
  one**.

```python
def decide_target(closes: list[float], cfg) -> Target:
    fast = sma(closes, cfg.fast_ma)
    slow = sma(closes, cfg.slow_ma)
    if fast > slow:
        return Target(side="long", notional_usd=cfg.notional_usd)
    return Target(side="flat", notional_usd=0.0)
```

Reconciliation rules:
- Target long + currently flat → set leverage, `market_open` buy for
  `notional_usd / mark_price` (respect size decimals from `meta`).
- Target flat + currently long → `market_close` (reduce-only).
- Already aligned within tolerance → no-op.
- Never flip directly to short.

## 6. Risk rails (deterministic, in the Executor, outside LLM reach)

Evaluated **before** reconcile every cycle. Any breach → force flat + trip
kill-switch + alert.

| Rail | Default | Action on breach |
|---|---|---|
| Max position notional | $150 | clamp / refuse new entry |
| Max leverage | 3x | clamp |
| Per-trade loss limit | $25 | flatten + kill-switch |
| Daily loss limit | $50 | flatten + kill-switch |
| Margin-ratio floor | 0.15 | flatten + kill-switch |
| Candle staleness | 90 min | skip cycle (no trade) |
| Mark vs mid deviation | 1.0% | skip cycle (no trade) |
| Max orders / minute | 6 | throttle |

**Kill-switch:** a single source of truth (a row in SQLite + a `control.json`
flag). When set: flatten to zero and halt trading until manually cleared. The
deterministic rails are the *primary* safety net; the Monitor's pause is secondary.

## 7. Runtime model

**Executor — supervised process, no agent framework.** A plain Python
`while True` + `time.sleep` loop, supervised by **systemd** (`Restart=always`) on a
small VPS, or a Docker container with `restart: unless-stopped`. This is the only
component that holds the agent key and signs. Keep it dumb and auditable. No Celery,
no queue, no LLM in the codebase for v1.

**Monitor — a cloud Claude Code Routine, not the desktop variant.** Set it up at
`claude.ai/code/scheduled` so it runs on Anthropic's infrastructure on a cron
schedule with your laptop off. **Do not** use the Cowork/desktop scheduled task for
this — that only runs while your machine is on and the app is open, and silently
skips missed intervals, which is unacceptable for monitoring an always-on bot.

**State bridge.** The Monitor is stateless and cloud-hosted; it cannot see the
Executor's SQLite. The Executor publishes `state.json` to Drive each cycle; the
Monitor reads it via the Drive connector. For the optional auto-pause (Phase 2), the
Monitor writes `control.json` to Drive and the Executor polls it at the top of each
loop. v1 floor: the Monitor only *alerts you*, and you (or the deterministic rails)
trip the kill-switch — full auto-pause is an explicit Phase 2 add.

**Tradeoff registered:** externalizing the LLM makes its pause *best-effort*
(cron cadence, plan quota, AI output can be wrong) rather than synchronous in-loop.
That is acceptable **only because the deterministic rails are the real net.** If you
ever need the LLM to halt trading immediately and reliably, that authority must move
back inside the Executor as a local in-loop call.

## 8. Wallet & custody

On Hyperliquid the "agent wallet" is a **role, not a product**: a hot, trade-only
ECDSA key your main account approves via `approveAgent`. It can place/manage orders
but **cannot withdraw**, is revocable, and carries an expiry.

- **v1 (testnet) — Tier 0:** generate a fresh key with `eth_account`, store the
  secret in a gitignored `.env`, load it into `Exchange`. Set `account_address` to
  your **main** wallet's public address; the secret is the **agent** key. Give this
  bot its own dedicated, **named** agent. Rotate the key on redeploy; never reuse a
  deregistered agent address (nonce pruning → replay risk).
- **Mainnet gate — Tier 1:** move the secret into a secrets manager (or OS
  keychain); keep the **main** key on hardware (it only ever signs the one-time
  `approveAgent`). Set the agent expiry; revoke when idle.
- **Optional later — Tier 2:** Turnkey for policy-scoped enclave signing (it has a
  first-class Hyperliquid EIP-712 guide); Privy server wallets if multi-tenant.
- **Do NOT** use the smart-account / delegation stack (ERC-7702 / 7579 / 7710 /
  7715) here. Hyperliquid's agent is a plain EOA signer over EIP-712 L1 actions;
  the delegation primitives are orthogonal to the HyperCore trading path and would
  add complexity without mapping onto the agent role. Keep the agent a scoped EOA.

## 9. Persistence

SQLite (`data/bot.db`). Tables: `decisions`, `orders`, `fills`, `pnl_daily`,
`control` (kill-switch + pause state). Because the loop is idempotent, persistence
is for **audit and PnL**, not correctness — a fresh start re-converges to target.

## 10. Configuration

All tunables live in `config.toml`; secrets in `.env`. The testnet↔mainnet switch is
a single config value that selects `constants.TESTNET_API_URL` vs `MAINNET_API_URL`.
See `config.toml.example` in the build brief.

## 11. Environments & promotion

Build and validate entirely on **testnet**. Promote to **mainnet at trivial size**
only after the Phase 3 checklist passes (see build brief): continuous testnet uptime
for N days, kill-switch fired in anger, loss limits verified, reconcile verified
after a forced crash, agent-wallet revocation tested, alerting confirmed.

## 12. Deferred backlog (revisit later)

Shorting / long-short symmetry · multiple assets · a proper backtester · LLM-driven
bounded parameter tuning (in-loop, clamped allowlist) · funding-aware sizing ·
WebSocket streaming instead of polling · TWAP / post-only order types · vault or
subaccount isolation · a dashboard.
