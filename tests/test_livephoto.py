from __future__ import annotations

from contextlib import contextmanager, ExitStack
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import struct
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))

from livephoto_pair_check import copying
from livephoto_pair_check.cli import main
from livephoto_pair_check.metadata import read_content_identifier
from livephoto_pair_check.report import csv_manifest, html_report
from livephoto_pair_check.scanner import scan_library


@contextmanager
def _workspace():
    # Inherit the checkout's ACL on Windows, including in restricted environments.
    root = PROJECT / f".test-{uuid4().hex}"
    root.mkdir()
    try:
        yield root
    finally:
        shutil.rmtree(root)


def _box(btype: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), btype) + payload


def _build_apple_makernote(content_id: str, endian: str) -> bytes:
    raw_id = content_id.encode("ascii") + b"\x00"
    header = b"Apple iOS\x00\x00\x01" + (b"II" if endian == "<" else b"MM")
    # 1 IFD entry at offset 16 (12 bytes), string data starts at offset 28 relative to MakerNote start
    entry = struct.pack(endian + "HHII", 0x0011, 2, len(raw_id), 28)
    return header + struct.pack(endian + "H", 1) + entry + raw_id


def _build_tiff_with_makernote(content_id: str, maker_endian: str = ">") -> bytes:
    mn = _build_apple_makernote(content_id, maker_endian)
    # Big-endian TIFF: header(8) + IFD0(2 + 12 + 4 = 18) -> ExifIFD at 26 (2 + 12 + 4 = 18) -> MN at 44
    ifd0 = struct.pack(">H", 1) + struct.pack(">HHII", 0x8769, 4, 1, 26) + struct.pack(">I", 0)
    exif_ifd = struct.pack(">H", 1) + struct.pack(">HHII", 0x927C, 7, len(mn), 44) + struct.pack(">I", 0)
    return b"MM" + struct.pack(">HI", 42, 8) + ifd0 + exif_ifd + mn


def _build_jpeg(content_id: str | None, maker_endian: str = ">") -> bytes:
    body = b"\xff\xd8"
    if content_id is not None:
        exif_payload = b"Exif\x00\x00" + _build_tiff_with_makernote(content_id, maker_endian)
        body += b"\xff\xe1" + struct.pack(">H", 2 + len(exif_payload)) + exif_payload
    return body + b"\xff\xd9"


def _build_heic(content_id: str, prefix: bytes = b"") -> bytes:
    ftyp = _box(b"ftyp", b"heic\x00\x00\x00\x00heic")
    exif_item = struct.pack(">I", len(prefix)) + prefix + _build_tiff_with_makernote(content_id)
    # Build infe + iinf + placeholder iloc with known byte offset
    infe = _box(b"infe", struct.pack(">BBBBHH", 2, 0, 0, 0, 1, 0) + b"Exif" + b"Exif\x00")
    iinf = _box(b"iinf", struct.pack(">BBBBH", 0, 0, 0, 0, 1) + infe)
    # Compute exact file offset of exif_item inside mdat payload
    dummy_iloc = _box(b"iloc", struct.pack(">BBBBBBH", 0, 0, 0, 0, 0x44, 0x00, 1) + struct.pack(">HHHII", 1, 0, 1, 0, len(exif_item)))
    meta_len = len(_box(b"meta", b"\x00\x00\x00\x00" + iinf + dummy_iloc))
    exif_offset = len(ftyp) + meta_len + 8
    real_iloc = _box(b"iloc", struct.pack(">BBBBBBH", 0, 0, 0, 0, 0x44, 0x00, 1) + struct.pack(">HHHII", 1, 0, 1, exif_offset, len(exif_item)))
    meta = _box(b"meta", b"\x00\x00\x00\x00" + iinf + real_iloc)
    mdat = _box(b"mdat", exif_item)
    return ftyp + meta + mdat


