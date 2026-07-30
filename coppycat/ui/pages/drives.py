"""Drives page - pick the drive to work from."""

from __future__ import annotations

from pathlib import Path

from gi.repository import Gtk

from ...core import devices
from ...core.util import human_bytes
from .. import widgets as w
from ..state import AppState
from ..task import Task


class DrivesPage(Gtk.Box):
    def __init__(self, state: AppState):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.state = state

        content = w.page()
        content.append(w.heading("Drives"))
        content.append(w.dim(
            "Pick the drive you want to copy from. External drives are listed "
            "first. A volume must be mounted before its files can be read."
        ))

        controls = w.row()
        self._external_only = Gtk.CheckButton(label="External drives only")
        self._external_only.set_active(True)
        self._external_only.connect("toggled", lambda _b: self.refresh())
        refresh = Gtk.Button(label="Refresh")
        refresh.connect("clicked", lambda _b: self.refresh())
        controls.append(self._external_only)
        controls.append(w.spacer())
        controls.append(refresh)
        content.append(controls)

        self._list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        self._list.add_css_class("boxed-list")
        scroller = Gtk.ScrolledWindow(vexpand=True)
        scroller.set_child(self._list)
        content.append(scroller)

        content.append(w.dim("Or choose any folder as the source:"))
        self._folder = w.PathChooser("Choose a source folder",
                                     on_change=self.state.set_source)
        content.append(self._folder)

        self.append(content)
        self.refresh()

    def refresh(self) -> None:
        self._clear()
        placeholder = Gtk.Label(label="Scanning for drives…")
        placeholder.set_margin_top(24)
        placeholder.set_margin_bottom(24)
        placeholder.add_css_class("dim-label")
        self._list.append(placeholder)

        external_only = self._external_only.get_active()
        Task(
            lambda _t: devices.list_devices(external_only=external_only),
            on_done=self._show,
            on_error=self._show_error,
        ).start()

    def _clear(self) -> None:
        while child := self._list.get_first_child():
            self._list.remove(child)

    def _show(self, found: list[devices.Device]) -> None:
        self._clear()
        if not found:
            message = ("No external drives detected. Plug one in and press "
                       "Refresh, or untick the filter to see internal disks.")
            label = Gtk.Label(label=message, wrap=True, justify=Gtk.Justification.CENTER)
            label.add_css_class("dim-label")
            label.set_margin_top(24)
            label.set_margin_bottom(24)
            self._list.append(label)
            return
        for device in found:
            self._list.append(self._device_row(device))
            for volume in device.volumes:
                self._list.append(self._volume_row(volume))

    def _show_error(self, exc: Exception) -> None:
        self._clear()
        label = Gtk.Label(label=str(exc), wrap=True)
        label.add_css_class("error")
        label.set_margin_top(24)
        label.set_margin_bottom(24)
        self._list.append(label)

    def _device_row(self, device: devices.Device) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow(activatable=False)
        box = w.row()
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        box.set_margin_start(12)
        box.set_margin_end(12)

        title = Gtk.Label(xalign=0)
        title.set_markup(
            f"<b>{_escape(device.display_name)}</b>  "
            f"<span alpha='60%'>{device.path}</span>"
        )
        subtitle = w.dim(
            f"{human_bytes(device.size)} · "
            f"{device.transport or 'unknown bus'} · "
            f"{'external' if device.is_external else 'internal'}"
            f"{' · read-only' if device.read_only else ''}"
        )
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.append(title)
        text.append(subtitle)
        text.set_hexpand(True)
        box.append(text)
        row.set_child(box)
        return row

    def _volume_row(self, volume: devices.Volume) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow(activatable=False)
        box = w.row()
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(36)
        box.set_margin_end(12)

        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.append(Gtk.Label(label=volume.display_name, xalign=0))
        detail = f"{volume.name} · {volume.fstype or 'unknown format'}"
        detail += f" · {volume.mountpoint}" if volume.mounted else " · not mounted"
        text.append(w.dim(detail))
        text.set_hexpand(True)
        box.append(text)

        if volume.mounted:
            use = Gtk.Button(label="Use as source")
            use.add_css_class("suggested-action")
            use.connect("clicked", self._use, volume)
            box.append(use)
        else:
            mount = Gtk.Button(label="Mount")
            mount.set_sensitive(bool(volume.fstype))
            mount.connect("clicked", self._mount, volume)
            box.append(mount)

        row.set_child(box)
        return row

    def _use(self, _button: Gtk.Button, volume: devices.Volume) -> None:
        if volume.mountpoint:
            self.state.set_source(Path(volume.mountpoint))
            self._folder.set_path(Path(volume.mountpoint))

    def _mount(self, button: Gtk.Button, volume: devices.Volume) -> None:
        button.set_sensitive(False)
        button.set_label("Mounting…")

        def done(_path) -> None:
            self.refresh()

        def failed(exc: Exception) -> None:
            button.set_sensitive(True)
            button.set_label("Mount")
            w.error_dialog(self.get_root(), "Could not mount volume", str(exc))

        Task(lambda _t: devices.mount(volume), on_done=done, on_error=failed).start()


def _escape(text: str) -> str:
    from html import escape

    return escape(text)
