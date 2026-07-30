"""Entry point. Launches the GUI, or runs a stage headlessly.

The CLI exists so the same engine works over SSH or from a rescue USB where no
display is available - which is exactly when you most need it.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="coppycat",
        description="Copy, verify, organize and recover files from external drives.",
    )
    parser.add_argument("--version", action="version", version=f"coppycat {__version__}")
    subparsers = parser.add_subparsers(dest="command")

    gui = subparsers.add_parser("gui", help="launch the graphical interface (default)")
    gui.add_argument("source", nargs="?", type=Path, help="preselect a source folder")

    subparsers.add_parser("devices", help="list block devices")

    p_scan = subparsers.add_parser("scan", help="summarize a folder")
    p_scan.add_argument("source", type=Path)

    p_copy = subparsers.add_parser("copy", help="copy a folder with verification")
    p_copy.add_argument("source", type=Path)
    p_copy.add_argument("destination", type=Path)
    p_copy.add_argument("--no-verify", action="store_true")
    p_copy.add_argument("--no-resume", action="store_true")

    p_org = subparsers.add_parser("organize", help="preview or apply a folder layout")
    p_org.add_argument("source", type=Path)
    p_org.add_argument("destination", type=Path)
    p_org.add_argument("--layout", default="by-type-date",
                       choices=["by-type-date", "by-date", "by-type", "flat"])
    p_org.add_argument("--apply", action="store_true",
                       help="actually move files (default is preview only)")

    subparsers.add_parser("tools", help="check which recovery tools are installed")

    args = parser.parse_args(argv)

    if args.command in (None, "gui"):
        return _gui(getattr(args, "source", None))
    return _cli(args)


def _gui(source: Path | None) -> int:
    try:
        from .ui.app import run
    except (ImportError, ValueError) as exc:
        print(f"Cannot start the GUI: {exc}", file=sys.stderr)
        print("Install the GTK bindings with: sudo pacman -S gtk4 python-gobject",
              file=sys.stderr)
        print("The CLI still works - try: coppycat --help", file=sys.stderr)
        return 1
    return run(source)


def _cli(args: argparse.Namespace) -> int:
    from .core import copy as copy_core
    from .core import devices, organize, recover, scan
    from .core.util import human_bytes

    if args.command == "devices":
        try:
            found = devices.list_devices()
        except devices.DeviceError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        for device in found:
            tag = "external" if device.is_external else "internal"
            print(f"{device.path}  {human_bytes(device.size):>10}  {tag:8}  "
                  f"{device.display_name}")
            for volume in device.volumes:
                where = volume.mountpoint or "not mounted"
                print(f"  {volume.path:14} {volume.fstype or '-':8} "
                      f"{volume.label or '-':16} {where}")
        return 0

    if args.command == "tools":
        missing = False
        for tool, status in recover.check_tools().items():
            if status.available:
                print(f"[ok]      {tool.value:10} {status.version or status.path}")
            else:
                missing = True
                print(f"[missing] {tool.value:10} {status.install_hint}")
        return 1 if missing else 0

    if args.command == "scan":
        result = scan.scan(args.source)
        print(f"{result.file_count} files, {human_bytes(result.total_bytes)}")
        for category, count in sorted(result.by_category().items(),
                                      key=lambda kv: -kv[1]):
            print(f"  {category.value:12} {count:>7}")
        for path, error in result.errors:
            print(f"  unreadable: {path} ({error})", file=sys.stderr)
        return 0

    if args.command == "copy":
        scanned = scan.scan(args.source)
        print(f"{scanned.file_count} files, {human_bytes(scanned.total_bytes)}")
        report = copy_core.copy_tree(
            scanned, args.destination,
            verify=not args.no_verify, resume=not args.no_resume,
            progress=_terminal_progress,
        )
        print(f"\n{report.summary()}")
        for failure in report.failures:
            print(f"  {failure.outcome.value}: {failure.entry.relative} "
                  f"({failure.error})", file=sys.stderr)
        return 1 if report.failures else 0

    if args.command == "organize":
        scanned = scan.scan(args.source)
        plan = organize.plan(scanned, args.destination,
                             layout=organize.Layout(args.layout))
        print(plan.summary())
        for folder, count in plan.folders().items():
            print(f"  {folder}  ({count})")
        if not args.apply:
            print("\nPreview only. Re-run with --apply to move files.")
            return 0
        applied, errors = organize.apply(plan, include_duplicates=True)
        print(f"organized {applied} files")
        for path, error in errors:
            print(f"  error: {path} ({error})", file=sys.stderr)
        return 1 if errors else 0

    return 0


def _terminal_progress(done: int, total: int, label: str) -> None:
    from .core.util import human_bytes

    if total <= 0:
        return
    pct = 100 * done / total
    line = f"\r{pct:5.1f}%  {human_bytes(done)} / {human_bytes(total)}  {label[:50]}"
    sys.stdout.write(line.ljust(100)[:100])
    sys.stdout.flush()


if __name__ == "__main__":
    raise SystemExit(main())
