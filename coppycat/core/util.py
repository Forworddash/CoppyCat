"""Small shared helpers: formatting, progress reporting, safe path handling."""

from __future__ import annotations

import re
import threading
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

# A progress callback receives (done_bytes, total_bytes, label). total may be 0
# when the total is not yet known, so consumers must guard against div-by-zero.
ProgressFn = Callable[[int, int, str], None]


def noop_progress(done: int, total: int, label: str) -> None:
    """Default progress sink."""


def human_bytes(n: float) -> str:
    """Format a byte count the way a file manager would."""
    if n < 1024:
        return f"{int(n)} B"
    for unit in ("KiB", "MiB", "GiB", "TiB"):
        n /= 1024.0
        if n < 1024 or unit == "TiB":
            return f"{n:.1f} {unit}"
    return f"{n:.1f} TiB"


def human_duration(seconds: float) -> str:
    if seconds < 1:
        return "under a second"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60}s"
    return f"{seconds // 3600}h {(seconds % 3600) // 60}m"


# Characters that are legal on ext4 but cause pain on FAT/exFAT/NTFS targets,
# which is exactly where recovered files tend to be written.
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_TRAILING = re.compile(r"[. ]+$")


def sanitize_component(name: str, fallback: str = "unnamed") -> str:
    """Make a single path component safe to write on any common filesystem."""
    name = unicodedata.normalize("NFC", name)
    name = _UNSAFE.sub("_", name)
    name = _TRAILING.sub("", name).strip()
    # Reserved on Windows-derived filesystems; harmless to avoid everywhere.
    if name.upper().split(".")[0] in {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }:
        name = f"_{name}"
    return name[:255] or fallback


def unique_path(path: Path) -> Path:
    """Return `path`, or `path` with a ` (n)` suffix if it already exists.

    Used so that organizing never silently overwrites a file whose content we
    have not proven identical.
    """
    if not path.exists():
        return path
    stem, suffix, parent = path.stem, path.suffix, path.parent
    for i in range(2, 10_000):
        candidate = parent / f"{stem} ({i}){suffix}"
        if not candidate.exists():
            return candidate
    raise FileExistsError(f"could not find a free name near {path}")


def is_within(child: Path, parent: Path) -> bool:
    """True if `child` is `parent` or lives underneath it.

    Guards against copying a directory into itself, which would otherwise
    recurse until the disk fills.
    """
    try:
        child.resolve().relative_to(parent.resolve())
    except (ValueError, OSError):
        return False
    return True


class Cancelled(Exception):
    """Raised inside a worker when the user cancels an operation."""


@dataclass
class CancelToken:
    """Cooperative cancellation shared between the UI and a worker thread."""

    _event: threading.Event = field(default_factory=threading.Event)

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def raise_if_cancelled(self) -> None:
        if self._event.is_set():
            raise Cancelled()
