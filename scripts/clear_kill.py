#!/usr/bin/env python3
"""Clear the kill-switch (and pause) so the loop resumes trading.

    python -m scripts.clear_kill

The loop re-reads live state and re-converges to target on the next cycle.
"""
import logging
import sys

from src.store import Store

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-5s  %(message)s",
                    datefmt="%H:%M:%S", stream=sys.stdout)
log = logging.getLogger("clear_kill")


def main() -> int:
    store = Store()
    before = store.get_control()
    store.set_kill_switch(False, "manually cleared")
    store.set_pause(False, "manually cleared")
    after = store.get_control()
    log.info("Kill-switch: %s -> %s ; paused: %s -> %s",
             before.kill_switch, after.kill_switch, before.paused, after.paused)
    log.info("Loop will resume on its next cycle.")
    store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
