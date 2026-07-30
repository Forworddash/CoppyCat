"""Recover page - image a failing drive, then carve files from the image."""

from __future__ import annotations

from pathlib import Path

from gi.repository import Gtk

from ...core import devices as devices_core
from ...core import recover as recover_core
from ...core.util import human_bytes
from .. import widgets as w
from ..state import AppState
from ..task import Task, Throttle


class RecoverPage(Gtk.Box):
    def __init__(self, state: AppState):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.state = state
        self._task: Task | None = None
        self._device_paths: list[str] = []

        outer = Gtk.ScrolledWindow(vexpand=True)
        content = w.page()

        content.append(w.heading("Recover"))
        content.append(w.dim(
            "For drives that are failing or have lost their partition table. "
            "Image the drive first, then carve files from the image — never "
            "retry a dying drive when you already have a copy of its bytes."
        ))

        # Tool availability
        self._tools_frame, self._tools_box = w.card("Required tools")
        content.append(self._tools_frame)

        # Step 1: image
        image_frame, image_box = w.card("Step 1 · Image the drive")
        image_box.append(w.dim("Source device"))
        self._device = Gtk.DropDown.new_from_strings(["Loading devices…"])
        refresh = Gtk.Button(label="Refresh")
        refresh.connect("clicked", lambda _b: self._refresh_devices())
        image_box.append(w.row(self._device, refresh))

        image_box.append(w.dim("Write the image into this folder"))
        self._image_dir = w.PathChooser("Choose a folder on a different drive",
                                        on_change=lambda _p: self._update_command())
        image_box.append(self._image_dir)

        self._image_name = Gtk.Entry(text="rescue.img")
        self._image_name.set_placeholder_text("Image file name")
        image_box.append(self._image_name)

        self._fast_pass = Gtk.CheckButton(
            label="Fast first pass (skip retries — grab the readable data first)"
        )
        self._fast_pass.set_active(True)
        image_box.append(self._fast_pass)

        self._command_label = w.dim("")
        self._command_label.add_css_class("monospace")
        image_box.append(self._command_label)

        self._image_button = Gtk.Button(label="Start imaging")
        self._image_button.add_css_class("suggested-action")
        self._image_button.connect("clicked", lambda _b: self._confirm_image())
        image_box.append(w.row(w.spacer(), self._image_button))
        content.append(image_frame)

        # Step 2: carve
        carve_frame, carve_box = w.card("Step 2 · Carve files from the image")
        carve_box.append(w.dim(
            "photorec reads the image and rebuilds files from their content "
            "signatures. Names and folders are lost — use Organize afterwards."
        ))
        self._carve_out = w.PathChooser("Choose where recovered files go")
        carve_box.append(self._carve_out)
        self._carve_button = Gtk.Button(label="Start carving")
        self._carve_button.connect("clicked", lambda _b: self._confirm_carve())
        carve_box.append(w.row(w.spacer(), self._carve_button))
        content.append(carve_frame)

        self._progress = Gtk.ProgressBar(show_text=True, text="Idle")
        content.append(self._progress)

        self._cancel = Gtk.Button(label="Stop")
        self._cancel.set_sensitive(False)
        self._cancel.connect("clicked", lambda _b: self._cancel_task())
        content.append(w.row(w.spacer(), self._cancel))

        self._log = w.LogView(min_height=200)
        content.append(self._log)

        outer.set_child(content)
        self.append(outer)

        for widget in (self._image_name,):
            widget.connect("changed", lambda _e: self._update_command())
        self._device.connect("notify::selected", lambda *_a: self._update_command())
        self._fast_pass.connect("toggled", lambda _b: self._update_command())

        self._set_progress = Throttle(self._update_progress)
        self._refresh_tools()
        self._refresh_devices()

    # -- setup ------------------------------------------------------------

    def _refresh_tools(self) -> None:
        while child := self._tools_box.get_last_child():
            if isinstance(child, Gtk.Label) and child.get_label() == "Required tools":
                break
            self._tools_box.remove(child)

        statuses = recover_core.check_tools()
        for tool, status in statuses.items():
            line = w.row()
            mark = Gtk.Label(label="✓" if status.available else "✗")
            mark.add_css_class("success" if status.available else "error")
            text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            text.append(Gtk.Label(label=tool.value, xalign=0))
            if status.available:
                detail = status.version or status.path or ""
            else:
                detail = f"not installed — {status.install_hint}"
            text.append(w.dim(detail))
            text.set_hexpand(True)
            line.append(mark)
            line.append(text)
            self._tools_box.append(line)

        self._image_button.set_sensitive(statuses[recover_core.Tool.DDRESCUE].available)
        self._carve_button.set_sensitive(statuses[recover_core.Tool.PHOTOREC].available)

    def _refresh_devices(self) -> None:
        def done(found: list[devices_core.Device]) -> None:
            self._device_paths = [d.path for d in found]
            labels = [
                f"{d.path} — {d.display_name} ({human_bytes(d.size)})"
                for d in found
            ] or ["No devices found"]
            self._device.set_model(Gtk.StringList.new(labels))
            self._update_command()

        Task(lambda _t: devices_core.list_devices(), on_done=done,
             on_error=lambda e: self._log.append(f"Error listing devices: {e}")).start()

    # -- command preview --------------------------------------------------

    def _selected_device(self) -> str | None:
        index = self._device.get_selected()
        if 0 <= index < len(self._device_paths):
            return self._device_paths[index]
        return None

    def _image_path(self) -> Path | None:
        folder = self._image_dir.path
        name = self._image_name.get_text().strip() or "rescue.img"
        return folder / name if folder else None

    def _update_command(self) -> None:
        device, image = self._selected_device(), self._image_path()
        if not device or not image:
            self._command_label.set_label(
                "Select a device and an image folder to see the exact command."
            )
            return
        command = recover_core.ddrescue_command(
            device, image, first_pass_only=self._fast_pass.get_active()
        )
        self._command_label.set_label("$ " + " ".join(command))

    # -- imaging ----------------------------------------------------------

    def _confirm_image(self) -> None:
        device, image = self._selected_device(), self._image_path()
        if not device or not image:
            w.error_dialog(self.get_root(), "Nothing to image",
                           "Select a source device and a destination folder.")
            return

        warnings = recover_core.preflight(device, image)
        detail = f"Read {device} into {image}.\n"
        if warnings:
            detail += "\nBefore you start:\n" + "\n".join(f"• {x}" for x in warnings)
        detail += ("\n\nThis reads from the device and writes only to the image "
                   "file. It can be stopped and resumed at any time.")

        w.confirm_dialog(self.get_root(), "Start imaging?", detail,
                         "Start", self._start_image)

    def _start_image(self) -> None:
        device, image = self._selected_device(), self._image_path()
        if not device or not image:
            return
        command = recover_core.ddrescue_command(
            device, image, first_pass_only=self._fast_pass.get_active()
        )
        self._log.clear()
        self._log.append("$ " + " ".join(command))
        self._run(command, "Imaging")

    # -- carving ----------------------------------------------------------

    def _confirm_carve(self) -> None:
        image, out = self._image_path(), self._carve_out.path
        if not image or not out:
            w.error_dialog(self.get_root(), "Nothing to carve",
                           "Choose the image file's folder and an output folder.")
            return
        if not image.exists():
            w.error_dialog(self.get_root(), "Image not found",
                           f"{image} does not exist. Run step 1 first.")
            return
        w.confirm_dialog(
            self.get_root(), "Start carving?",
            f"Carve files from {image} into {out}/recovered.\n\n"
            "This can produce a very large number of files and take hours.",
            "Start", self._start_carve,
        )

    def _start_carve(self) -> None:
        image, out = self._image_path(), self._carve_out.path
        if not image or not out:
            return
        command = recover_core.photorec_command(image, out)
        self._log.append("")
        self._log.append("$ " + " ".join(command))
        self._run(command, "Carving")

    # -- running ----------------------------------------------------------

    def _run(self, command: list[str], what: str) -> None:
        self._busy(True)
        self._progress.set_text(f"{what}…")

        def work(token):
            return recover_core.run_streaming(
                command, on_output=self._handle_output, cancel=token
            )

        def done(code: int) -> None:
            self._busy(False)
            self._progress.set_text(
                f"{what} finished" if code == 0 else f"{what} exited with code {code}"
            )
            self._log.append(f"{what} finished with exit code {code}.")

        self._task = Task(work, on_done=done, on_error=self._failed).start()

    def _handle_output(self, line: str) -> None:
        """Called from the worker thread - marshal everything to the UI."""
        parsed = recover_core.parse_rescue_line(line)
        if parsed and parsed.percent is not None:
            self._set_progress(int(parsed.percent), 100, parsed.raw)
        elif parsed:
            self._set_progress(0, 0, parsed.raw)
        else:
            from ..task import main_thread

            main_thread(self._log.append, line)

    def _update_progress(self, done: int, total: int, label: str) -> None:
        if total > 0:
            self._progress.set_fraction(min(1.0, done / total))
        else:
            self._progress.pulse()
        self._progress.set_text(label[:120])

    def _busy(self, busy: bool) -> None:
        self._image_button.set_sensitive(not busy)
        self._carve_button.set_sensitive(not busy)
        self._cancel.set_sensitive(busy)

    def _cancel_task(self) -> None:
        if self._task:
            self._task.cancel()
            self._log.append("Stopping… (ddrescue writes its map file first, "
                             "so the run can be resumed)")

    def _failed(self, exc: Exception) -> None:
        self._busy(False)
        self._progress.set_text("Failed")
        self._log.append(f"Error: {exc}")
        w.error_dialog(self.get_root(), "Recovery failed", str(exc))
