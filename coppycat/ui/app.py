"""Gtk.Application wrapper."""

from __future__ import annotations

import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")

from gi.repository import Gio, Gtk  # noqa: E402

from .window import MainWindow, install_css  # noqa: E402

APP_ID = "com.github.coppycat.CoppyCat"


class CoppyCatApp(Gtk.Application):
    def __init__(self, source: Path | None = None):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.NON_UNIQUE)
        self._source = source
        self._window: MainWindow | None = None

    def do_activate(self) -> None:
        install_css()
        if not self._window:
            self._window = MainWindow(self, source=self._source)
        self._window.present()


def run(source: Path | None = None, argv: list[str] | None = None) -> int:
    return CoppyCatApp(source).run(argv if argv is not None else sys.argv[:1])
