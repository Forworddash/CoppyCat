"""Wrappers around the real recovery tools.

CoppyCat does not implement disk recovery. ddrescue and photorec are decades of
hard-won edge-case handling and reimplementing them would be reckless. This
module runs them with sane arguments, streams their progress, and reports
clearly when they are not installed.

The recommended order is imaging first, then carving the *image*:

    1. ddrescue /dev/sdb rescue.img rescue.map   - one careful pass over the
       failing hardware, resumable via the map file
    2. photorec rescue.img                       - carve files from the image,
       hammering a file that cannot degrade further

Carving the live device instead means every retry stresses a drive that may
have only a few hours left.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable, Iterator

from .util import CancelToken

# Emitted for each line of tool output, plus a parsed fraction when available.
OutputFn = Callable[[str], None]


class Tool(str, Enum):
    DDRESCUE = "ddrescue"
    PHOTOREC = "photorec"
    TESTDISK = "testdisk"


# Arch package that provides each tool, so the UI can tell the user exactly
# what to install rather than just "not found".
PACKAGES: dict[Tool, str] = {
    Tool.DDRESCUE: "ddrescue",
    Tool.PHOTOREC: "testdisk",
    Tool.TESTDISK: "testdisk",
}

PURPOSE: dict[Tool, str] = {
    Tool.DDRESCUE: "Image a failing drive, retrying only the bad areas",
    Tool.PHOTOREC: "Carve files out of an image by content signature",
    Tool.TESTDISK: "Repair partition tables and undelete from intact filesystems",
}


@dataclass
class ToolStatus:
    tool: Tool
    path: str | None
    version: str | None = None

    @property
    def available(self) -> bool:
        return self.path is not None

    @property
    def install_hint(self) -> str:
        return f"sudo pacman -S {PACKAGES[self.tool]}"


def tool_status(tool: Tool) -> ToolStatus:
    path = shutil.which(tool.value)
    if not path:
        return ToolStatus(tool, None)
    return ToolStatus(tool, path, _version(path))


def check_tools() -> dict[Tool, ToolStatus]:
    return {tool: tool_status(tool) for tool in Tool}


def _version(path: str) -> str | None:
    for flag in ("--version", "/version"):
        try:
            out = subprocess.run([path, flag], capture_output=True, text=True,
                                 timeout=10)
            first = (out.stdout or out.stderr).strip().splitlines()
            if first:
                return first[0].strip()
        except (OSError, subprocess.SubprocessError):
            continue
    return None


class RecoveryError(RuntimeError):
    pass


@dataclass
class RescueProgress:
    """A parsed snapshot of a ddrescue status line."""

    rescued: int = 0            # bytes recovered
    bad_areas: int = 0
    bad_size: int = 0           # bytes still unreadable
    percent: float | None = None
    raw: str = ""


# ddrescue prints e.g. "rescued: 1234 MB, bad areas: 3, bad size: 12 kB"
_RESCUED = re.compile(r"rescued:\s+([\d.]+)\s*(\w?B)", re.I)
_BAD_AREAS = re.compile(r"bad areas:\s+(\d+)", re.I)
_BAD_SIZE = re.compile(r"bad size:\s+([\d.]+)\s*(\w?B)", re.I)
_PERCENT = re.compile(r"pct rescued:\s+([\d.]+)", re.I)

_UNITS = {"B": 1, "KB": 1000, "MB": 1000**2, "GB": 1000**3, "TB": 1000**4}


def _to_bytes(value: str, unit: str) -> int:
    try:
        return int(float(value) * _UNITS.get(unit.upper(), 1))
    except ValueError:
        return 0


def parse_rescue_line(line: str) -> RescueProgress | None:
    """Parse a ddrescue status line, or return None if it is not one."""
    if "rescued:" not in line.lower():
        return None
    progress = RescueProgress(raw=line.strip())
    if match := _RESCUED.search(line):
        progress.rescued = _to_bytes(*match.groups())
    if match := _BAD_AREAS.search(line):
        progress.bad_areas = int(match.group(1))
    if match := _BAD_SIZE.search(line):
        progress.bad_size = _to_bytes(*match.groups())
    if match := _PERCENT.search(line):
        progress.percent = float(match.group(1))
    return progress


def ddrescue_command(
    source: str,
    image: Path,
    mapfile: Path | None = None,
    *,
    first_pass_only: bool = False,
    retries: int = 3,
) -> list[str]:
    """Build the ddrescue argument list.

    Exposed separately so the UI can show the exact command before running it -
    anything touching a failing drive should be inspectable first.
    """
    mapfile = mapfile or image.with_suffix(image.suffix + ".map")
    cmd = [
        "ddrescue",
        "--idirect",        # bypass the page cache; we want the real sectors
        "--force",
        f"--retry-passes={0 if first_pass_only else retries}",
    ]
    if first_pass_only:
        # Skip the trimming/scraping phases: grab the easy data fast, before a
        # dying drive gets worse. Run again without this to retry the gaps.
        cmd.append("--no-trim")
        cmd.append("--no-scrape")
    cmd += [source, str(image), str(mapfile)]
    return cmd


def photorec_command(image: Path, output_dir: Path) -> list[str]:
    """Build a non-interactive photorec invocation.

    photorec is a curses app by default; /log /d ... /cmd drives it headless.
    """
    return [
        "photorec", "/log", "/d", str(output_dir / "recovered"),
        "/cmd", str(image), "wholespace,everything,enable,search",
    ]


def run_streaming(
    command: list[str],
    *,
    on_output: OutputFn,
    cancel: CancelToken | None = None,
    cwd: Path | None = None,
) -> int:
    """Run a command, streaming output line by line, cancellable.

    Returns the exit code. Cancellation sends SIGINT first - ddrescue traps it
    to flush its map file, which is what makes the next run resumable.
    """
    tool = command[0]
    if not shutil.which(tool):
        status = tool_status(Tool(tool)) if tool in {t.value for t in Tool} else None
        hint = f"; install with: {status.install_hint}" if status else ""
        raise RecoveryError(f"{tool} is not installed{hint}")

    try:
        process = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, bufsize=1, cwd=str(cwd) if cwd else None,
            start_new_session=True,
        )
    except OSError as exc:
        raise RecoveryError(f"could not start {tool}: {exc}") from exc

    try:
        assert process.stdout is not None
        for line in _lines(process.stdout):
            on_output(line)
            if cancel and cancel.cancelled:
                _interrupt(process)
                break
        return process.wait(timeout=60)
    except subprocess.TimeoutExpired:
        process.kill()
        return process.wait()
    finally:
        if process.poll() is None:
            _interrupt(process)


def _lines(stream) -> Iterator[str]:
    """Yield output lines, treating CR as a terminator too.

    ddrescue redraws its status in place with carriage returns; splitting on
    newlines alone would show nothing until the run finished.
    """
    buffer = ""
    while True:
        char = stream.read(1)
        if not char:
            break
        if char in "\r\n":
            if buffer.strip():
                yield buffer
            buffer = ""
        else:
            buffer += char
    if buffer.strip():
        yield buffer


def _interrupt(process: subprocess.Popen) -> None:
    """Ask politely, then insist."""
    try:
        os.killpg(os.getpgid(process.pid), signal.SIGINT)
        process.wait(timeout=15)
    except (subprocess.TimeoutExpired, ProcessLookupError, PermissionError, OSError):
        try:
            process.kill()
        except OSError:
            pass


def preflight(source: str, image: Path) -> list[str]:
    """Return a list of warnings about a proposed imaging run.

    Empty list means nothing looks wrong. These are warnings, not blocks - the
    user may know something we do not.
    """
    warnings: list[str] = []
    src = Path(source)

    if not src.exists():
        warnings.append(f"{source} does not exist")
    elif src.is_block_device() and os.geteuid() != 0:
        warnings.append(f"reading {source} directly usually needs root")

    if image.exists():
        warnings.append(f"{image} already exists and will be continued, not replaced")

    try:
        image.parent.mkdir(parents=True, exist_ok=True)
        free = shutil.disk_usage(image.parent).free
        if src.is_block_device():
            size = _block_size(source)
            if size and size > free:
                from .util import human_bytes
                warnings.append(
                    f"{source} is {human_bytes(size)} but only "
                    f"{human_bytes(free)} is free at {image.parent}"
                )
    except OSError as exc:
        warnings.append(f"cannot write to {image.parent}: {exc}")

    if src.is_block_device() and image.resolve().is_relative_to(Path("/")):
        # Writing the image onto the drive being rescued is self-defeating.
        try:
            if _same_device(src, image.parent):
                warnings.append(
                    "the image is being written to the drive you are rescuing; "
                    "choose a different disk"
                )
        except OSError:
            pass

    return warnings


def _block_size(device: str) -> int | None:
    try:
        out = subprocess.run(["lsblk", "-b", "-dn", "-o", "SIZE", device],
                             capture_output=True, text=True, timeout=10)
        return int(out.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _same_device(block_device: Path, target_dir: Path) -> bool:
    """True if target_dir lives on a partition of block_device."""
    name = block_device.name
    try:
        out = subprocess.run(
            ["lsblk", "-nro", "MOUNTPOINTS", f"/dev/{name}"],
            capture_output=True, text=True, timeout=10,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    resolved = str(target_dir.resolve())
    return any(
        mount and resolved.startswith(mount)
        for mount in (line.strip() for line in out.splitlines())
        if mount not in {"", "[SWAP]"}
    )
