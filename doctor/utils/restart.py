from __future__ import annotations

import logging
import os
import sys
import threading
import time

logger = logging.getLogger(__name__)

_restart_lock = threading.Lock()
_restart_requested = False


def request_restart(delay: float = 0.75) -> bool:
    global _restart_requested
    with _restart_lock:
        if _restart_requested:
            return False
        _restart_requested = True
    thread = threading.Thread(target=_restart_after_delay, args=(delay,), daemon=True)
    thread.start()
    return True


def _restart_after_delay(delay: float) -> None:
    try:
        time.sleep(delay)
        _exec_restart()
    except Exception:  # noqa: BLE001
        os._exit(3)


def _exec_restart() -> None:
    try:
        argv = [sys.executable] + sys.argv
        logger.info("ComfyUI-Doctor restarting process")
        os.execv(sys.executable, argv)
    except Exception:  # noqa: BLE001
        os._exit(3)
