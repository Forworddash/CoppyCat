"""Block device enumeration via lsblk, plus mounting through udisks.

Everything here is read-only with respect to the device itself. Mounting is the
one exception, and it goes through `udisksctl` so it works unprivileged and
mounts under /run/media rather than somewhere the user has to clean up.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

LSBLK_COLUMNS = (
    "NAME,PATH,SIZE,TYPE,RM,HOTPLUG,MOUNTPOINTS,FSTYPE,LABEL,MODEL,TRAN,RO,VENDOR"
)

# lsblk reports these in the mountpoints list but they are not directories.
_PSEUDO_MOUNTS = {"[SWAP]"}


@dataclass
class Volume:
    """A mountable partition, or a whole disk that carries a filesystem."""

    path: str                      # /dev/sdb1
    name: str                      # sdb1
    size: int                      # bytes
    fstype: str | None
    label: str | None
    mountpoint: Path | None
    read_only: bool

    @property
    def display_name(self) -> str:
        return self.label or f"{human_size(self.size)} volume ({self.name})"

    @property
    def mounted(self) -> bool:
        return self.mountpoint is not None


@dataclass
class Device:
    """A physical disk and the volumes on it."""

    path: str                      # /dev/sdb
    name: str                      # sdb
    size: int
    model: str | None
    vendor: str | None
    transport: str | None          # usb, sata, nvme...
    removable: bool
    hotplug: bool
    read_only: bool
    volumes: list[Volume] = field(default_factory=list)

    @property
    def is_external(self) -> bool:
        """Best-effort guess at 'a drive the user plugged in'.

        USB transport is the strong signal; `rm`/`hotplug` catch card readers
        and eSATA docks that report a non-USB transport.
        """
        return self.transport == "usb" or self.removable or self.hotplug

    @property
    def display_name(self) -> str:
        parts = [p.strip() for p in (self.vendor, self.model) if p and p.strip()]
        return " ".join(parts) or self.name


def human_size(n: float) -> str:
    from .util import human_bytes

    return human_bytes(n)


class DeviceError(RuntimeError):
    """lsblk/udisks unavailable or failed."""


def _clean(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value or None


def _first_mountpoint(node: dict) -> Path | None:
    for mp in node.get("mountpoints") or []:
        if isinstance(mp, str) and mp not in _PSEUDO_MOUNTS:
            return Path(mp)
    return None


def _volume_from(node: dict) -> Volume:
    return Volume(
        path=node.get("path") or "",
        name=node.get("name") or "",
        size=int(node.get("size") or 0),
        fstype=_clean(node.get("fstype")),
        label=_clean(node.get("label")),
        mountpoint=_first_mountpoint(node),
        read_only=bool(node.get("ro")),
    )


def list_devices(*, external_only: bool = False) -> list[Device]:
    """Enumerate disks and their volumes.

    Raises DeviceError if lsblk is missing or unparseable, so the UI can show
    an explanation instead of an empty list that looks like "no drives".
    """
    if not shutil.which("lsblk"):
        raise DeviceError("lsblk not found; install util-linux")

    try:
        out = subprocess.run(
            ["lsblk", "-J", "-b", "-o", LSBLK_COLUMNS],
            capture_output=True, text=True, check=True, timeout=15,
        ).stdout
        tree = json.loads(out)
    except subprocess.CalledProcessError as exc:
        raise DeviceError(f"lsblk failed: {exc.stderr.strip() or exc}") from exc
    except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as exc:
        raise DeviceError(f"could not read block devices: {exc}") from exc

    devices: list[Device] = []
    for node in tree.get("blockdevices", []):
        if node.get("type") != "disk":
            continue
        # Skip zram, loopback and other virtual devices - they are never the
        # drive somebody is trying to rescue.
        if re.match(r"^(zram|loop|ram)\d*$", node.get("name") or ""):
            continue

        device = Device(
            path=node.get("path") or "",
            name=node.get("name") or "",
            size=int(node.get("size") or 0),
            model=_clean(node.get("model")),
            vendor=_clean(node.get("vendor")),
            transport=_clean(node.get("tran")),
            removable=bool(node.get("rm")),
            hotplug=bool(node.get("hotplug")),
            read_only=bool(node.get("ro")),
        )

        children = node.get("children") or []
        for child in children:
            if child.get("type") in {"part", "crypt", "lvm"}:
                device.volumes.append(_volume_from(child))
        # An unpartitioned disk formatted directly (common on USB sticks).
        if not children and _clean(node.get("fstype")):
            device.volumes.append(_volume_from(node))

        if external_only and not device.is_external:
            continue
        devices.append(device)

    return devices


def mount(volume: Volume) -> Path:
    """Mount a volume via udisks and return its mountpoint.

    Already-mounted volumes return their existing mountpoint unchanged.
    """
    if volume.mountpoint:
        return volume.mountpoint
    if not shutil.which("udisksctl"):
        raise DeviceError("udisksctl not found; install udisks2")

    try:
        result = subprocess.run(
            ["udisksctl", "mount", "-b", volume.path, "--no-user-interaction"],
            capture_output=True, text=True, timeout=60,
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        raise DeviceError(f"mounting {volume.path} failed: {exc}") from exc

    combined = f"{result.stdout}\n{result.stderr}"
    # udisksctl prints: "Mounted /dev/sdb1 at /run/media/user/LABEL"
    match = re.search(r" at (.+?)\.?\s*$", combined.strip(), re.MULTILINE)
    if match:
        path = Path(match.group(1).strip())
        volume.mountpoint = path
        return path
    if result.returncode != 0:
        raise DeviceError(combined.strip() or f"could not mount {volume.path}")
    raise DeviceError(f"mounted {volume.path} but could not determine where")


def unmount(volume: Volume) -> None:
    if not shutil.which("udisksctl"):
        raise DeviceError("udisksctl not found; install udisks2")
    result = subprocess.run(
        ["udisksctl", "unmount", "-b", volume.path, "--no-user-interaction"],
        capture_output=True, text=True, timeout=60,
    )
    if result.returncode != 0:
        raise DeviceError(result.stderr.strip() or f"could not unmount {volume.path}")
    volume.mountpoint = None
