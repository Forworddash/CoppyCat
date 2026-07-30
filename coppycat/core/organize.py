"""Organize a folder into a predictable tree.

Two-phase by design: `plan()` decides everything and touches nothing, `apply()`
executes a plan the user has seen. Nothing in this module ever deletes a file -
duplicates are reported, and it is the caller's decision what to do about them.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path

from . import exif
from .hashing import hash_file
from .scan import Category, FileEntry, ScanResult
from .util import (Cancelled, CancelToken, ProgressFn, noop_progress,
                   sanitize_component, unique_path)


class Layout(str, Enum):
    """How the destination tree is shaped."""

    BY_DATE = "by-date"                  # 2023/2023-06/
    BY_TYPE = "by-type"                  # Images/
    BY_TYPE_AND_DATE = "by-type-date"    # Images/2023/2023-06/
    FLAT = "flat"                        # everything in one folder


class DateSource(str, Enum):
    EXIF = "exif"
    MTIME = "mtime"


@dataclass
class PlannedMove:
    entry: FileEntry
    target: Path
    date: datetime
    date_source: DateSource
    # Set when an earlier file in this plan has identical content.
    duplicate_of: Path | None = None

    @property
    def is_duplicate(self) -> bool:
        return self.duplicate_of is not None


@dataclass
class OrganizePlan:
    source: Path
    destination: Path
    layout: Layout
    moves: list[PlannedMove] = field(default_factory=list)
    errors: list[tuple[Path, str]] = field(default_factory=list)

    @property
    def duplicates(self) -> list[PlannedMove]:
        return [m for m in self.moves if m.is_duplicate]

    @property
    def unique_moves(self) -> list[PlannedMove]:
        return [m for m in self.moves if not m.is_duplicate]

    @property
    def duplicate_bytes(self) -> int:
        return sum(m.entry.size for m in self.duplicates)

    def folders(self) -> dict[Path, int]:
        """Destination folders and how many files land in each - the preview."""
        counts: dict[Path, int] = defaultdict(int)
        for move in self.unique_moves:
            counts[move.target.parent] += 1
        return dict(sorted(counts.items()))

    def summary(self) -> str:
        from .util import human_bytes

        folders = len(self.folders())
        text = (f"{len(self.unique_moves)} files into "
                f"{folders} folder{'' if folders == 1 else 's'}")
        if self.duplicates:
            count = len(self.duplicates)
            text += (f", {count} duplicate{'' if count == 1 else 's'} "
                     f"({human_bytes(self.duplicate_bytes)})")
        return text


def plan(
    scan_result: ScanResult,
    destination: Path,
    *,
    layout: Layout = Layout.BY_TYPE_AND_DATE,
    find_duplicates: bool = True,
    use_exif: bool = True,
    progress: ProgressFn = noop_progress,
    cancel: CancelToken | None = None,
) -> OrganizePlan:
    """Decide where every file should go. Touches nothing on disk."""
    destination = Path(destination)
    result = OrganizePlan(source=scan_result.root, destination=destination,
                          layout=layout)

    # Content hash -> first path that claimed it. Only files of an identical
    # size are ever hashed, so unique-sized files cost nothing.
    seen: dict[str, Path] = {}
    by_size: dict[int, list[FileEntry]] = defaultdict(list)
    for entry in scan_result.files:
        by_size[entry.size].append(entry)

    # Reserve names as we go so two files planned into the same folder on the
    # same day cannot be assigned the same target path.
    claimed: set[Path] = set()
    total = len(scan_result.files)

    for index, entry in enumerate(scan_result.files, start=1):
        if cancel:
            cancel.raise_if_cancelled()
        progress(index, total, entry.relative.as_posix())

        try:
            date, source = _date_for(entry, use_exif=use_exif)
            folder = destination / _folder_for(entry, date, layout)
            target = _reserve(folder / sanitize_component(entry.path.name), claimed)

            move = PlannedMove(entry=entry, target=target, date=date,
                               date_source=source)

            # Only a size collision can be a duplicate; hash to confirm.
            if find_duplicates and len(by_size[entry.size]) > 1 and entry.size > 0:
                digest = hash_file(entry.path, cancel=cancel)
                if digest in seen:
                    move.duplicate_of = seen[digest]
                else:
                    seen[digest] = target

            result.moves.append(move)
        except Cancelled:
            raise
        except OSError as exc:
            result.errors.append((entry.path, exc.strerror or str(exc)))

    return result


def apply(
    organize_plan: OrganizePlan,
    *,
    move: bool = False,
    include_duplicates: bool = False,
    duplicates_folder: str = "_Duplicates",
    progress: ProgressFn = noop_progress,
    cancel: CancelToken | None = None,
) -> tuple[int, list[tuple[Path, str]]]:
    """Execute a plan. Copies by default; `move=True` relocates instead.

    Duplicates are set aside under `duplicates_folder` rather than dropped, so
    a wrong duplicate call is always recoverable.
    """
    import shutil

    errors: list[tuple[Path, str]] = []
    moves = organize_plan.moves if include_duplicates else organize_plan.unique_moves
    total = len(moves)
    applied = 0

    for index, planned in enumerate(moves, start=1):
        if cancel and cancel.cancelled:
            break
        target = planned.target
        if planned.is_duplicate:
            target = unique_path(
                organize_plan.destination / duplicates_folder / planned.entry.relative
            )
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target = unique_path(target)
            if move:
                shutil.move(str(planned.entry.path), str(target))
            else:
                shutil.copy2(str(planned.entry.path), str(target))
            applied += 1
        except OSError as exc:
            errors.append((planned.entry.path, exc.strerror or str(exc)))
        progress(index, total, planned.entry.relative.as_posix())

    return applied, errors


def _date_for(entry: FileEntry, *, use_exif: bool) -> tuple[datetime, DateSource]:
    """Capture date if the file records one, otherwise last-modified.

    mtime is a poor stand-in - copying a card often rewrites it - but it is the
    only universally available signal, and it beats dumping everything in one
    undated pile.
    """
    if use_exif and entry.category is Category.IMAGE:
        taken = exif.capture_date(entry.path)
        if taken:
            return taken, DateSource.EXIF
    return entry.modified, DateSource.MTIME


def _folder_for(entry: FileEntry, date: datetime, layout: Layout) -> Path:
    dated = Path(f"{date.year:04d}") / f"{date.year:04d}-{date.month:02d}"
    if layout is Layout.FLAT:
        return Path()
    if layout is Layout.BY_DATE:
        return dated
    if layout is Layout.BY_TYPE:
        return Path(entry.category.value)
    return Path(entry.category.value) / dated


def _reserve(target: Path, claimed: set[Path]) -> Path:
    """Pick a free target path, considering both disk and this plan."""
    candidate = unique_path(target)
    if candidate not in claimed:
        claimed.add(candidate)
        return candidate
    stem, suffix = candidate.stem, candidate.suffix
    for i in range(2, 10_000):
        alt = candidate.parent / f"{stem} ({i}){suffix}"
        if alt not in claimed and not alt.exists():
            claimed.add(alt)
            return alt
    raise OSError(f"could not find a free name near {target}")
