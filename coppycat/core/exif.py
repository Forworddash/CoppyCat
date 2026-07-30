"""Minimal EXIF capture-date reader.

Deliberately not a general EXIF library. It answers one question - "when was
this photo taken?" - with no third-party dependency, because the organizer must
work on a machine where pip is not an option.

Only DateTimeOriginal (0x9003) and DateTimeDigitized (0x9004) are read, from
JPEG APP1 and bare TIFF headers. Anything else returns None and the caller
falls back to mtime.
"""

from __future__ import annotations

import struct
from datetime import datetime
from pathlib import Path

_DATETIME_ORIGINAL = 0x9003
_DATETIME_DIGITIZED = 0x9004
_EXIF_IFD_POINTER = 0x8769

# Formats we can find a capture date in. Containers like HEIC and MP4 store it
# elsewhere and are left to mtime.
EXIF_SUFFIXES = {".jpg", ".jpeg", ".tif", ".tiff", ".dng", ".nef", ".cr2", ".arw",
                 ".orf", ".rw2", ".pef", ".srw"}


def capture_date(path: Path) -> datetime | None:
    """Return the photo's capture time, or None if it is not recorded."""
    if path.suffix.lower() not in EXIF_SUFFIXES:
        return None
    try:
        with path.open("rb") as f:
            head = f.read(4)
            if head[:2] == b"\xff\xd8":          # JPEG
                return _from_jpeg(f)
            if head[:2] in (b"II", b"MM"):       # TIFF and TIFF-based raw
                f.seek(0)
                return _from_tiff(f.read(_TIFF_READ_LIMIT))
    except (OSError, struct.error, ValueError, IndexError):
        return None
    return None


# Enough to cover the metadata block at the front of a raw file without
# pulling a 50 MB image into memory.
_TIFF_READ_LIMIT = 256 * 1024


def _from_jpeg(f) -> datetime | None:
    """Walk JPEG segment markers looking for the APP1/Exif block."""
    f.seek(2)
    while True:
        marker = f.read(2)
        if len(marker) < 2 or marker[0] != 0xFF:
            return None
        # Start of scan - image data begins, no more metadata worth reading.
        if marker[1] in (0xDA, 0xD9):
            return None
        size_bytes = f.read(2)
        if len(size_bytes) < 2:
            return None
        size = struct.unpack(">H", size_bytes)[0] - 2
        if size < 0:
            return None
        if marker[1] == 0xE1:  # APP1
            payload = f.read(size)
            if payload[:6] == b"Exif\x00\x00":
                return _from_tiff(payload[6:])
        else:
            f.seek(size, 1)


def _from_tiff(data: bytes) -> datetime | None:
    if len(data) < 8:
        return None
    endian = "<" if data[:2] == b"II" else ">" if data[:2] == b"MM" else None
    if endian is None or struct.unpack(endian + "H", data[2:4])[0] != 42:
        return None

    offset = struct.unpack(endian + "I", data[4:8])[0]
    # Follow IFD0, then the Exif sub-IFD it points at. Two hops is enough for
    # every camera format in EXIF_SUFFIXES.
    for _ in range(2):
        tags = _read_ifd(data, offset, endian)
        if tags is None:
            return None
        for tag in (_DATETIME_ORIGINAL, _DATETIME_DIGITIZED):
            if tag in tags:
                parsed = _parse_datetime(tags[tag])
                if parsed:
                    return parsed
        if _EXIF_IFD_POINTER not in tags:
            return None
        offset = tags[_EXIF_IFD_POINTER]
    return None


def _read_ifd(data: bytes, offset: int, endian: str) -> dict[int, object] | None:
    """Read one IFD, returning {tag: value} for the few types we care about."""
    if offset <= 0 or offset + 2 > len(data):
        return None
    count = struct.unpack(endian + "H", data[offset:offset + 2])[0]
    tags: dict[int, object] = {}
    for i in range(count):
        pos = offset + 2 + i * 12
        if pos + 12 > len(data):
            break
        tag, type_id, length = struct.unpack(endian + "HHI", data[pos:pos + 8])
        raw = data[pos + 8:pos + 12]

        if type_id == 2 and length > 0:            # ASCII
            if length <= 4:
                value_bytes = raw[:length]
            else:
                start = struct.unpack(endian + "I", raw)[0]
                if start + length > len(data):
                    continue
                value_bytes = data[start:start + length]
            tags[tag] = value_bytes.split(b"\x00")[0].decode("ascii", "replace")
        elif type_id == 4 and length == 1:         # LONG (the sub-IFD pointer)
            tags[tag] = struct.unpack(endian + "I", raw)[0]
    return tags


def _parse_datetime(value: object) -> datetime | None:
    """EXIF stores 'YYYY:MM:DD HH:MM:SS'; cameras with a dead clock emit zeros."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or value.startswith("0000"):
        return None
    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None
