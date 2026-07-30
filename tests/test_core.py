"""Core engine tests.

stdlib unittest rather than pytest, so `python -m unittest` works on a rescue
system with nothing installed.
"""

from __future__ import annotations

import struct
import tempfile
import unittest
from pathlib import Path

from coppycat.core import copy as copy_core
from coppycat.core import exif, hashing, organize, recover, scan
from coppycat.core.util import human_bytes, is_within, sanitize_component, unique_path


def make_exif_jpeg(path: Path, when: str = "2019:07:04 13:45:01") -> None:
    """Write a minimal but structurally real JPEG carrying DateTimeOriginal."""
    stamp = when.encode() + b"\x00"
    header = b"II" + struct.pack("<H", 42) + struct.pack("<I", 8)
    exif_ifd_offset = 8 + 2 + 12 + 4
    ifd0 = (struct.pack("<H", 1)
            + struct.pack("<HHI", 0x8769, 4, 1)
            + struct.pack("<I", exif_ifd_offset)
            + struct.pack("<I", 0))
    data_offset = exif_ifd_offset + 2 + 12 + 4
    sub_ifd = (struct.pack("<H", 1)
               + struct.pack("<HHI", 0x9003, 2, len(stamp))
               + struct.pack("<I", data_offset)
               + struct.pack("<I", 0))
    payload = b"Exif\x00\x00" + header + ifd0 + sub_ifd + stamp
    app1 = b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload
    quant = b"\xff\xdb" + struct.pack(">H", 4) + b"\x00\x00"
    path.write_bytes(b"\xff\xd8" + app1 + quant + b"\xff\xd9")


