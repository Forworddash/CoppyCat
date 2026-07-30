"""Content hashing.

BLAKE2b rather than SHA-256: it is in the standard library, and it is roughly
twice as fast on the 64-bit machines this runs on, which matters when the
verify stage has to re-read every byte that was just written.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from .util import CancelToken, ProgressFn, noop_progress

CHUNK = 4 * 1024 * 1024

# 16 bytes is plenty to distinguish files within one job while keeping the
# digests short enough to read in a duplicate report.
DIGEST_SIZE = 16


def hash_file(
    path: Path,
    *,
    progress: ProgressFn = noop_progress,
    cancel: CancelToken | None = None,
    limit: int | None = None,
) -> str:
    """Hash a file's contents, streaming so memory use stays flat.

    `limit` hashes only the first N bytes, which is how the duplicate finder
    cheaply shortlists candidates before paying for a full read.
    """
    h = hashlib.blake2b(digest_size=DIGEST_SIZE)
    total = path.stat().st_size if limit is None else min(limit, path.stat().st_size)
    done = 0
    with path.open("rb") as f:
        while True:
            if cancel:
                cancel.raise_if_cancelled()
            want = CHUNK if limit is None else min(CHUNK, limit - done)
            if want <= 0:
                break
            block = f.read(want)
            if not block:
                break
            h.update(block)
            done += len(block)
            progress(done, total, path.name)
    return h.hexdigest()


def hashes_match(a: Path, b: Path, *, cancel: CancelToken | None = None) -> bool:
    """Compare two files by content.

    Size is checked first because it rules out most mismatches for free.
    """
    try:
        if a.stat().st_size != b.stat().st_size:
            return False
    except OSError:
        return False
    return hash_file(a, cancel=cancel) == hash_file(b, cancel=cancel)
