"""Organize page - preview a folder layout, then apply it."""

from __future__ import annotations

from pathlib import Path

from gi.repository import Gtk

from ...core import organize as organize_core
from ...core import scan as scan_core
from ...core.util import human_bytes
from .. import widgets as w
from ..state import AppState
from ..task import Task, Throttle

_LAYOUTS: list[tuple[organize_core.Layout, str, str]] = [
    (organize_core.Layout.BY_TYPE_AND_DATE, "Type, then date",
     "Images/2023/2023-06/"),
    (organize_core.Layout.BY_DATE, "Date only", "2023/2023-06/"),
    (organize_core.Layout.BY_TYPE, "Type only", "Images/"),
    (organize_core.Layout.FLAT, "Flat", "everything in one folder"),
]


class OrganizePage(Gtk.Box):
    def __init__(self, state: AppState):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.state = state
        self._plan: organize_core.OrganizePlan | None = None
        self._task: Task | None = None

        outer = Gtk.ScrolledWindow(vexpand=True)
        content = w.page()

        content.append(w.heading("Organize"))
        content.append(w.dim(
            "Sorts files into dated folders using the photo's capture date "
            "where one exists, and the modified date otherwise. Nothing moves "
            "until you approve the preview."
        ))

        source_card, source_box = w.card("Folder to organize")
        self._source = w.PathChooser("Choose a folder to organize")
        source_box.append(self._source)
        content.append(source_card)

        dest_card, dest_box = w.card("Organized copy goes to")
        self._dest = w.PathChooser("Choose the destination folder")
        dest_box.append(self._dest)

        dest_box.append(w.dim("Folder layout"))
        self._layout = Gtk.DropDown.new_from_strings(
            [f"{name} — {example}" for _, name, example in _LAYOUTS]
        )
        dest_box.append(self._layout)

        self._use_exif = Gtk.CheckButton(label="Use photo capture date when available")
        self._use_exif.set_active(True)
        self._find_dupes = Gtk.CheckButton(label="Detect duplicate files")
        self._find_dupes.set_active(True)
        self._move = Gtk.CheckButton(
            label="Move files instead of copying (frees space, changes the source)"
        )
        dest_box.append(self._use_exif)
        dest_box.append(self._find_dupes)
        dest_box.append(self._move)
        content.append(dest_card)

        self._progress = Gtk.ProgressBar(show_text=True, text="Idle")
        content.append(self._progress)

        self._preview_button = Gtk.Button(label="Preview plan")
        self._preview_button.connect("clicked", lambda _b: self._start_plan())
        self._apply_button = Gtk.Button(label="Apply plan")
        self._apply_button.add_css_class("suggested-action")
        self._apply_button.set_sensitive(False)
        self._apply_button.connect("clicked", lambda _b: self._confirm_apply())
        self._cancel = Gtk.Button(label="Cancel")
        self._cancel.set_sensitive(False)
        self._cancel.connect("clicked", lambda _b: self._cancel_task())
        content.append(w.row(w.spacer(), self._cancel,
                             self._preview_button, self._apply_button))

        self._log = w.LogView(min_height=220)
        content.append(self._log)

        outer.set_child(content)
        self.append(outer)

        state.subscribe(self._source_changed)
        self._set_progress = Throttle(self._update_progress)

    def _source_changed(self, path: Path | None) -> None:
        if path and not self._source.path:
            self._source.set_path(path)

    def _selected_layout(self) -> organize_core.Layout:
        return _LAYOUTS[self._layout.get_selected()][0]

    def _busy(self, busy: bool) -> None:
        self._preview_button.set_sensitive(not busy)
        self._apply_button.set_sensitive(not busy and self._plan is not None)
        self._cancel.set_sensitive(busy)

    def _update_progress(self, done: int, total: int, label: str) -> None:
        if total > 0:
            self._progress.set_fraction(min(1.0, done / total))
            self._progress.set_text(f"{done} of {total} · {label}")
        else:
            self._progress.pulse()
            self._progress.set_text(label)

    # -- plan -------------------------------------------------------------

    def _start_plan(self) -> None:
        source, dest = self._source.path, self._dest.path
        if not source or not dest:
            w.error_dialog(self.get_root(), "Nothing to plan",
                           "Choose both a source folder and a destination.")
            return

        self._plan = None
        self._log.clear()
        self._log.append(f"Scanning {source}…")
        self._busy(True)

        layout = self._selected_layout()
        use_exif = self._use_exif.get_active()
        find_dupes = self._find_dupes.get_active()

        def work(token):
            scanned = scan_core.scan(
                source, cancel=token,
                progress=lambda d, t, l: self._set_progress(d, 0, f"Found {d} files"),
            )
            return organize_core.plan(
                scanned, dest, layout=layout, use_exif=use_exif,
                find_duplicates=find_dupes, cancel=token,
                progress=self._set_progress,
            )

        self._task = Task(work, on_done=self._plan_done,
                          on_error=self._failed, on_cancelled=self._cancelled).start()

    def _plan_done(self, plan: organize_core.OrganizePlan) -> None:
        self._plan = plan
        self._busy(False)
        self._progress.set_fraction(1.0)
        self._progress.set_text(plan.summary())

        self._log.append(f"Plan: {plan.summary()}")
        self._log.append("")

        exif_dated = sum(1 for m in plan.moves
                         if m.date_source is organize_core.DateSource.EXIF)
        if exif_dated:
            self._log.append(f"{exif_dated} files dated from photo metadata, "
                             f"{len(plan.moves) - exif_dated} from modified time.")
            self._log.append("")

        self._log.append("Folders that will be created:")
        for folder, count in plan.folders().items():
            try:
                shown = folder.relative_to(plan.destination)
            except ValueError:
                shown = folder
            self._log.append(f"  {shown}/  ({count} files)")

        if plan.duplicates:
            self._log.append("")
            self._log.append(
                f"{len(plan.duplicates)} duplicates "
                f"({human_bytes(plan.duplicate_bytes)}) will be set aside in "
                f"_Duplicates/ rather than deleted:"
            )
            for move in plan.duplicates[:15]:
                self._log.append(f"  {move.entry.relative}")
            if len(plan.duplicates) > 15:
                self._log.append(f"  … and {len(plan.duplicates) - 15} more")

        for path, error in plan.errors[:15]:
            self._log.append(f"  error: {path} ({error})")

        self._apply_button.set_sensitive(True)

    # -- apply ------------------------------------------------------------

    def _confirm_apply(self) -> None:
        if not self._plan:
            return
        moving = self._move.get_active()
        verb = "Move" if moving else "Copy"
        detail = (
            f"{verb} {len(self._plan.unique_moves)} files into "
            f"{len(self._plan.folders())} folders under {self._plan.destination}."
        )
        if moving:
            detail += ("\n\nMoving removes the files from the source folder. "
                       "If the source is a failing drive, copy instead.")
        w.confirm_dialog(
            self.get_root(), f"{verb} files?", detail, verb,
            self._start_apply, destructive=moving,
        )

    def _start_apply(self) -> None:
        plan = self._plan
        if not plan:
            return
        moving = self._move.get_active()
        self._log.append("")
        self._log.append("Applying plan…")
        self._busy(True)

        def work(token):
            return organize_core.apply(
                plan, move=moving, include_duplicates=True,
                cancel=token, progress=self._set_progress,
            )

        self._task = Task(work, on_done=self._apply_done,
                          on_error=self._failed, on_cancelled=self._cancelled).start()

    def _apply_done(self, outcome: tuple[int, list]) -> None:
        applied, errors = outcome
        self._busy(False)
        self._progress.set_text(f"{applied} files organized")
        self._log.append(f"Organized {applied} files.")
        for path, error in errors:
            self._log.append(f"  error: {path} ({error})")
        # The plan's targets now exist, so re-applying it would create copies.
        self._plan = None
        self._apply_button.set_sensitive(False)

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
