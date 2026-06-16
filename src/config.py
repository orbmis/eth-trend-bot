"""Load + validate config.toml and .env into a typed Config.

Secrets live in .env (gitignored); tunables in config.toml. The testnet<->mainnet
switch is a single config value (`[exchange].env`) that selects the base URL.
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from hyperliquid.utils import constants

REPO_ROOT = Path(__file__).resolve().parent.parent


class ConfigError(Exception):
    """Raised when config.toml / .env is missing or invalid."""


@dataclass(frozen=True)
class ExchangeCfg:
    env: str          # "testnet" | "mainnet"
    asset: str

    @property
    def base_url(self) -> str:
        return constants.MAINNET_API_URL if self.env == "mainnet" else constants.TESTNET_API_URL

    @property
    def is_testnet(self) -> bool:
        return self.env != "mainnet"


@dataclass(frozen=True)
class StrategyCfg:
    interval: str
    fast_ma: int
    slow_ma: int
    notional_usd: float
    leverage: int


@dataclass(frozen=True)
class RiskCfg:
    max_notional_usd: float
    max_leverage: int
    per_trade_loss_limit_usd: float
    daily_loss_limit_usd: float
    margin_ratio_floor: float
    max_orders_per_min: int
    max_candle_staleness_min: int
    max_mark_mid_deviation_pct: float


@dataclass(frozen=True)
class LoopCfg:
    poll_interval_sec: int


@dataclass(frozen=True)
class StateCfg:
    publish_target: str        # "drive" | "file" | "none"
    state_filename: str
    control_filename: str
    bridge_dir: str            # local dir the Executor writes state.json to / reads control.json from
                               # (for publish_target="drive", point a Drive sync at this dir)


@dataclass(frozen=True)
class AlertsCfg:
    telegram_enabled: bool


@dataclass(frozen=True)
class Secrets:
    agent_private_key: str
    main_wallet_address: str
    telegram_bot_token: str | None
    telegram_chat_id: str | None


@dataclass(frozen=True)
class Config:
    exchange: ExchangeCfg
    strategy: StrategyCfg
    risk: RiskCfg
    loop: LoopCfg
    state: StateCfg
    alerts: AlertsCfg
    secrets: Secrets


def load_dotenv(path: Path) -> dict[str, str]:
    """Minimal .env parser (no python-dotenv dependency)."""
    env: dict[str, str] = {}
    if not path.exists():
        return env
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        env[key.strip()] = val.strip()
    return env


def _looks_like_address(val: str) -> bool:
    return val.startswith("0x") and len(val) == 42


def load_config(
    config_path: Path | None = None,
    env_path: Path | None = None,
) -> Config:
    config_path = config_path or (REPO_ROOT / "config.toml")
    env_path = env_path or (REPO_ROOT / ".env")

    if not config_path.exists():
        raise ConfigError(f"Missing {config_path} (copy config.toml.example).")

    with config_path.open("rb") as fh:
        raw = tomllib.load(fh)

    try:
        exchange = ExchangeCfg(env=raw["exchange"]["env"], asset=raw["exchange"]["asset"])
        strategy = StrategyCfg(
            interval=raw["strategy"]["interval"],
            fast_ma=int(raw["strategy"]["fast_ma"]),
            slow_ma=int(raw["strategy"]["slow_ma"]),
            notional_usd=float(raw["strategy"]["notional_usd"]),
            leverage=int(raw["strategy"]["leverage"]),
        )
        risk = RiskCfg(
            max_notional_usd=float(raw["risk"]["max_notional_usd"]),
            max_leverage=int(raw["risk"]["max_leverage"]),
            per_trade_loss_limit_usd=float(raw["risk"]["per_trade_loss_limit_usd"]),
            daily_loss_limit_usd=float(raw["risk"]["daily_loss_limit_usd"]),
            margin_ratio_floor=float(raw["risk"]["margin_ratio_floor"]),
            max_orders_per_min=int(raw["risk"]["max_orders_per_min"]),
            max_candle_staleness_min=int(raw["risk"]["max_candle_staleness_min"]),
            max_mark_mid_deviation_pct=float(raw["risk"]["max_mark_mid_deviation_pct"]),
        )
        loop = LoopCfg(poll_interval_sec=int(raw["loop"]["poll_interval_sec"]))
        state = StateCfg(
            publish_target=raw["state"]["publish_target"],
            state_filename=raw["state"]["state_filename"],
            control_filename=raw["state"]["control_filename"],
            bridge_dir=raw["state"].get("bridge_dir", "data/bridge"),
        )
        alerts = AlertsCfg(telegram_enabled=bool(raw["alerts"]["telegram_enabled"]))
    except KeyError as exc:
        raise ConfigError(f"Missing config key: {exc}") from exc

    dotenv = load_dotenv(env_path)
    agent_key = dotenv.get("AGENT_PRIVATE_KEY", "")
    main_addr = dotenv.get("MAIN_WALLET_ADDRESS", "")
    secrets = Secrets(
        agent_private_key=agent_key,
        main_wallet_address=main_addr,
        telegram_bot_token=dotenv.get("TELEGRAM_BOT_TOKEN") or None,
        telegram_chat_id=dotenv.get("TELEGRAM_CHAT_ID") or None,
    )

    _validate(Config(exchange, strategy, risk, loop, state, alerts, secrets))
    return Config(exchange, strategy, risk, loop, state, alerts, secrets)


def _validate(cfg: Config) -> None:
    if cfg.exchange.env not in ("testnet", "mainnet"):
        raise ConfigError(f"[exchange].env must be testnet|mainnet, got {cfg.exchange.env!r}")
    if cfg.strategy.fast_ma <= 0 or cfg.strategy.slow_ma <= 0:
        raise ConfigError("MA periods must be positive.")
    if cfg.strategy.fast_ma >= cfg.strategy.slow_ma:
        raise ConfigError("fast_ma must be < slow_ma.")
    if cfg.strategy.notional_usd <= 0:
        raise ConfigError("notional_usd must be positive.")
    if cfg.strategy.leverage > cfg.risk.max_leverage:
        raise ConfigError(
            f"strategy.leverage {cfg.strategy.leverage} exceeds risk.max_leverage {cfg.risk.max_leverage}."
        )
    if cfg.strategy.notional_usd > cfg.risk.max_notional_usd:
        raise ConfigError(
            f"strategy.notional_usd {cfg.strategy.notional_usd} exceeds risk.max_notional_usd "
            f"{cfg.risk.max_notional_usd}."
        )
    if not cfg.secrets.agent_private_key or cfg.secrets.agent_private_key.endswith("..."):
        raise ConfigError("AGENT_PRIVATE_KEY missing in .env.")
    if not _looks_like_address(cfg.secrets.main_wallet_address):
        raise ConfigError("MAIN_WALLET_ADDRESS missing or malformed in .env (expect 0x + 40 hex).")
