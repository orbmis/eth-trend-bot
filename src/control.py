"""Read control.json from the Drive bridge (ARCHITECTURE §7, Phase 2 soft-pause).

The cloud Monitor may write control.json with {"pause": true} to request that the
Executor flatten and hold. This is a SOFT overlay: the Monitor can only ever make the
system more conservative (pause), never more aggressive. The deterministic rails +
SQLite kill-switch remain the primary safety net.

Fail-safe-quiet: a missing/unreadable control.json means "no external pause" — the
bot keeps running under its own rails. (We never let a malformed monitor file silently
unpause a real kill-switch; the kill-switch lives in SQLite and is independent.)
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from src.config import Config

log = logging.getLogger("control")


@dataclass
class ExternalControl:
    pause: bool
    source: str          # where the signal came from (for logging/audit)


def read_control(cfg: Config) -> ExternalControl:
    if cfg.state.publish_target == "none":
        return ExternalControl(pause=False, source="disabled")
    path = Path(cfg.state.bridge_dir) / cfg.state.control_filename
    if not path.exists():
        return ExternalControl(pause=False, source="absent")
    try:
        data = json.loads(path.read_text())
    except (json.JSONDecodeError, OSError):
        log.warning("control.json unreadable at %s — treating as no-pause.", path)
        return ExternalControl(pause=False, source="unreadable")
    return ExternalControl(pause=bool(data.get("pause", False)), source=str(path))
