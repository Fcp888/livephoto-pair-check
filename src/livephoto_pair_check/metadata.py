"""Zero-dependency binary readers for Apple Live Photo ContentIdentifier tags."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import struct
import subprocess

STILL_EXTENSIONS = {".heic", ".heif", ".jpg", ".jpeg"}
VIDEO_EXTENSIONS = {".mov", ".mp4"}
APPLE_CONTENT_ID_KEY = b"com.apple.quicktime.content.identifier"
EXIF_IFD_TAG = 0x8769
MAKER_NOTE_TAG = 0x927C
APPLE_CONTENT_ID_TAG = 0x0011  # MakerApple tag 17


def _clean_id(value: str | bytes | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, bytes):
        text = value.decode("utf-8", errors="ignore")
    else:
        text = value
    text = text.strip().strip("\x00").strip()
    if not text or len(text) > 128:
        return None
    return text.upper()


def _parse_apple_makernote(buf: bytes) -> str | None:
    """Parse Apple iOS MakerNote (offset-relative to start of MakerNote buffer)."""
    if not buf.startswith(b"Apple iOS\x00"):
        return None
    if len(buf) < 16:
        return None
    # Layout: b"Apple iOS\x00" (10B) + version (2B, e.g. \x00\x01) + b"MM"|b"II" (2B) + count (2B) + entries...
    bom = buf[12:14]
    if bom == b"MM":
        endian = ">"
    elif bom == b"II":
        endian = "<"
    else:
        return None
    count = struct.unpack_from(endian + "H", buf, 14)[0]
    pos = 16
    if pos + count * 12 > len(buf):
        return None
    for idx in range(count):
        tag, field_type, num_vals, raw_val = struct.unpack_from(endian + "HHII", buf, pos + idx * 12)
        if tag == APPLE_CONTENT_ID_TAG and field_type == 2 and num_vals > 0:
            if num_vals <= 4:
                val_bytes = buf[pos + idx * 12 + 8 : pos + idx * 12 + 8 + num_vals]
                return _clean_id(val_bytes)
            if raw_val + num_vals <= len(buf):
                return _clean_id(buf[raw_val : raw_val + num_vals])
    return None


def _read_tiff_ifd(tiff: bytes, offset: int, endian: str) -> dict[int, tuple[int, int, bytes]]:
    if offset + 2 > len(tiff):
        return {}
    count = struct.unpack_from(endian + "H", tiff, offset)[0]
    pos = offset + 2
    if pos + count * 12 > len(tiff):
        return {}
    out: dict[int, tuple[int, int, bytes]] = {}
    unit_sizes = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 7: 1}
    for idx in range(count):
        entry_off = pos + idx * 12
        tag, field_type, num_vals, raw_val = struct.unpack_from(endian + "HHII", tiff, entry_off)
        byte_len = unit_sizes.get(field_type, 1) * num_vals
        if byte_len <= 4:
            payload = tiff[entry_off + 8 : entry_off + 8 + byte_len]
        elif raw_val + byte_len <= len(tiff):
            payload = tiff[raw_val : raw_val + byte_len]
        else:
            payload = b""
        out[tag] = (field_type, num_vals, payload)
    return out


def _extract_from_tiff(tiff: bytes) -> str | None:
    if len(tiff) < 8:
        return None
    if tiff[:2] == b"II":
        endian = "<"
    elif tiff[:2] == b"MM":
        endian = ">"
    else:
        return None
    magic, ifd0_offset = struct.unpack_from(endian + "HI", tiff, 2)
    if magic != 42:
        return None
    ifd0 = _read_tiff_ifd(tiff, ifd0_offset, endian)
    exif_entry = ifd0.get(EXIF_IFD_TAG)
    if exif_entry and len(exif_entry[2]) >= 4:
        exif_off = struct.unpack_from(endian + "I", exif_entry[2], 0)[0]
        exif_ifd = _read_tiff_ifd(tiff, exif_off, endian)
        maker = exif_ifd.get(MAKER_NOTE_TAG)
        if maker and maker[2]:
            cid = _parse_apple_makernote(maker[2])
            if cid:
                return cid
    # Also support direct MakerNote in IFD0 if present
    direct = ifd0.get(MAKER_NOTE_TAG)
    if direct and direct[2]:
        return _parse_apple_makernote(direct[2])
    return None


def _read_jpeg_content_id(data: bytes) -> str | None:
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None
    pos = 2
    while pos < len(data):
        if data[pos] != 0xFF:
            break
        while pos < len(data) and data[pos] == 0xFF:
            pos += 1
        if pos >= len(data):
            break
        marker = data[pos]
        pos += 1
        if marker in (0xD9, 0xDA):
            break
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            continue
        if pos + 2 > len(data):
            break
        seg_len = struct.unpack_from(">H", data, pos)[0]
        if seg_len < 2 or pos + seg_len > len(data):
            break
        payload = data[pos + 2 : pos + seg_len]
        if marker == 0xE1 and payload.startswith(b"Exif\x00\x00"):
            cid = _extract_from_tiff(payload[6:])
            if cid:
                return cid
        pos += seg_len
    return None


def _iter_boxes(buf: bytes, start: int = 0, end: int | None = None):
    limit = len(buf) if end is None else min(end, len(buf))
    pos = start
    while pos + 8 <= limit:
        size, btype = struct.unpack_from(">I4s", buf, pos)
        header = 8
        if size == 1:
            if pos + 16 > limit:
                return
            size = struct.unpack_from(">Q", buf, pos + 8)[0]
            header = 16
        elif size == 0:
            size = limit - pos
        if size < header or pos + size > limit:
            return
        yield btype, pos + header, pos + size
        pos += size


def _parse_iinf_exif_ids(buf: bytes, start: int, end: int) -> set[int]:
    if start + 4 > end:
        return set()
    version = buf[start]
    pos = start + 4
    if version == 0:
        if pos + 2 > end:
            return set()
        count = struct.unpack_from(">H", buf, pos)[0]
        pos += 2
    else:
        if pos + 4 > end:
            return set()
        count = struct.unpack_from(">I", buf, pos)[0]
        pos += 4
    exif_ids: set[int] = set()
    seen = 0
    for btype, bstart, bend in _iter_boxes(buf, pos, end):
        if seen >= count:
            break
        seen += 1
        if btype != b"infe" or bstart + 4 > bend:
            continue
        infe_ver = buf[bstart]
        if infe_ver == 2 and bstart + 12 <= bend:
            item_id = struct.unpack_from(">H", buf, bstart + 4)[0]
            item_type = buf[bstart + 8 : bstart + 12]
        elif infe_ver >= 3 and bstart + 14 <= bend:
            item_id = struct.unpack_from(">I", buf, bstart + 4)[0]
            item_type = buf[bstart + 10 : bstart + 14]
        else:
            continue
        if item_type == b"Exif":
            exif_ids.add(item_id)
    return exif_ids


def _parse_iloc_ranges(buf: bytes, start: int, end: int, wanted_ids: set[int]) -> list[tuple[int, int]]:
    if start + 6 > end or not wanted_ids:
        return []
    version = buf[start]
    b1, b2 = buf[start + 4], buf[start + 5]
    offset_size = (b1 >> 4) & 0xF
    length_size = b1 & 0xF
    base_offset_size = (b2 >> 4) & 0xF
    index_size = (b2 & 0xF) if version in (1, 2) else 0
    pos = start + 6
    if version < 2:
        if pos + 2 > end:
            return []
        item_count = struct.unpack_from(">H", buf, pos)[0]
        pos += 2
    else:
        if pos + 4 > end:
            return []
        item_count = struct.unpack_from(">I", buf, pos)[0]
        pos += 4

    def read_int(n: int) -> int:
        nonlocal pos
        if n == 0:
            return 0
        if pos + n > end:
            raise ValueError("truncated iloc")
        val = int.from_bytes(buf[pos : pos + n], "big")
        pos += n
        return val

    ranges: list[tuple[int, int]] = []
    try:
        for _ in range(item_count):
            item_id = read_int(4 if version == 2 else 2)
            if version in (1, 2):
                pos += 2  # construction_method
            pos += 2  # data_reference_index
            base_offset = read_int(base_offset_size)
            extent_count = read_int(2)
            for _ in range(extent_count):
                if index_size:
                    read_int(index_size)
                ext_offset = read_int(offset_size)
                ext_len = read_int(length_size)
                if item_id in wanted_ids and ext_len > 0:
                    ranges.append((base_offset + ext_offset, base_offset + ext_offset + ext_len))
    except ValueError:
        return ranges
    return ranges


def _read_heic_content_id(data: bytes) -> str | None:
    for btype, start, end in _iter_boxes(data):
        if btype != b"meta" or start + 4 > end:
            continue
        exif_ids: set[int] = set()
        iloc_span: tuple[int, int] | None = None
        for ctype, cstart, cend in _iter_boxes(data, start + 4, end):
            if ctype == b"iinf":
                exif_ids = _parse_iinf_exif_ids(data, cstart, cend)
            elif ctype == b"iloc":
                iloc_span = (cstart, cend)
        if exif_ids and iloc_span:
            for rstart, rend in _parse_iloc_ranges(data, iloc_span[0], iloc_span[1], exif_ids):
                if rend > len(data) or rend - rstart < 12:
                    continue
                exif_block = data[rstart:rend]
                # HEIF Exif item starts with 4-byte offset to TIFF header.
                tiff_offset = struct.unpack_from(">I", exif_block, 0)[0]
                if 4 + tiff_offset + 8 <= len(exif_block):
                    cid = _extract_from_tiff(exif_block[4 + tiff_offset :])
                    if cid:
                        return cid
    return None


def _parse_qt_meta_content_id(data: bytes, start: int, end: int) -> str | None:
    # QuickTime meta may or may not have a 4-byte FullBox version/flags prefix.
    children_start = start
    if start + 12 <= end and data[start + 4 : start + 8] in (b"hdlr", b"keys", b"ilst"):
        children_start = start + 4
    elif start + 12 <= end and data[start + 8 : start + 12] in (b"hdlr", b"keys", b"ilst"):
        children_start = start + 4
    target_idx: int | None = None
    ilst_span: tuple[int, int] | None = None
    for btype, bstart, bend in _iter_boxes(data, children_start, end):
        if btype == b"keys" and bstart + 8 <= bend:
            count = struct.unpack_from(">I", data, bstart + 4)[0]
            pos = bstart + 8
            for idx in range(1, count + 1):
                if pos + 8 > bend:
                    break
                ksize = struct.unpack_from(">I", data, pos)[0]
                if ksize < 8 or pos + ksize > bend:
                    break
                key_name = data[pos + 8 : pos + ksize]
                if key_name == APPLE_CONTENT_ID_KEY:
                    target_idx = idx
                pos += ksize
        elif btype == b"ilst":
            ilst_span = (bstart, bend)
    if target_idx is None or ilst_span is None:
        return None
    wanted_tag = struct.pack(">I", target_idx)
    for btype, bstart, bend in _iter_boxes(data, ilst_span[0], ilst_span[1]):
        if btype != wanted_tag:
            continue
        for ctype, cstart, cend in _iter_boxes(data, bstart, bend):
            if ctype == b"data" and cstart + 8 < cend:
                return _clean_id(data[cstart + 8 : cend])
    return None


def _read_mov_content_id(data: bytes) -> str | None:
    for btype, start, end in _iter_boxes(data):
        if btype != b"moov":
            continue
        for ctype, cstart, cend in _iter_boxes(data, start, end):
            if ctype == b"meta":
                cid = _parse_qt_meta_content_id(data, cstart, cend)
                if cid:
                    return cid
            elif ctype == b"udta":
                for utype, ustart, uend in _iter_boxes(data, cstart, cend):
                    if utype == b"meta":
                        cid = _parse_qt_meta_content_id(data, ustart, uend)
                        if cid:
                            return cid
    return None


def _exiftool_fallback(path: Path) -> str | None:
    exe = shutil.which("exiftool")
    if not exe:
        return None
    try:
        res = subprocess.run(
            [exe, "-j", "-ContentIdentifier", "-MediaGroupUUID", str(path)],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if res.returncode != 0:
            return None
        rows = json.loads(res.stdout)
        if rows and isinstance(rows, list):
            row = rows[0]
            return _clean_id(row.get("ContentIdentifier") or row.get("MediaGroupUUID"))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


def _read_mov_moov_from_file(path: Path) -> str | None:
    """Stream top-level QuickTime boxes so giant non-Live-Photo videos never load mdat into RAM."""
    try:
        file_size = path.stat().st_size
        with path.open("rb") as fh:
            pos = 0
            while pos + 8 <= file_size:
                fh.seek(pos)
                hdr = fh.read(8)
                if len(hdr) < 8:
                    return None
                size, btype = struct.unpack(">I4s", hdr)
                header_len = 8
                if size == 1:
                    ext_hdr = fh.read(8)
                    if len(ext_hdr) < 8:
                        return None
                    size = struct.unpack(">Q", ext_hdr)[0]
                    header_len = 16
                elif size == 0:
                    size = file_size - pos
                if size < header_len or pos + size > file_size:
                    return None
                if btype == b"moov":
                    payload_size = size - header_len
                    if payload_size > 64 * 1024 * 1024:
                        return None
                    moov_bytes = fh.read(payload_size)
                    return _read_mov_content_id(struct.pack(">I4s", size if size < 2**32 else 0, b"moov") + moov_bytes)
                pos += size
    except OSError:
        return None
    return None


def read_content_identifier(path: Path, *, use_exiftool: bool = True) -> tuple[str | None, str]:
    """Return (content_id, source) using pure stdlib parsers first, optional exiftool fallback."""
    ext = path.suffix.lower()
    cid: str | None = None
    if ext in VIDEO_EXTENSIONS:
        cid = _read_mov_moov_from_file(path)
    else:
        try:
            if path.stat().st_size > 128 * 1024 * 1024:
                return (None, "too_large")
            data = path.read_bytes()
        except OSError:
            return None, "unreadable"
        if ext in {".jpg", ".jpeg"}:
            cid = _read_jpeg_content_id(data)
        elif ext in {".heic", ".heif"}:
            cid = _read_heic_content_id(data)
    if cid:
        return cid, "stdlib"
    if use_exiftool:
        cid = _exiftool_fallback(path)
        if cid:
            return cid, "exiftool"
    return None, "none"