def _build_mov(content_id: str | None, *, nested=False, fullbox=True, extended=False) -> bytes:
    ftyp = _box(b"ftyp", b"qt  \x00\x00\x00\x00qt  ")
    if content_id is None:
        return ftyp + _box(b"moov", _box(b"mvhd", b"\x00" * 16))
    key_name = b"com.apple.quicktime.content.identifier"
    key_entry = struct.pack(">I4s", 8 + len(key_name), b"mdta") + key_name
    keys = _box(b"keys", struct.pack(">II", 0, 1) + key_entry)
    data_box = _box(b"data", struct.pack(">II", 1, 0) + content_id.encode("utf-8"))
    ilst = _box(b"ilst", _box(struct.pack(">I", 1), data_box))
    meta = _box(b"meta", (b"\x00" * 4 if fullbox else b"") + keys + ilst)
    payload = _box(b"udta", meta) if nested else meta
    moov = struct.pack(">I4sQ", 1, b"moov", len(payload) + 16) + payload if extended else _box(b"moov", payload)
    return ftyp + moov + _box(b"mdat", b"\x00" * 128)


class LivePhotoTests(unittest.TestCase):
    def test_mixed_endian_makernote_heic_offset_and_nested_mov(self):
        cid = "12345678-ABCD-EF01-2345-6789ABCDEF01"
        samples = {
            "little.jpeg": _build_jpeg(cid, maker_endian="<"),
            "offset.heic": _build_heic(cid, prefix=b"Exif\x00\x00"),
            "nested.mov": _build_mov(cid, nested=True),
            "quicktime.mov": _build_mov(cid, nested=True, fullbox=False, extended=True),
        }
        with _workspace() as root:
            for name, data in samples.items():
                with self.subTest(name=name):
                    path = root / name
                    path.write_bytes(data)
                    self.assertEqual(read_content_identifier(path, use_exiftool=False), (cid, "stdlib"))

    def test_edited_stems_are_only_hints(self):
        with _workspace() as root:
            (root / "IMG_E1234.JPG").write_bytes(_build_jpeg(None))
            (root / "img_1234.MOV").write_bytes(_build_mov(None))
            (root / "IMG_E5678.JPG").write_bytes(_build_jpeg("STILL-ID"))
            (root / "IMG_5678.MOV").write_bytes(_build_mov("VIDEO-ID"))
            result = scan_library(root, use_exiftool=False)
            self.assertEqual(result["confirmed_pairs"], [])
            self.assertEqual([p["stem"] for p in result["possible_pairs"]], ["img_1234"])
            self.assertEqual(result["conflicts"][0]["reason"], "mismatched_content_id_same_stem")

    def test_malformed_boxes_and_offsets_fail_closed(self):
        heic = _build_heic("VALID-ID", prefix=b"Exif\x00\x00")
        samples = {
            "short.mov": struct.pack(">I4s", 1, b"moov") + b"\xff" * 7,
            "huge.mov": struct.pack(">I4sQ", 1, b"moov", 2**64 - 1),
            "small.mov": struct.pack(">I4s", 4, b"moov"),
            "nested.mov": _box(b"moov", _box(b"udta", struct.pack(">I4s", 500, b"meta"))),
            "keys.mov": _box(b"moov", _box(b"meta", _box(b"keys", b"\x00" * 4 + b"\xff" * 8))),
            "truncated.heic": heic[:-1],
            "offset.heic": heic.replace(b"mdat\x00\x00\x00\x06", b"mdat\xff\xff\xff\xff"),
            "iloc.heic": heic.replace(b"iloc" + bytes(4) + b"\x44", b"iloc" + bytes(4) + b"\x00"),
            "truncated.jpg": _build_jpeg("VALID-ID")[:-4],
        }
        with _workspace() as root:
            for name, data in samples.items():
                with self.subTest(name=name):
                    path = root / name
                    path.write_bytes(data)
                    self.assertEqual(read_content_identifier(path, use_exiftool=False), (None, "none"))

    def test_large_mdat_is_skipped_and_oversized_moov_is_rejected(self):
        size = 128 * 1024 * 1024
        with _workspace() as root:
            path = root / "large.mov"
            for kind, expected in [(b"mdat", "VALID-ID"), (b"moov", None)]:
                with path.open("wb") as stream:
                    stream.write(struct.pack(">I4s", size, kind))
                    stream.seek(size)
                    stream.write(_build_mov("VALID-ID"))
                self.assertEqual(read_content_identifier(path, use_exiftool=False)[0], expected)

    def test_pure_stdlib_reads_jpeg_heic_and_mov_identifiers(self):
        cid = "12345678-ABCD-EF01-2345-6789ABCDEF01"
        with _workspace() as root:
            jpg = root / "IMG_0001.JPG"
            heic = root / "IMG_0002.HEIC"
            mov = root / "clip.MOV"
            jpg.write_bytes(_build_jpeg(cid))
            heic.write_bytes(_build_heic(cid))
            mov.write_bytes(_build_mov(cid.lower()))
            self.assertEqual(read_content_identifier(jpg, use_exiftool=False), (cid, "stdlib"))
            self.assertEqual(read_content_identifier(heic, use_exiftool=False), (cid, "stdlib"))
            self.assertEqual(read_content_identifier(mov, use_exiftool=False), (cid, "stdlib"))

    def test_classifies_renamed_pair_orphans_conflicts_possible_and_regular(self):
        with _workspace() as root:
            (root / "sub").mkdir()
            # 1. Renamed & moved confirmed pair
            (root / "vacation_cover.HEIC").write_bytes(_build_heic("AAAA1111-0000-0000-0000-000000000001"))
            (root / "sub" / "random_video_name.MOV").write_bytes(_build_mov("AAAA1111-0000-0000-0000-000000000001"))
            # 2. Regular photo (NO ContentIdentifier) must NOT be flagged as orphan
            (root / "DSC_0100.JPG").write_bytes(_build_jpeg(None))
            # 3. Orphan Live Photo MOV & orphan Live Photo still
            (root / "lost_still.MOV").write_bytes(_build_mov("BBBB2222-0000-0000-0000-000000000002"))
            (root / "lost_mov.JPG").write_bytes(_build_jpeg("CCCC3333-0000-0000-0000-000000000003"))
            # 4. Duplicate ContentIdentifier conflict
            (root / "dup1.JPG").write_bytes(_build_jpeg("DDDD4444-0000-0000-0000-000000000004"))
            (root / "dup2.JPG").write_bytes(_build_jpeg("DDDD4444-0000-0000-0000-000000000004"))
            (root / "dup.MOV").write_bytes(_build_mov("DDDD4444-0000-0000-0000-000000000004"))
            # 5. Mismatched ContentIdentifier on same stem
            (root / "IMG_5555.JPG").write_bytes(_build_jpeg("EEEE5555-0000-0000-0000-000000000005"))
            (root / "IMG_5555.MOV").write_bytes(_build_mov("FFFF6666-0000-0000-0000-000000000006"))
            # 6. Possible pair (same stem, missing ContentIdentifier)
            (root / "IMG_7777.JPG").write_bytes(_build_jpeg(None))
            (root / "IMG_7777.MOV").write_bytes(_build_mov(None))

            res = scan_library(root, use_exiftool=False)
            self.assertEqual(
                res["summary"],
                {
                    "total_files": 12,
                    "confirmed_pairs": 1,
                    "possible_pairs": 1,
                    "conflicts": 2,
                    "orphan_motion": 1,
                    "orphan_still": 1,
                    "regular_media": 1,
                },
            )
            self.assertTrue(res["confirmed_pairs"][0]["renamed"])
            csv_text = csv_manifest(res)
            self.assertIn("confirmed_pair", csv_text)
            self.assertIn("orphan_motion", csv_text)
            html = html_report(dict(res, directory="<script>alert(1)</script>"))
            self.assertIn("default-src 'none'", html)
            self.assertNotIn("<script>", html)
            self.assertIn("&lt;script&gt;", html)

    def test_cli_exit_codes_and_overwrite_guard(self):
        with _workspace() as root:
            (root / "IMG_0001.JPG").write_bytes(_build_jpeg("11111111-1111-1111-1111-111111111111"))
            (root / "IMG_0001.MOV").write_bytes(_build_mov("11111111-1111-1111-1111-111111111111"))
            out_json = StringIO()
            with patch("sys.stdout", out_json):
                code = main(["scan", str(root), "--no-exiftool", "--json"])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out_json.getvalue())["summary"]["confirmed_pairs"], 1)

            rep = root / "out.html"
            with patch("sys.stdout", StringIO()):
                main(["scan", str(root), "--no-exiftool", "--report", str(rep)])
            self.assertTrue(rep.exists())
            with patch("sys.stderr", StringIO()):
                self.assertEqual(main(["scan", str(root), "--report", str(rep)]), 2)


class CopyPairedTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = stack.enter_context(_workspace())
        self.src = self.root / "library"
        self.dest = self.root / "export"
        self.src.mkdir()
        (self.src / "sub").mkdir()
        self.still = self.src / "IMG_0001.heic"
        self.video = self.src / "sub" / "moved.mov"
        self.still.write_bytes(_build_heic("PAIR-1"))
        self.video.write_bytes(_build_mov("PAIR-1", nested=True))

    def run_copy(self, *flags, dest=None, expected=0):
        argv = ["copy-paired", str(self.src), "--out-dir", str(dest or self.dest),
                "--no-exiftool", "--json", *flags]
        with patch("sys.stdout", StringIO()) as stdout:
            self.assertEqual(main(argv), expected, stdout.getvalue())
        return json.loads(stdout.getvalue())

    def test_dry_run_and_apply_only_confirmed_pairs(self):
        (self.src / "IMG_E1234.JPG").write_bytes(_build_jpeg(None))
        (self.src / "IMG_1234.MOV").write_bytes(_build_mov(None))
        (self.src / "orphan.mov").write_bytes(_build_mov("LOST-ID"))
        (self.src / "ordinary.jpg").write_bytes(_build_jpeg(None))
        (self.src / "dup1.jpg").write_bytes(_build_jpeg("DUP-ID"))
        (self.src / "dup2.jpg").write_bytes(_build_jpeg("DUP-ID"))
        (self.src / "dup.mov").write_bytes(_build_mov("DUP-ID"))
        for path in (self.still, self.video):
            os.utime(path, (1600000000, 1600000000))

        def snapshot():
            return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.src.rglob("*") if p.is_file()}

        before = snapshot()
        plan = self.run_copy()
        self.assertTrue(plan["dry_run"])
        self.assertEqual(plan["summary"]["copied_pairs"], 0)
        self.assertEqual(len(plan["pairs"]), 1)
        self.assertFalse(self.dest.exists())
        result = self.run_copy("--apply")
        self.assertFalse(result["dry_run"])
        self.assertEqual(result["summary"]["copied_pairs"], 1)
        self.assertEqual({p.name for p in self.dest.iterdir()}, {"IMG_0001.HEIC", "IMG_0001.MOV"})
        for kind, source in [("still", self.still), ("video", self.video)]:
            filename = plan["pairs"][0]["out_" + kind]
            target = self.dest / filename
            self.assertEqual(target.read_bytes(), source.read_bytes())
            self.assertEqual(target.stat().st_mtime_ns, source.stat().st_mtime_ns)
            self.assertEqual(result["pairs"][0][kind + "_sha256"], hashlib.sha256(source.read_bytes()).hexdigest())
        self.assertEqual(snapshot(), before)

    def test_only_full_apply_flag_allows_writes(self):
        args = ["copy-paired", str(self.src), "--out-dir", str(self.dest), "--no-exiftool"]
        with patch("sys.stdout", StringIO()) as stdout:
            self.assertEqual(main(args), 0)
            self.assertIn("Dry run", stdout.getvalue())
            self.assertIn("sub/moved.mov -> IMG_0001.MOV", stdout.getvalue())
        with patch("sys.stderr", StringIO()), self.assertRaises(SystemExit) as caught:
            main([*args, "--app"])
        self.assertEqual(caught.exception.code, 2)
        self.assertFalse(self.dest.exists())

    def test_no_confirmed_pairs_creates_nothing(self):
        self.video.write_bytes(_build_mov(None))
        result = self.run_copy("--apply")
        self.assertEqual(result["pairs"], [])
        self.assertFalse(self.dest.exists())

    def test_collisions_reserve_the_whole_stem_across_folders_and_runs(self):
        self.dest.mkdir()
        existing = self.dest / "img_0001.mov"
        existing.write_bytes(b"keep")
        (self.src / "sub" / "IMG_0001.jpg").write_bytes(_build_jpeg("PAIR-2"))
        (self.src / "other.mp4").write_bytes(_build_mov("PAIR-2"))
        pairs = self.run_copy("--apply")["pairs"]
        self.assertEqual([(p["out_still"], p["out_video"]) for p in pairs], [
            ("IMG_0001_2.HEIC", "IMG_0001_2.MOV"), ("IMG_0001_3.JPG", "IMG_0001_3.MP4")
        ])
        self.assertEqual(self.run_copy("--apply")["pairs"][0]["out_video"], "IMG_0001_4.MOV")
        self.assertEqual(existing.read_bytes(), b"keep")
        self.assertEqual(len(list(self.dest.iterdir())), 9)

    def test_overlap_and_file_destinations_rejected(self):
        for path in (self.src, self.src / "new", self.root, self.src / "sub" / ".."):
            with self.subTest(path=path):
                self.assertIn("overlap", self.run_copy("--apply", dest=path, expected=2)["error"])
        self.assertFalse((self.src / "new").exists())
        self.dest.write_bytes(b"keep")
        self.assertIn("directory", self.run_copy(expected=2)["error"])
        self.assertEqual(self.dest.read_bytes(), b"keep")

    def test_hash_mismatch_leaves_no_partial_pair(self):
        real_copy = shutil.copy2

        def corrupt_video(source, target):
            real_copy(source, target)
            if source == self.video:
                target.write_bytes(b"corruption")

        with patch.object(shutil, "copy2", side_effect=corrupt_video):
            self.assertIn("SHA-256", self.run_copy("--apply", expected=2)["error"])
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_late_collision_does_not_overwrite_or_leave_half_a_pair(self):
        publish = copying._publish
        competitor = self.dest / "IMG_0001.MOV"

        def race(temp, target):
            if target == competitor:
                target.write_bytes(b"keep")
            publish(temp, target)

        with patch.object(copying, "_publish", side_effect=race):
            self.run_copy("--apply", expected=2)
        self.assertEqual(list(self.dest.iterdir()), [competitor])
        self.assertEqual(competitor.read_bytes(), b"keep")


