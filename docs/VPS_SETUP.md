# VPS Setup — eth-trend-bot Executor (Trust Zone A)

Step-by-step provisioning for the long-running Executor on a small VPS, supervised by
systemd. Grounded in this repo's deploy artifacts: `deploy/eth-trend-bot.service`,
`.env.example`, `config.toml.example`.

> **Testnet only.** The entire build runs on Hyperliquid testnet until the
> `docs/PHASE3_CHECKLIST.md` gate passes. `loop.py` refuses to start on mainnet until
> that gate is built. Use throwaway testnet values for all secrets in v1.

The systemd unit hardcodes `User=ethbot` and `WorkingDirectory=/opt/eth-trend-bot`, so
this guide uses those throughout — you can install the unit file as-is.

## 0. Provision the box

A tiny VPS is plenty — the Executor is a single `while True` + `sleep` loop.

- **Size:** 1 vCPU / 1 GB RAM, ~10 GB disk (cheapest DigitalOcean / Hetzner / Vultr tier).
- **OS:** Ubuntu 22.04 or 24.04 LTS.
- **Region:** anything with stable connectivity; latency is not critical (1h candles,
  5-min poll).

Initial hardening, as a sudo user:

```bash
sudo apt update && sudo apt upgrade -y
sudo apt install -y python3-venv python3-pip git ufw
# SSH key auth only — set PasswordAuthentication no in /etc/ssh/sshd_config
sudo ufw allow OpenSSH && sudo ufw --force enable
```

The bot makes only **outbound** HTTPS to Hyperliquid + Telegram, so no inbound ports
beyond SSH are needed.

## 1. Create the service user and directory

```bash
sudo useradd --system --create-home --shell /usr/sbin/nologin ethbot
sudo mkdir -p /opt/eth-trend-bot
sudo chown ethbot:ethbot /opt/eth-trend-bot
```

## 2. Deploy the code

```bash
sudo -u ethbot git clone <your-repo-url> /opt/eth-trend-bot
cd /opt/eth-trend-bot
sudo -u ethbot python3 -m venv .venv
sudo -u ethbot .venv/bin/pip install -r requirements.txt
```

## 3. Configure secrets (`.env`)

```bash
sudo -u ethbot cp .env.example .env
sudo -u ethbot nano /opt/eth-trend-bot/.env
sudo chmod 600 /opt/eth-trend-bot/.env   # readable only by ethbot
```

Fill in:

- `AGENT_PRIVATE_KEY` — the **agent** (trade-only) key, approved under your main wallet.
- `MAIN_WALLET_ADDRESS` — your **main** wallet's public address. All account reads use
  this, never the agent address (querying with the agent address returns empty).
- `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` — for alerts.

## 4. Configure `config.toml`

```bash
sudo -u ethbot cp config.toml.example config.toml
sudo -u ethbot nano /opt/eth-trend-bot/config.toml
```

Confirm `env = "testnet"` under `[exchange]`. This is also enforced in code.

## 5. Smoke-test before enabling the service

Run the Step 0 spike and a single cycle manually so config/auth errors surface before
systemd starts looping:

```bash
sudo -u ethbot .venv/bin/python scripts/step0_spike.py   # auth → order → cancel → fill → flatten
sudo -u ethbot .venv/bin/python -m src.loop --once       # one strategy cycle
sudo -u ethbot .venv/bin/python -m pytest tests/ -q      # 33 tests
```

> **Testnet quirk:** the testnet ETH oracle can drift several % from the order book, so
> entries may skip cleanly with `entry_skip_oracle_band`. That is expected, not a
> failure. It does not occur on mainnet (oracle ≈ mid).

## 6. Install and start the systemd service

The unit file is ready to use as-is given the user/path above:

```bash
sudo cp /opt/eth-trend-bot/deploy/eth-trend-bot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now eth-trend-bot
```

Verify and tail logs:

```bash
systemctl status eth-trend-bot
journalctl -u eth-trend-bot -f
```

`Restart=always` / `RestartSec=5` means the service self-heals on crash. Because the
loop is idempotent — it re-reads live exchange state and reconciles to the target
position every cycle — a restart simply re-converges; no state recovery is needed.

## 7. State bridge for the cloud Monitor (Phase 2)

The Executor writes `state.json` into `[state].bridge_dir` (`data/bridge`) each cycle.
To reach the cloud Monitor Routine, point a Google Drive sync at that dir on the VPS —
`rclone` is the headless-friendly choice:

```bash
sudo apt install -y rclone
sudo -u ethbot rclone config              # set up a Drive remote (interactive, one-time)
# then run rclone bisync of /opt/eth-trend-bot/data/bridge <-> Drive on a 1-2 min cron
```

Use **bisync** (not one-way) so `control.json` flows back *down* to the VPS — the
Monitor drops `control.json` `{"pause": true}` into the Drive folder and the Executor
honours it within one poll interval (flatten + hold; `{"pause": false}` resumes). The
local kill-switch (`scripts/flatten.py`) is independent and stronger.

## 8. Emergency controls (run on the VPS)

```bash
sudo -u ethbot .venv/bin/python -m scripts.flatten     # close position + LATCH kill-switch
sudo -u ethbot .venv/bin/python -m scripts.clear_kill  # clear kill-switch → resume next cycle
```

The kill-switch is a latch in SQLite (`data/bot.db`, `control` table). Once set, the
loop forces flat and will not re-enter until cleared — even across restarts.

## 9. Redeploys

Rotate the agent key on every redeploy; never reuse a key. Then:

```bash
cd /opt/eth-trend-bot
sudo -u ethbot git pull
sudo -u ethbot .venv/bin/pip install -r requirements.txt
sudo systemctl restart eth-trend-bot
```
