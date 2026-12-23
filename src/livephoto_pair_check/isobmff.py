"""Pure stdlib ISO BMFF / QuickTime container readers for HEIC and MOV/MP4."""

from __future__ import annotations

from pathlib import Path
import struct

from .exif import MAX_EXIF_BYTES, MAX_ID_BYTES, clean_id, extract_from_tiff

APPLE_CONTENT_ID_KEY = b"com.apple.quicktime.content.identifier"
MAX_EXIF_ITEMS = 4096
MAX_MOV_MOOV_BYTES = 64 * 1024 * 1024


def iter_boxes(buf: bytes, start: int = 0, end: int | None = None):
    """Yield (box_type, payload_start, payload_end) for well-formed BMFF boxes."""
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
    for btype, bstart, bend in iter_boxes(buf, pos, end):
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
            if len(exif_ids) > MAX_EXIF_ITEMS:
                return set()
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
    if version > 2 or not length_size or max(offset_size, length_size, base_offset_size, index_size) > 8:
        return []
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
    total_bytes = 0
    try:
        for _ in range(item_count):
            item_id = read_int(4 if version == 2 else 2)
            method = read_int(2) if version in (1, 2) else 0
            reference = read_int(2)
            base_offset = read_int(base_offset_size)
            extent_count = read_int(2)
            extent_bytes = extent_count * (index_size + offset_size + length_size)
            if pos + extent_bytes > end:
                return []
            if item_id not in wanted_ids or method or reference:
                pos += extent_bytes
                continue
            for _ in range(extent_count):
                if index_size:
                    read_int(index_size)
                ext_offset = read_int(offset_size)
                ext_len = read_int(length_size)
                if ext_len > 0:
                    total_bytes += ext_len
                    if len(ranges) >= MAX_EXIF_ITEMS or total_bytes > MAX_EXIF_BYTES:
                        return []
                    ranges.append((base_offset + ext_offset, base_offset + ext_offset + ext_len))
    except ValueError:
        return []
    return ranges


def read_heic_content_id(data: bytes) -> str | None:
    """Locate Exif items inside HEIC/HEIF meta boxes and extract ContentIdentifier."""
    for btype, start, end in iter_boxes(data):
        if btype != b"meta" or start + 4 > end:
            continue
        exif_ids: set[int] = set()
        iloc_span: tuple[int, int] | None = None
        for ctype, cstart, cend in iter_boxes(data, start + 4, end):
            if ctype == b"iinf":
                exif_ids = _parse_iinf_exif_ids(data, cstart, cend)
            elif ctype == b"iloc":
                iloc_span = (cstart, cend)
        if exif_ids and iloc_span:
            for rstart, rend in _parse_iloc_ranges(data, iloc_span[0], iloc_span[1], exif_ids):
                if rend > len(data) or rend - rstart < 12:
                    continue
                # HEIF Exif item starts with 4-byte offset to TIFF header.
                tiff_start = rstart + 4 + struct.unpack_from(">I", data, rstart)[0]
                if tiff_start + 8 <= rend:
                    cid = extract_from_tiff(data[tiff_start:rend])
                    if cid:
                        return cid
    return None


def _parse_qt_meta_content_id(data: bytes, start: int, end: int) -> str | None:
    # QuickTime meta may or may not have a 4-byte FullBox version/flags prefix.
    children_start = start + 4 if data[start : start + 4] == b"\x00" * 4 else start
    target_idx: int | None = None
    ilst_span: tuple[int, int] | None = None
    for btype, bstart, bend in iter_boxes(data, children_start, end):
        if btype == b"keys" and bstart + 8 <= bend:
            count = struct.unpack_from(">I", data, bstart + 4)[0]
            pos = bstart + 8
            for idx in range(1, count + 1):
                if pos + 8 > bend:
                    break
                ksize = struct.unpack_from(">I", data, pos)[0]
                if ksize < 8 or pos + ksize > bend:
                    break
                if ksize == 8 + len(APPLE_CONTENT_ID_KEY) and data.startswith(APPLE_CONTENT_ID_KEY, pos + 8):
                    target_idx = idx
                pos += ksize
        elif btype == b"ilst":
            ilst_span = (bstart, bend)
    if target_idx is None or ilst_span is None:
        return None
    wanted_tag = struct.pack(">I", target_idx)
    for btype, bstart, bend in iter_boxes(data, ilst_span[0], ilst_span[1]):
        if btype != wanted_tag:
            continue
        for ctype, cstart, cend in iter_boxes(data, bstart, bend):
            if ctype == b"data" and 0 < cend - cstart - 8 <= MAX_ID_BYTES:
                return clean_id(data[cstart + 8 : cend])
    return None


def read_mov_content_id(data: bytes) -> str | None:
    """Extract Apple ContentIdentifier from a QuickTime moov box buffer."""
    for btype, start, end in iter_boxes(data):
        if btype != b"moov":
            continue
        for ctype, cstart, cend in iter_boxes(data, start, end):
            if ctype == b"meta":
                cid = _parse_qt_meta_content_id(data, cstart, cend)
                if cid:
                    return cid
            elif ctype == b"udta":
                for utype, ustart, uend in iter_boxes(data, cstart, cend):
                    if utype == b"meta":
                        cid = _parse_qt_meta_content_id(data, ustart, uend)
                        if cid:
                            return cid
    return None


def read_mov_moov_from_file(path: Path) -> str | None:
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
                    if payload_size > MAX_MOV_MOOV_BYTES:
                        return None
                    # Keep the original header, including a possible 64-bit size.
                    fh.seek(pos)
                    return read_mov_content_id(fh.read(size))
                pos += size
    except OSError:
        return None
    return None
