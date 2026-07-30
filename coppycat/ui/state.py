"""Shared state between pages.

Only the source folder is shared: picking a drive on the Drives page should
carry through to Copy and Organize without re-browsing for it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable


class AppState:
    def __init__(self) -> None:
        self._source: Path | None = None
        self._listeners: list[Callable[[Path | None], None]] = []

    @property
    def source(self) -> Path | None:
        return self._source

    def set_source(self, path: Path | None) -> None:
        path = Path(path) if path else None
        if path == self._source:
            return
        self._source = path
        for listener in list(self._listeners):
            listener(path)

    def subscribe(self, listener: Callable[[Path | None], None]) -> None:
        self._listeners.append(listener)
