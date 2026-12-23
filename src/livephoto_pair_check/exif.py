"""Pure stdlib Exif/TIFF/Apple MakerNote readers for Live Photo stills."""

from __future__ import annotations

import struct

EXIF_IFD_TAG = 0x8769
MAKER_NOTE_TAG = 0x927C
APPLE_CONTENT_ID_TAG = 0x0011  # MakerApple tag 17
MAX_EXIF_BYTES = 8 * 1024 * 1024
MAX_ID_BYTES = 512


def clean_id(value: str | bytes | None) -> str | None:
    """Normalize a ContentIdentifier / MediaGroupUUID string or UTF-8 bytes."""
    if value is None:
        return None
    if isinstance(value, bytes):
        try:
            text = value.decode("utf-8")
        except UnicodeDecodeError:
            return None
    elif isinstance(value, str):
        text = value
    else:
        return None
    text = text.strip().strip("\x00").strip()
    if not text or len(text) > 128:
        return None
    return text.upper()


def _parse_apple_makernote(buf: bytes) -> str | None:
    """Parse Apple iOS MakerNote (offsets relative to start of MakerNote buffer)."""
    if not buf.startswith(b"Apple iOS\x00") or len(buf) < 16:
        return None
    # Layout: b"Apple iOS\x00" (10B) + version (2B) + b"MM"|b"II" (2B) + count (2B) + entries...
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
        if tag == APPLE_CONTENT_ID_TAG and field_type == 2 and 0 < num_vals <= MAX_ID_BYTES:
            if num_vals <= 4:
                val_bytes = buf[pos + idx * 12 + 8 : pos + idx * 12 + 8 + num_vals]
                return clean_id(val_bytes)
            if raw_val + num_vals <= len(buf):
                return clean_id(buf[raw_val : raw_val + num_vals])
    return None


def _read_tiff_tag(tiff: bytes, offset: int, endian: str, wanted: int) -> bytes | None:
    # Never materialize unrelated IFD values; many tags can reference the same large payload.
    if offset + 2 > len(tiff):
        return None
    count = struct.unpack_from(endian + "H", tiff, offset)[0]
    pos = offset + 2
    if pos + count * 12 > len(tiff):
        return None
    for idx in range(count):
        entry_off = pos + idx * 12
        tag, field_type, num_vals, raw_val = struct.unpack_from(endian + "HHII", tiff, entry_off)
        if tag != wanted:
            continue
        if tag == EXIF_IFD_TAG and field_type == 4 and num_vals == 1:
            return tiff[entry_off + 8 : entry_off + 12]
        if tag == MAKER_NOTE_TAG and field_type in (1, 7) and 16 <= num_vals <= MAX_EXIF_BYTES:
            if raw_val + num_vals <= len(tiff):
                return tiff[raw_val : raw_val + num_vals]
    return None


def extract_from_tiff(tiff: bytes) -> str | None:
    """Extract Apple Live Photo ContentIdentifier from a raw TIFF structure."""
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
    exif_entry = _read_tiff_tag(tiff, ifd0_offset, endian, EXIF_IFD_TAG)
    if exif_entry:
        exif_off = struct.unpack(endian + "I", exif_entry)[0]
        maker = _read_tiff_tag(tiff, exif_off, endian, MAKER_NOTE_TAG)
        if maker:
            cid = _parse_apple_makernote(maker)
            if cid:
                return cid
    # Also support direct MakerNote in IFD0 if present.
    direct = _read_tiff_tag(tiff, ifd0_offset, endian, MAKER_NOTE_TAG)
    if direct:
        return _parse_apple_makernote(direct)
    return None


def read_jpeg_content_id(data: bytes) -> str | None:
    """Scan JPEG APP1 Exif segments for an Apple Live Photo ContentIdentifier."""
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
            cid = extract_from_tiff(payload[6:])
            if cid:
                return cid
        pos += seg_len
    return None
