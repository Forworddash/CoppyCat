"""Small reusable widgets shared by the stage pages."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from gi.repository import Gio, GLib, Gtk


def page(spacing: int = 12) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)
    box.set_margin_top(18)
    box.set_margin_bottom(18)
    box.set_margin_start(18)
    box.set_margin_end(18)
    return box


def heading(text: str) -> Gtk.Label:
    label = Gtk.Label(label=text, xalign=0)
    label.add_css_class("heading")
    return label


def dim(text: str) -> Gtk.Label:
    label = Gtk.Label(label=text, xalign=0, wrap=True)
    label.add_css_class("dim-label")
    return label


def card(title: str | None = None) -> tuple[Gtk.Frame, Gtk.Box]:
    """A framed section. Returns (frame, content box to fill)."""
    frame = Gtk.Frame()
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    box.set_margin_top(12)
    box.set_margin_bottom(12)
    box.set_margin_start(12)
    box.set_margin_end(12)
    if title:
        box.append(heading(title))
    frame.set_child(box)
    return frame, box


def row(*children: Gtk.Widget, spacing: int = 8) -> Gtk.Box:
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=spacing)
    for child in children:
        box.append(child)
    return box


def spacer() -> Gtk.Box:
    box = Gtk.Box()
    box.set_hexpand(True)
    return box


class PathChooser(Gtk.Box):
    """A label plus a Browse button that picks a folder."""

    def __init__(self, placeholder: str, *, on_change: Callable[[Path], None] | None = None):
        super().__init__(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self._path: Path | None = None
        self._on_change = on_change
        self._placeholder = placeholder

        self._label = Gtk.Label(label=placeholder, xalign=0, ellipsize=3)
        self._label.set_hexpand(True)
        self._label.add_css_class("dim-label")

        button = Gtk.Button(label="Browse…")
        button.connect("clicked", self._on_browse)

        self.append(self._label)
        self.append(button)

    @property
    def path(self) -> Path | None:
        return self._path

    def set_path(self, path: Path | None) -> None:
        self._path = Path(path) if path else None
        if self._path:
            self._label.set_label(str(self._path))
            self._label.remove_css_class("dim-label")
        else:
            self._label.set_label(self._placeholder)
            self._label.add_css_class("dim-label")
        if self._path and self._on_change:
            self._on_change(self._path)

    def _on_browse(self, _button: Gtk.Button) -> None:
        dialog = Gtk.FileDialog(title=self._placeholder)
        if self._path and self._path.is_dir():
            dialog.set_initial_folder(Gio.File.new_for_path(str(self._path)))
        window = self.get_root()
        dialog.select_folder(window, None, self._picked)

    def _picked(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            folder = dialog.select_folder_finish(result)
        except GLib.Error:
            return  # user dismissed the dialog
        if folder and folder.get_path():
            self.set_path(Path(folder.get_path()))


class LogView(Gtk.ScrolledWindow):
    """Append-only monospace output pane that follows the tail."""

    def __init__(self, min_height: int = 160):
        super().__init__()
        self.set_vexpand(True)
        self.set_min_content_height(min_height)
        self.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)

        self._view = Gtk.TextView(editable=False, cursor_visible=False,
                                  monospace=True)
        self._view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        self._view.set_left_margin(8)
        self._view.set_right_margin(8)
        self._buffer = self._view.get_buffer()
        self.set_child(self._view)

    def append(self, text: str) -> None:
        end = self._buffer.get_end_iter()
        self._buffer.insert(end, text.rstrip("\n") + "\n")
        # Keep the newest line visible without stealing focus.
        mark = self._buffer.create_mark(None, self._buffer.get_end_iter(), False)
        self._view.scroll_mark_onscreen(mark)
        self._buffer.delete_mark(mark)

    def clear(self) -> None:
        self._buffer.set_text("")

    @property
    def text(self) -> str:
        start, end = self._buffer.get_bounds()
        return self._buffer.get_text(start, end, False)


def error_dialog(parent: Gtk.Window, title: str, detail: str) -> None:
    dialog = Gtk.AlertDialog(message=title, detail=detail)
    dialog.set_buttons(["Close"])
    dialog.show(parent)


def confirm_dialog(
    parent: Gtk.Window,
    title: str,
    detail: str,
    confirm_label: str,
    on_confirm: Callable[[], None],
    *,
    destructive: bool = False,
) -> None:
    """Ask before doing something that changes the user's files."""
    dialog = Gtk.AlertDialog(message=title, detail=detail, modal=True)
    dialog.set_buttons(["Cancel", confirm_label])
    dialog.set_cancel_button(0)
    dialog.set_default_button(0 if destructive else 1)

    def responded(dlg: Gtk.AlertDialog, result) -> None:
        try:
            if dlg.choose_finish(result) == 1:
                on_confirm()
        except GLib.Error:
            pass

    dialog.choose(parent, None, responded)
