"""Copy page - scan a source, then copy it with verification."""

from __future__ import annotations

from pathlib import Path

from gi.repository import Gtk

from ...core import copy as copy_core
from ...core import scan as scan_core
from ...core.util import human_bytes
from .. import widgets as w
from ..state import AppState
from ..task import Task, Throttle


class CopyPage(Gtk.Box):
    def __init__(self, state: AppState):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.state = state
        self._scan: scan_core.ScanResult | None = None
        self._task: Task | None = None

        outer = Gtk.ScrolledWindow(vexpand=True)
        content = w.page()

        content.append(w.heading("Copy"))
        content.append(w.dim(
            "Copies everything from the source, preserving the folder layout. "
            "Every file is hashed on both sides before it counts as copied."
        ))

        # Source
        source_card, source_box = w.card("Source")
        self._source = w.PathChooser("Choose a source folder",
                                     on_change=self.state.set_source)
        source_box.append(self._source)
        self._scan_summary = w.dim("Not scanned yet.")
        source_box.append(self._scan_summary)
        scan_button = Gtk.Button(label="Scan source")
        scan_button.connect("clicked", lambda _b: self._start_scan())
        source_box.append(w.row(w.spacer(), scan_button))
        content.append(source_card)

        # Destination and options
        dest_card, dest_box = w.card("Destination")
        self._dest = w.PathChooser("Choose where to copy to")
        dest_box.append(self._dest)
        self._verify = Gtk.CheckButton(label="Verify every file after copying")
        self._verify.set_active(True)
        self._resume = Gtk.CheckButton(label="Resume partially copied files")
        self._resume.set_active(True)
        self._skip_hidden = Gtk.CheckButton(label="Skip hidden files")
        dest_box.append(self._verify)
        dest_box.append(self._resume)
        dest_box.append(self._skip_hidden)
        content.append(dest_card)

        # Run
        self._progress = Gtk.ProgressBar(show_text=True, text="Idle")
        content.append(self._progress)

        self._start = Gtk.Button(label="Start copy")
        self._start.add_css_class("suggested-action")
        self._start.set_sensitive(False)
        self._start.connect("clicked", lambda _b: self._start_copy())
        self._cancel = Gtk.Button(label="Cancel")
        self._cancel.set_sensitive(False)
        self._cancel.connect("clicked", lambda _b: self._cancel_task())
        content.append(w.row(w.spacer(), self._cancel, self._start))

        self._log = w.LogView()
        content.append(self._log)

        outer.set_child(content)
        self.append(outer)

        state.subscribe(self._source_changed)
        self._set_progress = Throttle(self._update_progress)

    # -- state ------------------------------------------------------------

    def _source_changed(self, path: Path | None) -> None:
        if path and path != self._source.path:
            self._source.set_path(path)
            self._scan = None
            self._start.set_sensitive(False)
            self._scan_summary.set_label("Not scanned yet.")

    def _busy(self, busy: bool) -> None:
        self._start.set_sensitive(not busy and self._scan is not None)
        self._cancel.set_sensitive(busy)

    def _update_progress(self, done: int, total: int, label: str) -> None:
        if total > 0:
            self._progress.set_fraction(min(1.0, done / total))
            self._progress.set_text(
                f"{human_bytes(done)} of {human_bytes(total)} · {label}"
            )
        else:
            self._progress.pulse()
            self._progress.set_text(label)

    # -- scan -------------------------------------------------------------

    def _start_scan(self) -> None:
        source = self._source.path
        if not source:
            w.error_dialog(self.get_root(), "No source selected",
                           "Choose a folder or drive to copy from first.")
            return

        self._log.clear()
        self._log.append(f"Scanning {source}…")
        self._busy(True)
        skip_hidden = self._skip_hidden.get_active()

        def work(token):
            return scan_core.scan(
                source, skip_hidden=skip_hidden, cancel=token,
                progress=lambda d, t, l: self._set_progress(d, 0, f"Found {d} files · {l}"),
            )

        self._task = Task(work, on_done=self._scan_done,
                          on_error=self._failed, on_cancelled=self._cancelled).start()

    def _scan_done(self, result: scan_core.ScanResult) -> None:
        self._scan = result
        self._busy(False)
        self._progress.set_fraction(0.0)
        self._progress.set_text("Ready to copy")

        summary = (f"{result.file_count} files · "
                   f"{human_bytes(result.total_bytes)}")
        self._scan_summary.set_label(summary)
        self._log.append(f"Scan complete: {summary}")
        for category, count in sorted(result.by_category().items(),
                                      key=lambda kv: -kv[1]):
            self._log.append(f"  {category.value}: {count}")
        if result.skipped_symlinks:
            self._log.append(f"  skipped {result.skipped_symlinks} symlinks")
        for path, error in result.errors[:20]:
            self._log.append(f"  unreadable: {path} ({error})")
        if len(result.errors) > 20:
            self._log.append(f"  … and {len(result.errors) - 20} more unreadable")
        self._start.set_sensitive(True)

    # -- copy -------------------------------------------------------------

    def _start_copy(self) -> None:
        dest = self._dest.path
        if not self._scan or not dest:
            w.error_dialog(self.get_root(), "Nothing to do",
                           "Scan a source and choose a destination first.")
            return

        scan_result = self._scan
        verify = self._verify.get_active()
        resume = self._resume.get_active()

        self._log.append(f"Copying {scan_result.file_count} files to {dest}…")
        self._busy(True)

        def work(token):
            return copy_core.copy_tree(
                scan_result, dest, verify=verify, resume=resume,
                cancel=token, progress=self._set_progress,
            )

        self._task = Task(work, on_done=self._copy_done,
                          on_error=self._failed, on_cancelled=self._cancelled).start()

    def _copy_done(self, report: copy_core.CopyReport) -> None:
        self._busy(False)
        self._progress.set_fraction(1.0 if not report.cancelled else self._progress.get_fraction())
        self._progress.set_text(report.summary())
        self._log.append(f"Done: {report.summary()}")

        for result in report.failures:
            self._log.append(
                f"  {result.outcome.value}: {result.entry.relative} "
                f"({result.error or 'unknown error'})"
            )
        if report.failures:
            self._log.append(
                "Files listed above did not verify. On a suspect drive, try the "
                "Recover stage: image the disk first, then carve from the image."
            )

    # -- shared -----------------------------------------------------------

    def _cancel_task(self) -> None:
        if self._task:
            self._task.cancel()
            self._log.append("Cancelling…")

    def _cancelled(self) -> None:
        self._busy(False)
        self._progress.set_text("Cancelled")
        self._log.append("Cancelled.")

    def _failed(self, exc: Exception) -> None:
        self._busy(False)
        self._progress.set_text("Failed")
        self._log.append(f"Error: {exc}")
        w.error_dialog(self.get_root(), "Operation failed", str(exc))
