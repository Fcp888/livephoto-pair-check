from __future__ import annotations

from io import StringIO
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from livephoto_pair_check.cli import main
from livephoto_pair_check.metadata import read_content_identifier
from livephoto_pair_check.report import csv_manifest, html_report
from livephoto_pair_check.scanner import scan_library


def _box(btype: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), btype) + payload


def _build_apple_makernote(content_id: str) -> bytes:
    raw_id = content_id.encode("ascii") + b"\x00"
    header = b"Apple iOS\x00\x00\x01MM"
    # 1 IFD entry at offset 16 (12 bytes), string data starts at offset 28 relative to MakerNote start
    entry = struct.pack(">HHII", 0x0011, 2, len(raw_id), 28)
    return header + struct.pack(">H", 1) + entry + raw_id


def _build_tiff_with_makernote(content_id: str) -> bytes:
    mn = _build_apple_makernote(content_id)
    # Big-endian TIFF: header(8) + IFD0(2 + 12 + 4 = 18) -> ExifIFD at 26 (2 + 12 + 4 = 18) -> MN at 44
    ifd0 = struct.pack(">H", 1) + struct.pack(">HHII", 0x8769, 4, 1, 26) + struct.pack(">I", 0)
    exif_ifd = struct.pack(">H", 1) + struct.pack(">HHII", 0x927C, 7, len(mn), 44) + struct.pack(">I", 0)
    return b"MM" + struct.pack(">HI", 42, 8) + ifd0 + exif_ifd + mn


def _build_jpeg(content_id: str | None) -> bytes:
    body = b"\xff\xd8"
    if content_id is not None:
        exif_payload = b"Exif\x00\x00" + _build_tiff_with_makernote(content_id)
        body += b"\xff\xe1" + struct.pack(">H", 2 + len(exif_payload)) + exif_payload
    return body + b"\xff\xd9"


def _build_heic(content_id: str) -> bytes:
    ftyp = _box(b"ftyp", b"heic\x00\x00\x00\x00heic")
    exif_item = struct.pack(">I", 0) + _build_tiff_with_makernote(content_id)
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


def _build_mov(content_id: str | None) -> bytes:
    ftyp = _box(b"ftyp", b"qt  \x00\x00\x00\x00qt  ")
    if content_id is None:
        return ftyp + _box(b"moov", _box(b"mvhd", b"\x00" * 16))
    key_name = b"com.apple.quicktime.content.identifier"
    key_entry = struct.pack(">I4s", 8 + len(key_name), b"mdta") + key_name
    keys = _box(b"keys", struct.pack(">II", 0, 1) + key_entry)
    data_box = _box(b"data", struct.pack(">II", 1, 0) + content_id.encode("utf-8"))
    ilst = _box(b"ilst", _box(struct.pack(">I", 1), data_box))
    meta = _box(b"meta", b"\x00\x00\x00\x00" + keys + ilst)
    return ftyp + _box(b"moov", meta) + _box(b"mdat", b"\x00" * 128)


class LivePhotoTests(unittest.TestCase):
    def test_pure_stdlib_reads_jpeg_heic_and_mov_identifiers(self):
        cid = "12345678-ABCD-EF01-2345-6789ABCDEF01"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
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
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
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
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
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


if __name__ == "__main__":
    unittest.main()
