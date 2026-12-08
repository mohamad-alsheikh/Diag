"""Is this computer online? A small check for the internet icon in step 3.

It only opens a TCP connection to a well-known connectivity host and closes
it again: no data is sent, so no vehicle or customer data can leave the
computer. It runs on its own background thread (never the car Worker, never
the window thread), at most once every MIN_INTERVAL seconds, and reports
the result through a callback. The window turns that into an icon.

No window code here, so it is tested without Tk.
"""

from __future__ import annotations

import logging
import socket
import threading
from typing import Callable

log = logging.getLogger("cardiag.netcheck")

# Windows uses this host for its own "is the network online" check.
HOST = "www.msftconnecttest.com"
PORT = 80
TIMEOUT = 3.0
MIN_INTERVAL = 30.0


def is_online(host: str = HOST, port: int = PORT, timeout: float = TIMEOUT,
              connect=None) -> bool:
    """True when a TCP connection to host:port opens. Nothing is sent."""
    connect = connect or socket.create_connection
    try:
        with connect((host, port), timeout):
            return True
    except OSError:
        return False


class InternetChecker:
    """Checks now, then every 'interval' seconds (never less than 30), on a
    daemon thread. on_result(online) is called from that thread: the window
    must hand it to its own thread (ui_queue), not touch Tk there."""

    def __init__(self, on_result: Callable[[bool], None], interval: float = MIN_INTERVAL,
                 check: Callable[[], bool] = is_online):
        self.on_result = on_result
        self.interval = max(MIN_INTERVAL, float(interval))
        self.check = check
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self):
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="cardiag-netcheck", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self):
        while not self._stop.is_set():
            try:
                online = bool(self.check())
            except Exception as e:                 # a check must never kill the thread
                log.debug("internet check failed: %s", e)
                online = False
            if self._stop.is_set():
                return
            try:
                self.on_result(online)
            except Exception as e:
                log.debug("internet check callback failed: %s", e)
            self._stop.wait(self.interval)
