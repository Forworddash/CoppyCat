"""Main window: a header bar and one page per stage."""

from __future__ import annotations

from pathlib import Path

from gi.repository import Gtk

from .pages.copy import CopyPage
from .pages.drives import DrivesPage
from .pages.organize import OrganizePage
from .pages.recover import RecoverPage
from .state import AppState

CSS = b"""
.heading { font-weight: bold; font-size: 1.1em; }
.dim-label { opacity: 0.65; font-size: 0.92em; }
.monospace { font-family: monospace; }
.error { color: #e01b24; }
.success { color: #2ec27e; }
"""


class MainWindow(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application, source: Path | None = None):
        super().__init__(application=app, title="CoppyCat")
        self.set_default_size(900, 700)

        self.state = AppState()

        stack = Gtk.Stack()
        stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        stack.add_titled(DrivesPage(self.state), "drives", "Drives")
        stack.add_titled(CopyPage(self.state), "copy", "Copy")
        stack.add_titled(OrganizePage(self.state), "organize", "Organize")
        stack.add_titled(RecoverPage(self.state), "recover", "Recover")

        switcher = Gtk.StackSwitcher(stack=stack)

        header = Gtk.HeaderBar()
        header.set_title_widget(switcher)
        self.set_titlebar(header)
        self.set_child(stack)

        if source:
            self.state.set_source(source)
            stack.set_visible_child_name("copy")


def install_css() -> None:
    from gi.repository import Gdk

    provider = Gtk.CssProvider()
    provider.load_from_data(CSS)
    display = Gdk.Display.get_default()
    if display:
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )
