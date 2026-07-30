"""Walk a source tree and describe what is there.

The scan is deliberately cheap - stat only, no hashing - because on a failing
drive every read costs time and risks a further error. Hashing happens later,
and only for files the user actually asked to copy.
"""

from __future__ import annotations

import os
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path

from .util import CancelToken, ProgressFn, noop_progress


class Category(str, Enum):
    """Coarse file class, used by the organizer to build top-level folders."""

    IMAGE = "Images"
    VIDEO = "Videos"
    AUDIO = "Audio"
    DOCUMENT = "Documents"
    ARCHIVE = "Archives"
    OTHER = "Other"


_EXTENSIONS: dict[str, Category] = {}


def _register(category: Category, extensions: str) -> None:
    for ext in extensions.split():
        _EXTENSIONS[f".{ext}"] = category


_register(Category.IMAGE, "jpg jpeg png gif bmp tif tiff webp heic heif avif svg "
                          "raw cr2 cr3 nef arw dng orf rw2 raf srw pef")
_register(Category.VIDEO, "mp4 m4v mov avi mkv wmv flv webm mpg mpeg 3gp mts m2ts ts vob")
_register(Category.AUDIO, "mp3 flac wav aac ogg oga opus m4a wma aiff alac ape")
_register(Category.DOCUMENT, "pdf doc docx xls xlsx ppt pptx odt ods odp rtf txt md "
                             "csv tex epub mobi pages numbers key")
_register(Category.ARCHIVE, "zip rar 7z tar gz bz2 xz zst iso dmg cab tgz")


def categorize(path: Path) -> Category:
    return _EXTENSIONS.get(path.suffix.lower(), Category.OTHER)


@dataclass
class FileEntry:
    """One file found during a scan."""

    path: Path
    relative: Path        # relative to the scan root, preserved when copying
    size: int
    mtime: float
    category: Category

    @property
    def modified(self) -> datetime:
        return datetime.fromtimestamp(self.mtime, tz=timezone.utc).astimezone()


@dataclass
class ScanResult:
    root: Path
    files: list[FileEntry] = field(default_factory=list)
    # Paths that could not be read, with the reason. On a failing drive this
    # list is a finding in its own right, not an error to swallow.
    errors: list[tuple[Path, str]] = field(default_factory=list)
    skipped_symlinks: int = 0

    @property
    def total_bytes(self) -> int:
        return sum(f.size for f in self.files)

    @property
    def file_count(self) -> int:
        return len(self.files)

    def by_category(self) -> dict[Category, int]:
        return Counter(f.category for f in self.files)

    def bytes_by_category(self) -> dict[Category, int]:
        totals: Counter[Category] = Counter()
        for f in self.files:
            totals[f.category] += f.size
        return totals


def scan(
    root: Path,
    *,
    progress: ProgressFn = noop_progress,
    cancel: CancelToken | None = None,
    follow_symlinks: bool = False,
    skip_hidden: bool = False,
) -> ScanResult:
    """Walk `root` and collect metadata for every regular file underneath.

    Symlinks are skipped by default: following them off an external drive can
    escape the source tree entirely or loop forever.
    """
    root = Path(root)
    result = ScanResult(root=root)
    if not root.is_dir():
        result.errors.append((root, "not a directory"))
        return result

    for dirpath, dirnames, filenames in os.walk(root, onerror=_collect(result),
                                                followlinks=follow_symlinks):
        if cancel:
            cancel.raise_if_cancelled()
        here = Path(dirpath)

        if skip_hidden:
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        # Filesystem metadata directories - copying them just clutters the
        # destination and they are meaningless off the original volume.
        dirnames[:] = [
            d for d in dirnames
            if d not in {"$RECYCLE.BIN", "System Volume Information", ".Trash-1000"}
        ]

        for filename in filenames:
            if skip_hidden and filename.startswith("."):
                continue
            path = here / filename
            try:
                if not follow_symlinks and path.is_symlink():
                    result.skipped_symlinks += 1
                    continue
                st = path.stat()
                if not os.path.isfile(path):
                    continue
            except OSError as exc:
                result.errors.append((path, exc.strerror or str(exc)))
                continue

            result.files.append(FileEntry(
                path=path,
                relative=path.relative_to(root),
                size=st.st_size,
                mtime=st.st_mtime,
                category=categorize(path),
            ))
            progress(len(result.files), 0, str(path.relative_to(root)))

    result.files.sort(key=lambda f: f.relative.as_posix())
    return result


def _collect(result: ScanResult):
    """os.walk error handler - record and keep going."""

    def handler(exc: OSError) -> None:
        path = Path(exc.filename) if exc.filename else result.root
        result.errors.append((path, exc.strerror or str(exc)))

    return handler
