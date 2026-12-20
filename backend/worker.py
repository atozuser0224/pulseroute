"""Dedicated 24/7 automation worker: ``python -m backend.worker``.

The API server can keep its embedded daemon (default) or set
``EMBEDDED_DAEMON=false`` and run this process instead. A DB leader lease
guarantees only one process executes automation cycles at a time.
"""

from __future__ import annotations

import logging
import signal
import threading


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    from backend import db
    from backend.agent_core.runtime import lease_owner, run_automation_loop
    from backend.config import settings
    from backend.main import _run_automation_user_cycle

    db.init_db()
    stop = threading.Event()

    def _stop(*_args: object) -> None:
        stop.set()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    logging.getLogger("pulseroute.worker").info(
        "automation worker started owner=%s interval=%ss",
        lease_owner(),
        settings.AUTOMATION_INTERVAL_SECONDS,
    )
    run_automation_loop(
        _run_automation_user_cycle,
        interval=settings.AUTOMATION_INTERVAL_SECONDS,
        initial_delay=0.5,
        stop_event=stop,
    )


if __name__ == "__main__":
    main()
