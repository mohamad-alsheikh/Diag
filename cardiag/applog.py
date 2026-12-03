"""Logging setup.

Each run of the program creates one file in the 'logs' folder, e.g.
    logs/session_20261201_143005.log
It contains every CAN frame sent/received (TX/RX lines), every ISO-TP request
and reply (REQ/RESP lines) and every J2534 call result. Send this file when
something does not work on a car.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = PROJECT_ROOT / "logs"

_configured_file: Path | None = None


class _MsFormatter(logging.Formatter):
    def formatTime(self, record, datefmt=None):
        t = time.localtime(record.created)
        return time.strftime("%H:%M:%S", t) + f".{int(record.msecs):03d}"


def setup_logging(console: bool = False) -> Path:
    """Create the session log file and return its path (only once per run)."""
    global _configured_file
    if _configured_file is not None:
        return _configured_file
    os.makedirs(LOG_DIR, exist_ok=True)
    path = LOG_DIR / time.strftime("session_%Y%m%d_%H%M%S.log")
    fmt = _MsFormatter("%(asctime)s %(levelname)-5s %(name)-18s %(message)s")

    root = logging.getLogger("cardiag")
    root.setLevel(logging.DEBUG)
    fh = logging.FileHandler(path, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if console:
        sh = logging.StreamHandler()
        sh.setLevel(logging.WARNING)
        sh.setFormatter(fmt)
        root.addHandler(sh)
    _configured_file = path
    root.info("Log started: %s", path)
    return path
