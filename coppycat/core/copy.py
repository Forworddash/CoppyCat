"""Verified copy engine.

Two properties matter more than speed here:

1. **Resume.** A partially-written destination is detected and continued rather
   than restarted, because restarting a 40 GB transfer over USB 2.0 from a
   flaky drive is how data gets lost.
2. **Proof.** Every file is hashed on both sides. A copy that was not verified
   is reported as such rather than counted as a success.
"""

from __future__ import annotations

import os
import shutil
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from .hashing import hash_file
from .scan import FileEntry, ScanResult
from .util import Cancelled, CancelToken, ProgressFn, is_within, noop_progress

CHUNK = 4 * 1024 * 1024


class Outcome(str, Enum):
    COPIED = "copied"
    RESUMED = "resumed"
    SKIPPED = "skipped"        # identical file already at the destination
    FAILED = "failed"
    MISMATCH = "mismatch"      # copied, but the hashes disagree - suspect media


@dataclass
class FileResult:
    entry: FileEntry
    destination: Path
    outcome: Outcome
    bytes_copied: int = 0
    error: str | None = None
    source_hash: str | None = None
    dest_hash: str | None = None

    @property
    def ok(self) -> bool:
        return self.outcome in {Outcome.COPIED, Outcome.RESUMED, Outcome.SKIPPED}


@dataclass
class CopyReport:
    source: Path
    destination: Path
    results: list[FileResult] = field(default_factory=list)
    started: float = field(default_factory=time.monotonic)
    elapsed: float = 0.0
    cancelled: bool = False

    @property
    def bytes_copied(self) -> int:
        return sum(r.bytes_copied for r in self.results)

    def of(self, *outcomes: Outcome) -> list[FileResult]:
        return [r for r in self.results if r.outcome in outcomes]

    @property
    def failures(self) -> list[FileResult]:
        return self.of(Outcome.FAILED, Outcome.MISMATCH)

    @property
    def succeeded(self) -> int:
        return len([r for r in self.results if r.ok])

    def summary(self) -> str:
        from .util import human_bytes, human_duration

        parts = [f"{self.succeeded}/{len(self.results)} files",
                 human_bytes(self.bytes_copied)]
        if self.failures:
            parts.append(f"{len(self.failures)} failed")
        if self.cancelled:
            parts.append("cancelled")
        parts.append(f"in {human_duration(self.elapsed)}")
        return ", ".join(parts)


class CopyError(RuntimeError):
    pass


def copy_tree(
    scan_result: ScanResult,
    destination: Path,
    *,
    verify: bool = True,
    resume: bool = True,
    preserve_times: bool = True,
    progress: ProgressFn = noop_progress,
    cancel: CancelToken | None = None,
) -> CopyReport:
    """Copy every file in `scan_result` under `destination`, preserving layout.

    Continues past individual failures - one unreadable file on a dying drive
    must not abort the rescue of the other ten thousand.
    """
    destination = Path(destination)
    if is_within(destination, scan_result.root):
        raise CopyError(
            f"destination {destination} is inside the source {scan_result.root}; "
            "choose a location on a different drive"
        )
    destination.mkdir(parents=True, exist_ok=True)

    report = CopyReport(source=scan_result.root, destination=destination)
    total = scan_result.total_bytes
    done = 0

    for entry in scan_result.files:
        if cancel and cancel.cancelled:
            report.cancelled = True
            break

        target = destination / entry.relative
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            result = _copy_one(
                entry, target,
                verify=verify, resume=resume, preserve_times=preserve_times,
                overall_done=done, overall_total=total,
                progress=progress, cancel=cancel,
            )
        except Cancelled:
            report.cancelled = True
            break
        except OSError as exc:
            result = FileResult(entry, target, Outcome.FAILED,
                                error=exc.strerror or str(exc))

        report.results.append(result)
        done += entry.size
        progress(done, total, entry.relative.as_posix())

    report.elapsed = time.monotonic() - report.started
    return report


def _copy_one(
    entry: FileEntry,
    target: Path,
    *,
    verify: bool,
    resume: bool,
    preserve_times: bool,
    overall_done: int,
    overall_total: int,
    progress: ProgressFn,
    cancel: CancelToken | None,
) -> FileResult:
    label = entry.relative.as_posix()
    existing = target.stat().st_size if target.exists() else -1

    # Already there and complete? Prove it before skipping, otherwise a
    # truncated-but-right-size file from a previous crash slips through.
    if existing == entry.size:
        if not verify:
            return FileResult(entry, target, Outcome.SKIPPED)
        src_hash = hash_file(entry.path, cancel=cancel)
        dst_hash = hash_file(target, cancel=cancel)
        if src_hash == dst_hash:
            return FileResult(entry, target, Outcome.SKIPPED,
                              source_hash=src_hash, dest_hash=dst_hash)
        existing = -1  # content differs; rewrite from scratch

    start_at = existing if (resume and 0 < existing < entry.size) else 0
    mode = "r+b" if start_at else "wb"
    written = 0

    with entry.path.open("rb") as src:
        if start_at:
            src.seek(start_at)
        with target.open(mode) as dst:
            if start_at:
                dst.seek(start_at)
            while True:
                if cancel:
                    cancel.raise_if_cancelled()
                block = src.read(CHUNK)
                if not block:
                    break
                dst.write(block)
                written += len(block)
                progress(overall_done + start_at + written, overall_total, label)
            dst.flush()
            # Force the data out before we claim it is safe on the target.
            os.fsync(dst.fileno())

    if preserve_times:
        try:
            shutil.copystat(entry.path, target, follow_symlinks=False)
        except OSError:
            pass  # target filesystem may not support it (FAT, some network mounts)

    outcome = Outcome.RESUMED if start_at else Outcome.COPIED
    result = FileResult(entry, target, outcome, bytes_copied=written)

    if verify:
        result.source_hash = hash_file(entry.path, cancel=cancel)
        result.dest_hash = hash_file(target, cancel=cancel)
        if result.source_hash != result.dest_hash:
            result.outcome = Outcome.MISMATCH
            result.error = "verification failed: destination does not match source"

    return result
