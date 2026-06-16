# BUILD_BRIEF.md — ETH Perp Trend Bot (v1)

> **Read `ARCHITECTURE.md` first.** This brief is the build sequence and acceptance
> criteria. Build strictly in order. **Step 0 gates everything** — do not start
> Phase 1 until it passes.

## 0. Ground rules for the build

- Target environment is **Hyperliquid testnet** for the entire build.
- The Executor must contain **no LLM calls** in v1. The "agentic" layer is the
  external Claude Routine (Phase 2).
- The strategy is a **pure function**; keep it trivially unit-testable and swappable.
- The loop is **idempotent** (compute target → reconcile). Never assume prior state
  is correct; always re-read from the exchange.
- **Verify all SDK method signatures against the installed version's `examples/`
  directory** before relying on them — they shift between releases. The names below
  are a guide, not gospel.

## 1. Stack

- Python **3.11+**
- `hyperliquid-python-sdk` (official: `hyperliquid-dex/hyperliquid-python-sdk`)
- `eth_account` (agent key handling)
- `tenacity` (retry/backoff)
- `tomllib` (stdlib, config) · `sqlite3` (stdlib, persistence)
- Telegram alerts: `python-telegram-bot`, or raw `requests` to the Bot API
- `pytest` for tests

```bash
python -m venv .venv && source .venv/bin/activate
pip install -U pip
pip install hyperliquid-python-sdk eth-account tenacity python-telegram-bot pytest
```

## 2. Repo layout

```
eth-trend-bot/
  config.toml                 # all tunables (committed: config.toml.example)
  .env                        # AGENT_PRIVATE_KEY, MAIN_WALLET_ADDRESS, TG creds
  .gitignore                  # .env, data/*.db, config.toml
  requirements.txt
  src/
    config.py                 # load + validate config.toml and .env
    exchange_client.py        # Info/Exchange construction + auth
    market_data.py            # candles, MAs, mark price, funding
    strategy.py               # decide_target(): PURE function
    risk.py                   # deterministic rails -> RiskResult
    reconcile.py              # diff target vs actual -> place/close orders
    store.py                  # SQLite: decisions, orders, fills, pnl, control
    alerts.py                 # Telegram
    state_publish.py          # write state.json to Drive bridge
    control.py                # read control.json (pause/kill-switch)
    loop.py                   # main supervised loop (entrypoint)
  scripts/
    step0_spike.py            # the gating spike (Step 0)
    flatten.py                # manual emergency flatten + halt
  deploy/
    eth-trend-bot.service     # systemd unit
    Dockerfile                # optional
  monitor/
    routine_prompt.md         # the Claude Routine prompt (Phase 2)
  tests/
    test_strategy.py
    test_risk.py
  data/
    bot.db                    # gitignored
```

## 3. Config & secrets

`config.toml.example`:

```toml
[exchange]
env   = "testnet"      # testnet | mainnet
asset = "ETH"

[strategy]
interval     = "1h"
fast_ma      = 20
slow_ma      = 50
notional_usd = 100     # fixed position size when long
leverage     = 2

[risk]
max_notional_usd          = 150
max_leverage              = 3
per_trade_loss_limit_usd  = 25
daily_loss_limit_usd      = 50
margin_ratio_floor        = 0.15
max_orders_per_min        = 6
max_candle_staleness_min  = 90
max_mark_mid_deviation_pct = 1.0

[loop]
poll_interval_sec = 300

[state]
publish_target = "drive"          # drive | http | none
state_filename = "state.json"
control_filename = "control.json"

[alerts]
telegram_enabled = true
```

`.env` (gitignored):

```
AGENT_PRIVATE_KEY=0x...        # the AGENT key (trade-only)
MAIN_WALLET_ADDRESS=0x...      # your MAIN wallet PUBLIC address
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID=...
```

## 4. SDK touchpoints (verify against `examples/`)

```python
from hyperliquid.info import Info
from hyperliquid.exchange import Exchange
from hyperliquid.utils import constants
from eth_account import Account

base_url = constants.TESTNET_API_URL  # vs MAINNET_API_URL
agent = Account.from_key(AGENT_PRIVATE_KEY)

info = Info(base_url, skip_ws=True)
exchange = Exchange(agent, base_url, account_address=MAIN_WALLET_ADDRESS)

# READS (Info)
info.candle_snapshot(coin, interval, start_ms, end_ms)   # OHLC for MAs
info.user_state(MAIN_WALLET_ADDRESS)                     # positions, margin
info.all_mids()                                          # mark/mid price
info.meta()                                              # asset index + size decimals
# funding: via info metaAndAssetCtxs / predicted funding (confirm method name)

# WRITES (Exchange)
exchange.update_leverage(leverage, coin, is_cross=True)
exchange.market_open(coin, is_buy=True, sz=size_eth)     # enter long
exchange.market_close(coin)                              # exit (reduce-only)
exchange.order(coin, is_buy, sz, limit_px, order_type)   # for the spike test
exchange.cancel(coin, oid)
```

