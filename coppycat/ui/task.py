"""Run blocking core work off the main loop.

Every stage reads or writes whole drives, so nothing may run on the GTK thread.
The rule this module enforces: worker threads never touch widgets, and results
come back through GLib.idle_add, which runs on the main loop.
"""

from __future__ import annotations

import threading
import traceback
from typing import Any, Callable

from gi.repository import GLib

from ..core.util import Cancelled, CancelToken


class Task:
    """A cancellable background job with main-thread callbacks."""

    def __init__(
        self,
        work: Callable[[CancelToken], Any],
        *,
        on_done: Callable[[Any], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
        on_cancelled: Callable[[], None] | None = None,
    ) -> None:
        self._work = work
        self._on_done = on_done
        self._on_error = on_error
        self._on_cancelled = on_cancelled
        self.token = CancelToken()
        self._thread: threading.Thread | None = None

    def start(self) -> Task:
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        return self

    def cancel(self) -> None:
        self.token.cancel()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self) -> None:
        try:
            result = self._work(self.token)
        except Cancelled:
            if self._on_cancelled:
                main_thread(self._on_cancelled)
        except Exception as exc:  # noqa: BLE001 - surfaced in the UI, not swallowed
            traceback.print_exc()
            if self._on_error:
                main_thread(self._on_error, exc)
        else:
            if self._on_done:
                main_thread(self._on_done, result)


def main_thread(fn: Callable[..., Any], *args: Any) -> None:
    """Schedule `fn(*args)` on the GTK main loop."""
    GLib.idle_add(lambda: (fn(*args), False)[1])


class Throttle:
    """Rate-limit progress callbacks.

    A copy of 50,000 small files would otherwise queue 50,000 idle callbacks
    and the UI would spend all its time redrawing a progress bar.
    """

    def __init__(self, fn: Callable[..., Any], interval_ms: int = 100) -> None:
        self._fn = fn
        self._interval = interval_ms / 1000.0
        self._last = 0.0
        self._lock = threading.Lock()

    def __call__(self, *args: Any, force: bool = False) -> None:
        import time

        now = time.monotonic()
        with self._lock:
            if not force and now - self._last < self._interval:
                return
            self._last = now
        main_thread(self._fn, *args)
