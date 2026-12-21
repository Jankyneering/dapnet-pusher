from __future__ import annotations

import logging
import signal
import sys

from .bridge import Bridge
from .config import Config


def main() -> int:
    try:
        config = Config.from_env()
    except ValueError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 2
    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    log = logging.getLogger("dapnet_pusher")
    bridge = Bridge(config)

    def handle_signal(signum, _frame) -> None:
        log.info("received signal %d, shutting down", signum)
        bridge.stop()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)
    log.info(
        "dapnet-pusher starting: mode=%s user=%s target=%s state=%s",
        config.dapnet_mode,
        config.dapnet_username or config.transmitter_callsign,
        config.push_target,
        config.state_file,
    )
    bridge.run()
    log.info("dapnet-pusher stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