class TempTree(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.src = self.root / "src"
        self.dst = self.root / "dst"
        (self.src / "photos").mkdir(parents=True)
        (self.src / "docs").mkdir(parents=True)
        (self.src / "photos" / "big.jpg").write_bytes(b"A" * 100_000)
        (self.src / "docs" / "notes.txt").write_text("hello")
        make_exif_jpeg(self.src / "photos" / "holiday.jpg")

    def tearDown(self) -> None:
        self._tmp.cleanup()


class TestUtil(unittest.TestCase):
    def test_human_bytes(self):
        self.assertEqual(human_bytes(512), "512 B")
        self.assertEqual(human_bytes(1024), "1.0 KiB")
        self.assertEqual(human_bytes(1024 ** 3), "1.0 GiB")

    def test_sanitize_strips_unsafe_characters(self):
        self.assertEqual(sanitize_component("a/b:c*d?.txt"), "a_b_c_d_.txt")
        self.assertEqual(sanitize_component("trailing. "), "trailing")
        self.assertTrue(sanitize_component("CON.txt").startswith("_"))
        self.assertEqual(sanitize_component(""), "unnamed")

    def test_unique_path_avoids_collision(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "f.txt"
            self.assertEqual(unique_path(target), target)
            target.write_text("x")
            self.assertEqual(unique_path(target).name, "f (2).txt")

    def test_is_within(self):
        self.assertTrue(is_within(Path("/a/b/c"), Path("/a")))
        self.assertFalse(is_within(Path("/a"), Path("/a/b")))


class TestScan(TempTree):
    def test_finds_files_and_categories(self):
        result = scan.scan(self.src)
        self.assertEqual(result.file_count, 3)
        counts = result.by_category()
        self.assertEqual(counts[scan.Category.IMAGE], 2)
        self.assertEqual(counts[scan.Category.DOCUMENT], 1)

    def test_relative_paths_are_preserved(self):
        result = scan.scan(self.src)
        names = {f.relative.as_posix() for f in result.files}
        self.assertIn("photos/big.jpg", names)
        self.assertIn("docs/notes.txt", names)

    def test_symlinks_are_skipped(self):
        (self.src / "link.jpg").symlink_to(self.src / "photos" / "big.jpg")
        result = scan.scan(self.src)
        self.assertEqual(result.skipped_symlinks, 1)
        self.assertEqual(result.file_count, 3)

    def test_missing_root_is_reported_not_raised(self):
        result = scan.scan(self.root / "nope")
        self.assertEqual(result.file_count, 0)
        self.assertTrue(result.errors)


class TestHashing(TempTree):
    def test_identical_content_matches(self):
        a = self.src / "docs" / "notes.txt"
        b = self.root / "copy.txt"
        b.write_text("hello")
        self.assertTrue(hashing.hashes_match(a, b))

    def test_differing_content_does_not_match(self):
        a = self.src / "docs" / "notes.txt"
        b = self.root / "other.txt"
        b.write_text("hellp")
        self.assertFalse(hashing.hashes_match(a, b))

    def test_limit_hashes_only_a_prefix(self):
        path = self.src / "photos" / "big.jpg"
        self.assertNotEqual(hashing.hash_file(path),
                            hashing.hash_file(path, limit=1000))


class TestCopy(TempTree):
    def test_copies_and_verifies(self):
        report = copy_core.copy_tree(scan.scan(self.src), self.dst)
        self.assertEqual(report.succeeded, 3)
        self.assertFalse(report.failures)
        self.assertTrue((self.dst / "photos" / "big.jpg").exists())
        for result in report.results:
            self.assertEqual(result.source_hash, result.dest_hash)

    def test_second_run_skips_verified_files(self):
        scanned = scan.scan(self.src)
        copy_core.copy_tree(scanned, self.dst)
        report = copy_core.copy_tree(scanned, self.dst)
        self.assertTrue(all(r.outcome is copy_core.Outcome.SKIPPED
                            for r in report.results))

    def test_truncated_destination_is_resumed(self):
        scanned = scan.scan(self.src)
        copy_core.copy_tree(scanned, self.dst)
        target = self.dst / "photos" / "big.jpg"
        with target.open("r+b") as f:
            f.truncate(40_000)

        report = copy_core.copy_tree(scanned, self.dst)
        resumed = [r for r in report.results
                   if r.outcome is copy_core.Outcome.RESUMED]
        self.assertEqual(len(resumed), 1)
        self.assertEqual(resumed[0].bytes_copied, 60_000)
        self.assertEqual(target.stat().st_size, 100_000)

    def test_corrupted_same_size_destination_is_rewritten(self):
        scanned = scan.scan(self.src)
        copy_core.copy_tree(scanned, self.dst)
        target = self.dst / "photos" / "big.jpg"
        with target.open("r+b") as f:
            f.seek(10)
            f.write(b"ZZZZ")

        report = copy_core.copy_tree(scanned, self.dst)
        rewritten = [r for r in report.results
                     if r.outcome is copy_core.Outcome.COPIED]
        self.assertEqual(len(rewritten), 1)
        self.assertTrue(hashing.hashes_match(self.src / "photos" / "big.jpg", target))

    def test_destination_inside_source_is_rejected(self):
        with self.assertRaises(copy_core.CopyError):
            copy_core.copy_tree(scan.scan(self.src), self.src / "inner")


class TestExif(TempTree):
    def test_reads_capture_date(self):
        taken = exif.capture_date(self.src / "photos" / "holiday.jpg")
        self.assertIsNotNone(taken)
        self.assertEqual((taken.year, taken.month, taken.day), (2019, 7, 4))

    def test_returns_none_without_exif(self):
        self.assertIsNone(exif.capture_date(self.src / "photos" / "big.jpg"))

    def test_ignores_zeroed_camera_clock(self):
        path = self.root / "dead-clock.jpg"
        make_exif_jpeg(path, "0000:00:00 00:00:00")
        self.assertIsNone(exif.capture_date(path))

    def test_non_image_is_ignored(self):
        self.assertIsNone(exif.capture_date(self.src / "docs" / "notes.txt"))


class TestOrganize(TempTree):
    def test_plan_touches_nothing(self):
        plan = organize.plan(scan.scan(self.src), self.dst)
        self.assertTrue(plan.moves)
        self.assertFalse(self.dst.exists())

    def test_exif_date_wins_over_mtime(self):
        plan = organize.plan(scan.scan(self.src), self.dst)
        holiday = next(m for m in plan.moves if m.entry.path.name == "holiday.jpg")
        self.assertIs(holiday.date_source, organize.DateSource.EXIF)
        self.assertIn("2019", holiday.target.as_posix())

    def test_layouts_produce_different_trees(self):
        scanned = scan.scan(self.src)
        by_type = organize.plan(scanned, self.dst, layout=organize.Layout.BY_TYPE)
        flat = organize.plan(scanned, self.dst, layout=organize.Layout.FLAT)
        self.assertTrue(any("Images" in m.target.as_posix() for m in by_type.moves))
        self.assertTrue(all(m.target.parent == self.dst for m in flat.moves))

    def test_duplicates_detected_but_not_deleted(self):
        (self.src / "docs" / "dupe.jpg").write_bytes(b"A" * 100_000)
        plan = organize.plan(scan.scan(self.src), self.dst)
        self.assertEqual(len(plan.duplicates), 1)

        organize.apply(plan, include_duplicates=True)
        quarantined = list((self.dst / "_Duplicates").rglob("*.jpg"))
        self.assertEqual(len(quarantined), 1)
        # Both originals survive: nothing is ever deleted.
        self.assertTrue((self.src / "docs" / "dupe.jpg").exists())
        self.assertTrue((self.src / "photos" / "big.jpg").exists())

    def test_apply_copies_by_default(self):
        plan = organize.plan(scan.scan(self.src), self.dst)
        applied, errors = organize.apply(plan)
        self.assertEqual(applied, 3)
        self.assertEqual(errors, [])
        self.assertTrue((self.src / "docs" / "notes.txt").exists())

    def test_apply_move_removes_the_source(self):
        plan = organize.plan(scan.scan(self.src), self.dst)
        organize.apply(plan, move=True)
        self.assertFalse((self.src / "docs" / "notes.txt").exists())


class TestRecover(unittest.TestCase):
    def test_ddrescue_command_shape(self):
        cmd = recover.ddrescue_command("/dev/sdb", Path("/mnt/r.img"))
        self.assertEqual(cmd[0], "ddrescue")
        self.assertIn("/dev/sdb", cmd)
        self.assertIn("/mnt/r.img", cmd)
        self.assertIn("/mnt/r.img.map", cmd)

    def test_fast_pass_skips_trim_and_scrape(self):
        cmd = recover.ddrescue_command("/dev/sdb", Path("r.img"), first_pass_only=True)
        self.assertIn("--no-trim", cmd)
        self.assertIn("--no-scrape", cmd)
        self.assertIn("--retry-passes=0", cmd)

    def test_parses_status_line(self):
        parsed = recover.parse_rescue_line(
            "rescued: 1502 MB, bad areas: 3, bad size: 12 kB, pct rescued: 41.55%"
        )
        self.assertEqual(parsed.rescued, 1_502_000_000)
        self.assertEqual(parsed.bad_areas, 3)
        self.assertEqual(parsed.percent, 41.55)

    def test_ignores_non_status_output(self):
        self.assertIsNone(recover.parse_rescue_line("GNU ddrescue 1.28"))

    def test_missing_tool_names_the_package(self):
        status = recover.tool_status(recover.Tool.PHOTOREC)
        self.assertIn("testdisk", status.install_hint)

    def test_preflight_flags_a_missing_device(self):
        warnings = recover.preflight("/dev/definitely-not-here",
                                     Path(tempfile.gettempdir()) / "x.img")
        self.assertTrue(any("does not exist" in w for w in warnings))


if __name__ == "__main__":
    unittest.main()
