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
To reach the cloud Monitor Routine, mirror that dir to a Google Drive folder on the VPS.
`rclone` is the headless-friendly choice, and **bisync** (not one-way) is required so
`control.json` flows back *down* to the VPS — the Monitor drops `control.json`
`{"pause": true}` into the Drive folder and the Executor honours it within one poll
interval (flatten + hold; `{"pause": false}` resumes). The local kill-switch
(`scripts/flatten.py`) is independent and stronger.

### 7.1 Install rclone and authorize Google Drive

```bash
sudo apt install -y rclone
```

A VPS has no browser, so don't run the OAuth step on the box. On your **laptop** (which
has rclone + a browser), run:

```bash
rclone authorize "drive"      # opens a browser, prints a JSON token to stdout
```

Copy the printed token. Then on the **VPS**, create the remote non-interactively
(`rclone config` interactive also works if you choose "No" at the auto-config prompt and
paste the same token):

```bash
sudo -u ethbot rclone config create gdrive drive \
  config_is_local=false \
  token='<PASTE THE JSON TOKEN FROM rclone authorize>'
```

This writes `~ethbot/.config/rclone/rclone.conf` (mode 600, owned by `ethbot`). Verify:

```bash
sudo -u ethbot rclone lsd gdrive:        # should list your Drive's top-level folders
```

### 7.2 Create the Drive folder and record its name

Pick a dedicated folder name and create it on the remote. This name is the `<FOLDER>`
the Monitor Routine reads — keep it in sync with `monitor/routine_prompt.md`.

```bash
sudo -u ethbot rclone mkdir gdrive:eth-trend-bot-bridge
```

> Note the exact name (`eth-trend-bot-bridge` here) and substitute it for `<FOLDER>` in
> `monitor/routine_prompt.md` when you set up the cloud Routine.

### 7.3 First sync — establish the bisync baseline

The very first bisync **must** use `--resync` to build the baseline listings; without it
bisync refuses to run. Make sure `data/bridge` has at least one `state.json` first (run
`python -m src.loop --once` from §5 if needed):

```bash
sudo -u ethbot rclone bisync \
  /opt/eth-trend-bot/data/bridge gdrive:eth-trend-bot-bridge \
  --resync --create-empty-src-dirs --verbose
```

(`rclone` here is the apt-installed binary at `/usr/bin/rclone`; running it as `ethbot`
picks up that user's `rclone.conf` from §7.1.)

### 7.4 Schedule recurring bisync (systemd timer)

Use a systemd timer rather than cron — it runs cleanly as the `nologin` `ethbot` user,
logs to the journal, and won't stack overlapping runs. Two ready-to-use unit files ship
in `deploy/`; install them as-is if your folder name is `eth-trend-bot-bridge`, otherwise
edit the bisync paths first:

```bash
sudo cp /opt/eth-trend-bot/deploy/eth-trend-bot-bisync.service /etc/systemd/system/
sudo cp /opt/eth-trend-bot/deploy/eth-trend-bot-bisync.timer   /etc/systemd/system/
```

For reference, their contents are:

`deploy/eth-trend-bot-bisync.service` → `/etc/systemd/system/eth-trend-bot-bisync.service`

```ini
[Unit]
Description=rclone bisync of eth-trend-bot state bridge <-> Google Drive
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=ethbot
ExecStart=/usr/bin/rclone bisync \
  /opt/eth-trend-bot/data/bridge gdrive:eth-trend-bot-bridge \
  --create-empty-src-dirs \
  --conflict-resolve newer \
  --log-file /opt/eth-trend-bot/data/rclone-bisync.log \
  --log-level INFO
```

`deploy/eth-trend-bot-bisync.timer` → `/etc/systemd/system/eth-trend-bot-bisync.timer`

```ini
[Unit]
Description=Run eth-trend-bot state-bridge bisync every 2 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=2min
AccuracySec=15s

[Install]
WantedBy=timers.target
```

Enable and start:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now eth-trend-bot-bisync.timer
```

Verify and inspect:

```bash
systemctl list-timers eth-trend-bot-bisync.timer     # next/last run
systemctl status eth-trend-bot-bisync.service        # last run result
tail -f /opt/eth-trend-bot/data/rclone-bisync.log    # sync detail
```

> **Prefer cron?** The equivalent line in `ethbot`'s crontab
> (`sudo -u ethbot crontab -e`) is:
> ```
> */2 * * * * /usr/bin/rclone bisync /opt/eth-trend-bot/data/bridge gdrive:eth-trend-bot-bridge --create-empty-src-dirs --conflict-resolve newer >> /opt/eth-trend-bot/data/rclone-bisync.log 2>&1
> ```
> The timer is preferred because cron for a `nologin` system user is fiddly and gives no
> overlap protection.

### 7.5 Recovery if bisync gets stuck

If a run aborts (network blip mid-sync, or "cannot find prior listing"), bisync may
refuse subsequent runs until you re-baseline. Re-run the §7.3 `--resync` command once by
hand; normal 2-minute runs resume afterwards. Since `state.json` is rewritten every cycle
and `control.json` is small and idempotent, a forced resync loses nothing.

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
