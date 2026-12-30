"""Fail-safe communication watchdog thread."""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Dict

from config_manager import ConfigManager

logger = logging.getLogger(__name__)


class SafetyWatchdog:
    """Monitors incoming drive heartbeats and stops all motors on timeout."""

    def __init__(
        self,
        stop_callback: Callable[[], None],
        config_manager: ConfigManager,
        poll_interval_sec: float = 0.05,
    ) -> None:
        self._stop_callback = stop_callback
        self._config_manager = config_manager
        self._poll_interval = poll_interval_sec
        self._lock = threading.RLock()

        self._last_feed_ts: float = time.monotonic()
        self._is_moving: bool = False
        self._triggered: bool = False
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run, name="safety-watchdog", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._stop_callback()

    def feed(self, is_moving: bool) -> None:
        """Reset watchdog timer whenever a valid drive command or heartbeat arrives."""
        with self._lock:
            self._last_feed_ts = time.monotonic()
            self._is_moving = bool(is_moving)
            if self._triggered and not is_moving:
                self._triggered = False
            elif self._triggered and is_moving:
                self._triggered = False

    def clear(self) -> None:
        with self._lock:
            self._is_moving = False
            self._triggered = False

    def _run(self) -> None:
        while not self._stop_event.is_set():
            timeout = float(self._config_manager.get()["safety"]["watchdog_timeout_sec"])
            now = time.monotonic()
            should_stop = False
            with self._lock:
                if self._is_moving and (now - self._last_feed_ts) > timeout:
                    self._is_moving = False
                    self._triggered = True
                    should_stop = True
            if should_stop:
                logger.warning("Watchdog timeout (%.2fs) -> forcing motor stop!", timeout)
                self._stop_callback()
            self._stop_event.wait(self._poll_interval)

    def get_status(self) -> Dict[str, object]:
        timeout = float(self._config_manager.get()["safety"]["watchdog_timeout_sec"])
        with self._lock:
            elapsed = round(time.monotonic() - self._last_feed_ts, 3)
            return {
                "timeout_sec": timeout,
                "is_moving": self._is_moving,
                "triggered": self._triggered,
                "elapsed_sec": elapsed,
            }