class GuidanceAndAdapterTests(unittest.TestCase):
    def test_help_epilog_includes_copy_paste_examples(self):
        with patch("sys.stdout", StringIO()) as stdout, self.assertRaises(SystemExit) as caught:
            main(["--help"])
        self.assertEqual(caught.exception.code, 0)
        text = stdout.getvalue()
        for snippet in ("examples:", "scan ./Photos", "--report audit.html", "copy-paired ./Photos", "--apply", "--no-exiftool", "exit codes:"):
            self.assertIn(snippet, text)

    def test_missing_and_file_paths_give_actionable_errors(self):
        with _workspace() as root:
            missing = root / "does-not-exist"
            with patch("sys.stderr", StringIO()) as stderr:
                self.assertEqual(main(["scan", str(missing), "--no-exiftool"]), 2)
            self.assertIn("directory not found", stderr.getvalue())
            self.assertIn("quotes", stderr.getvalue())

            file_path = root / "photo.jpg"
            file_path.write_bytes(b"not-a-dir")
            with patch("sys.stderr", StringIO()) as stderr:
                self.assertEqual(main(["scan", str(file_path), "--no-exiftool"]), 2)
            self.assertIn("not a directory", stderr.getvalue())

            with patch("sys.stdout", StringIO()) as stdout, patch("sys.stderr", StringIO()) as stderr:
                self.assertEqual(main(["scan", str(missing), "--no-exiftool", "--json"]), 2)
            self.assertEqual(stderr.getvalue(), "")
            self.assertIn("directory not found", json.loads(stdout.getvalue())["error"])

    def test_exiftool_missing_notice_and_json_purity(self):
        with _workspace() as root:
            src = root / "library"
            src.mkdir()
            (src / "IMG_0001.JPG").write_bytes(_build_jpeg("PAIR-X"))
            (src / "IMG_0001.MOV").write_bytes(_build_mov("PAIR-X"))
            (src / "regular.JPG").write_bytes(_build_jpeg(None))
            dest = root / "paired"

            with patch("livephoto_pair_check.metadata.shutil.which", return_value=None):
                with patch("sys.stdout", StringIO()) as stdout:
                    self.assertEqual(main(["scan", str(src)]), 0)
                scan_text = stdout.getvalue()
                for snippet in (
                    "Still works without it",
                    "winget install -e --id OliverBetz.ExifTool",
                    "brew install exiftool",
                    "sudo apt install libimage-exiftool-perl",
                    "Next steps:",
                    "1 confirmed pair(s) ready to copy safely",
                    "1 file(s) without Live Photo IDs (not broken)",
                    "copy-paired",
                ):
                    self.assertIn(snippet, scan_text)

                with patch("sys.stdout", StringIO()) as stdout:
                    self.assertEqual(main(["scan", str(src), "--no-exiftool"]), 0)
                self.assertNotIn("winget install", stdout.getvalue())

                with patch("sys.stdout", StringIO()) as stdout, patch("sys.stderr", StringIO()) as stderr:
                    self.assertEqual(main(["scan", str(src), "--json"]), 0)
                self.assertEqual(stderr.getvalue(), "")
                self.assertEqual(json.loads(stdout.getvalue())["summary"]["confirmed_pairs"], 1)

                with patch("sys.stdout", StringIO()) as stdout:
                    self.assertEqual(main(["copy-paired", str(src), "--out-dir", str(dest)]), 0)
                copy_text = stdout.getvalue()
                self.assertIn("Skipped (not confirmed): 1 regular file(s)", copy_text)
                self.assertIn("--apply", copy_text)
                self.assertIn("winget install -e --id OliverBetz.ExifTool", copy_text)

    def test_terminal_quotes_paths_with_spaces_and_skips_appledouble(self):
        import unicodedata

        with _workspace() as root:
            spaced = root / "My Photos"
            spaced.mkdir()
            nfd = unicodedata.normalize("NFD", "caf\u00e9")
            nfc = unicodedata.normalize("NFC", "caf\u00e9")
            (spaced / f"{nfd}.JPG").write_bytes(_build_jpeg("CAFE-1"))
            (spaced / f"{nfc.upper()}.MOV").write_bytes(_build_mov("CAFE-1"))
            (spaced / "._IMG_0001.JPG").write_bytes(_build_jpeg("APPLEDOUBLE-IGNORE"))
            with patch("sys.stdout", StringIO()) as stdout:
                self.assertEqual(main(["scan", str(spaced), "--no-exiftool"]), 0)
            text = stdout.getvalue()
            self.assertIn("2 media file(s)", text)
            expected_quoted = f'"{spaced}"' if os.name == "nt" else f"'{spaced}'"
            self.assertIn(expected_quoted, text)
            self.assertIn("--out-dir <separate-folder> --no-exiftool", text)

            empty = root / "empty"
            empty.mkdir()
            with patch("sys.stdout", StringIO()) as stdout:
                self.assertEqual(main(["scan", str(empty), "--no-exiftool"]), 0)
            self.assertIn("0 confirmed pair(s) found", stdout.getvalue())
            self.assertNotIn("--out-dir", stdout.getvalue())

    def test_unix_hardlink_error_gives_exfat_guidance(self):
        import errno

        with _workspace() as root:
            staged = root / "tmp"
            target = root / "out.mov"
            staged.write_bytes(b"data")
            with patch.object(copying.os, "name", "posix"), patch.object(
                copying.os, "link", side_effect=OSError(errno.EOPNOTSUPP, "unsupported")
            ):
                with self.assertRaises(OSError) as caught:
                    copying._publish(staged, target)
            msg = str(caught.exception)
            self.assertIn("hard links", msg)
            self.assertIn("APFS/ext4", msg)
            self.assertIn("exFAT/FAT32/SMB", msg)

    def test_exiftool_fallback_preserves_utf8_and_separator_args(self):
        from types import SimpleNamespace
        from livephoto_pair_check import metadata

        with _workspace() as root:
            sample = root / "photo.jpg"
            sample.write_bytes(b"no-exif")
            fake_run = SimpleNamespace(returncode=0, stdout=json.dumps([{"ContentIdentifier": "abc-123"}]))
            with patch.object(metadata, "find_exiftool", return_value="/usr/bin/exiftool"), patch.object(
                metadata.subprocess, "run", return_value=fake_run
            ) as mock_run:
                self.assertEqual(metadata.read_content_identifier(sample, use_exiftool=True), ("ABC-123", "exiftool"))
            self.assertEqual(
                mock_run.call_args.args[0],
                [
                    "/usr/bin/exiftool",
                    "-charset",
                    "filename=UTF8",
                    "-j",
                    "-ContentIdentifier",
                    "-MediaGroupUUID",
                    "--",
                    str(sample),
                ],
            )

    def test_csv_file_has_no_double_crlf_on_windows(self):
        with _workspace() as root:
            (root / "IMG_0001.JPG").write_bytes(_build_jpeg("CSV-1"))
            (root / "IMG_0001.MOV").write_bytes(_build_mov("CSV-1"))
            csv_path = root / "pairs.csv"
            with patch("sys.stdout", StringIO()):
                self.assertEqual(main(["scan", str(root), "--no-exiftool", "--csv", str(csv_path)]), 0)
            self.assertNotIn(b"\r\r\n", csv_path.read_bytes())


if __name__ == "__main__":
    unittest.main()