> **Pitfall:** query account data with the **main** address, not the agent address —
> querying with the agent returns empty.

## 5. Build sequence

### Step 0 — gating spike (`scripts/step0_spike.py`) — MUST PASS FIRST

Prove the auth → order → reconcile path end-to-end on testnet before any strategy
logic exists.

**Acceptance:**
1. Construct `Info` + `Exchange` with the agent key; read `user_state` for the main
   address successfully.
2. Pull ETH 1h candles and print the last few closes.
3. Place a **tiny resting limit order** far from mid; confirm it appears in open
   orders; cancel it; confirm it's gone.
4. Place a **tiny market order**; confirm the fill appears in `user_state`.
5. `market_close` to flatten; confirm position is zero.
6. Everything logged to stdout.

❌ Do not proceed to Phase 1 until all six pass.

### Phase 1 — deterministic core (testnet)

Build `config`, `exchange_client`, `market_data`, `strategy`, `risk`, `reconcile`,
`store`, `alerts`, `loop`. Wire the full 6-step loop from ARCHITECTURE §4.

**Acceptance:**
- `decide_target` is pure and unit-tested (crossover up → long; down → flat;
  equal → flat) — `tests/test_strategy.py`.
- Risk rails unit-tested: each rail trips correctly and forces flat + kill-switch —
  `tests/test_risk.py`.
- Loop runs continuously on testnet: opens a long on an up-crossing, closes on a
  down-crossing, no-ops when aligned.
- **Idempotency:** kill the process mid-position and restart — it re-reads state and
  does **not** double-enter.
- Kill-switch: setting it flattens and halts; clearing it resumes.
- `flatten.py` flattens and halts on demand.
- SQLite records decisions/orders/fills; daily PnL includes funding.
- Telegram fires on: entry, exit, every rail trip, kill-switch, and errors.

### Phase 2 — monitoring + cloud Routine

1. `state_publish.py`: write `state.json` (price, fast/slow MA, position, daily PnL,
   recent fills, funding, each rail's status, kill-switch state) to Drive each cycle.
2. `control.py`: poll `control.json` at the top of the loop; honour `pause=true`.
3. Create the Routine at `claude.ai/code/scheduled` (cloud, **not** desktop) using
   `monitor/routine_prompt.md`. Schedule hourly.

**Acceptance:**
- Routine reads `state.json` and posts a readable health briefing to you.
- Routine flags anomalies (stale state, drawdown near a limit, repeated rail trips).
- Optional auto-pause: Routine writes `control.json pause=true`; Executor flattens
  within one poll interval. (If you skip auto-pause in v1, the briefing must still
  tell you clearly to act, and you trip the kill-switch manually.)
- Reminder in the runbook: the deterministic rails remain the primary net; the
  Routine is a soft overlay.

### Phase 3 — mainnet promotion gate

Flip `env = "mainnet"`, start at **trivial size**, only after the checklist passes.

**Checklist (all must be true):**
- [ ] N consecutive days of testnet uptime with no unhandled crashes.
- [ ] Kill-switch fired in anger and verified to flatten + halt.
- [ ] Per-trade and daily loss limits each verified to trigger.
- [ ] Reconcile verified after a forced crash (no double-entry).
- [ ] Agent-wallet **revocation** tested (revoke → orders rejected as expected).
- [ ] Secrets moved to Tier 1 (secrets manager); main key on hardware; agent expiry set.
- [ ] Alerting verified end-to-end (entry, exit, rail, kill-switch, error).
- [ ] Funding correctly included in PnL.

## 6. Monitor Routine prompt (`monitor/routine_prompt.md`)

```
You are the monitor for an autonomous ETH perp trend bot. You do NOT trade and you
do NOT hold any keys. Your job is to observe and report, and at most recommend a pause.

1. Read the latest state.json from Google Drive (folder: <FOLDER>). It contains:
   price, fast_ma, slow_ma, position, daily_pnl, recent_fills, funding, rail_status,
   kill_switch, last_update_time.
2. Assess health:
   - Is state.json fresh (updated within the last ~2 poll intervals)? If stale, the
     Executor may be down — flag loudly.
   - Is daily PnL approaching the daily loss limit?
   - Have any rails tripped recently, or repeatedly?
   - Does the position match what the MA relationship implies?
   - Optionally web-search for recent ETH news that explains a large move.
3. Write a short plain-English briefing: status, position, PnL, anything notable.
   Deliver it to me (Slack/app).
4. ONLY if there is a clear anomaly (stale state + open position, drawdown near the
   limit, or repeated rail trips): write control.json with pause=true to the Drive
   folder and state clearly in the briefing that you have requested a pause.

Never recommend opening, increasing, or flipping a position. You may only ever make
the system more conservative (pause). When in doubt, report and do not pause.
```

## 7. Definition of done (v1)

The bot runs unattended on testnet for the agreed soak period, trades the strategy
correctly, survives restarts without double-entry, trips every rail on cue, alerts
reliably, and is monitored by an hourly cloud Routine — with a green Phase 3
checklist ready for a trivial-size mainnet promotion.
