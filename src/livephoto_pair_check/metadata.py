"""ContentIdentifier dispatch and optional ExifTool fallback adapter."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

from .exif import clean_id, read_jpeg_content_id
from .isobmff import read_heic_content_id, read_mov_moov_from_file

STILL_EXTENSIONS = {".heic", ".heif", ".jpg", ".jpeg"}
VIDEO_EXTENSIONS = {".mov", ".mp4"}
MAX_STILL_BYTES = 128 * 1024 * 1024

EXIFTOOL_INSTALL_COMMANDS = (
    ("Windows", "winget install -e --id OliverBetz.ExifTool"),
    ("macOS", "brew install exiftool"),
    ("Linux", "sudo apt install libimage-exiftool-perl"),
)


def find_exiftool() -> str | None:
    """Return the path to exiftool on PATH, or None if unavailable."""
    return shutil.which("exiftool")


def exiftool_missing_notice() -> str:
    """Explain what works without ExifTool and how to install it on each OS."""
    lines = [
        "Note: ExifTool was not found on PATH (optional).",
        "  Still works without it: pure Python reads standard JPEG, HEIC/HEIF, MOV, and MP4 ContentIdentifier tags.",
        "  Install ExifTool only if you want fallback reading for unusual or non-standard files:",
    ]
    for platform, cmd in EXIFTOOL_INSTALL_COMMANDS:
        lines.append(f"    {platform:<7}: {cmd}")
    lines.append("  Pass --no-exiftool to silence this note.")
    return "\n".join(lines)


def _exiftool_fallback(path: Path) -> str | None:
    exe = find_exiftool()
    if not exe:
        return None
    try:
        res = subprocess.run(
            [exe, "-charset", "filename=UTF8", "-j", "-ContentIdentifier", "-MediaGroupUUID", "--", str(path)],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
        )
        if res.returncode != 0:
            return None
        rows = json.loads(res.stdout)
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            row = rows[0]
            return clean_id(row.get("ContentIdentifier") or row.get("MediaGroupUUID"))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return None


def read_content_identifier(path: Path, *, use_exiftool: bool = True) -> tuple[str | None, str]:
    """Return (content_id, source) using pure stdlib parsers first, optional exiftool fallback."""
    ext = path.suffix.lower()
    cid: str | None = None
    if ext in VIDEO_EXTENSIONS:
        cid = read_mov_moov_from_file(path)
    else:
        try:
            size = path.stat().st_size
            if size > MAX_STILL_BYTES:
                return (None, "too_large")
            with path.open("rb") as fh:
                data = fh.read(size)
        except OSError:
            return None, "unreadable"
        if ext in {".jpg", ".jpeg"}:
            cid = read_jpeg_content_id(data)
        elif ext in {".heic", ".heif"}:
            cid = read_heic_content_id(data)
    if cid:
        return cid, "stdlib"
    if use_exiftool:
        cid = _exiftool_fallback(path)
        if cid:
            return cid, "exiftool"
    return None, "none"
