"""Conservative Live Photo pairing audit across folders (100% read-only)."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
import re
import unicodedata

from .metadata import STILL_EXTENSIONS, VIDEO_EXTENSIONS, read_content_identifier

EDITED_STEM = re.compile(r"^(IMG_)E(\d+)$", re.I)


def name_key(text: str) -> str:
    """Normalize macOS NFD and Windows/Linux NFC filenames identically."""
    return unicodedata.normalize("NFC", text).casefold()


@dataclass(frozen=True)
class MediaItem:
    rel_path: str
    kind: str  # "still" | "video"
    size_bytes: int
    content_id: str | None
    id_source: str
    folder_key: str
    stem_key: str


def _canonical_stem(stem: str) -> str:
    # Treat IMG_E1234 (iOS edited variant) alongside IMG_1234 when checking filename-based possible matches.
    m = EDITED_STEM.match(stem)
    if m:
        return name_key(m.group(1) + m.group(2))
    return name_key(stem)


def scan_library(root: Path, *, use_exiftool: bool = True, recursive: bool = True) -> dict:
    root = Path(root).resolve()
    if not root.exists():
        raise ValueError(
            f"directory not found: {root} "
            "(check the path, wrap paths with spaces in quotes, and verify the drive is connected)"
        )
    if not root.is_dir():
        raise ValueError(f"not a directory (pass a folder path, not a file): {root}")

    items: list[MediaItem] = []
    iterator = root.rglob("*") if recursive else root.iterdir()
    for path in sorted(iterator, key=lambda p: name_key(p.as_posix())):
        if not path.is_file() or path.name.startswith("._"):
            continue
        ext = path.suffix.lower()
        if ext in STILL_EXTENSIONS:
            kind = "still"
        elif ext in VIDEO_EXTENSIONS:
            kind = "video"
        else:
            continue
        rel = path.relative_to(root).as_posix()
        cid, source = read_content_identifier(path, use_exiftool=use_exiftool)
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        items.append(
            MediaItem(
                rel_path=rel,
                kind=kind,
                size_bytes=size,
                content_id=cid,
                id_source=source,
                folder_key=name_key(path.parent.relative_to(root).as_posix()),
                stem_key=_canonical_stem(path.stem),
            )
        )

    confirmed: list[dict] = []
    possible: list[dict] = []
    conflicts: list[dict] = []
    orphan_motion: list[dict] = []
    orphan_still: list[dict] = []
    regular_media: list[dict] = []

    matched_paths: set[str] = set()

    # 1. Group by authoritative ContentIdentifier UUID across the entire scanned library
    by_id: dict[str, dict[str, list[MediaItem]]] = defaultdict(lambda: {"still": [], "video": []})
    for item in items:
        if item.content_id:
            by_id[item.content_id][item.kind].append(item)

    for cid, groups in sorted(by_id.items()):
        stills, videos = groups["still"], groups["video"]
        if len(stills) == 1 and len(videos) == 1:
            s, v = stills[0], videos[0]
            confirmed.append(
                {
                    "status": "confirmed_pair",
                    "content_id": cid,
                    "still": s.rel_path,
                    "video": v.rel_path,
                    "renamed": name_key(Path(s.rel_path).stem) != name_key(Path(v.rel_path).stem)
                    or s.folder_key != v.folder_key,
                    "sources": [s.id_source, v.id_source],
                }
            )
            matched_paths.update((s.rel_path, v.rel_path))
        elif len(stills) > 1 or len(videos) > 1:
            conflicts.append(
                {
                    "status": "conflict",
                    "reason": "duplicate_content_id",
                    "content_id": cid,
                    "stills": [x.rel_path for x in stills],
                    "videos": [x.rel_path for x in videos],
                }
            )
            matched_paths.update(x.rel_path for x in stills + videos)

    # 2. Check unmatched items sharing (folder, stem) for mismatched IDs or possible pairs
    by_stem: dict[tuple[str, str], dict[str, list[MediaItem]]] = defaultdict(lambda: {"still": [], "video": []})
    for item in items:
        if item.rel_path not in matched_paths:
            by_stem[(item.folder_key, item.stem_key)][item.kind].append(item)

    for (folder_key, stem_key), groups in sorted(by_stem.items()):
        stills, videos = groups["still"], groups["video"]
        if not (stills and videos):
            continue
        still_ids = {s.content_id for s in stills if s.content_id}
        video_ids = {v.content_id for v in videos if v.content_id}
        if still_ids and video_ids and still_ids.isdisjoint(video_ids):
            conflicts.append(
                {
                    "status": "conflict",
                    "reason": "mismatched_content_id_same_stem",
                    "folder": folder_key,
                    "stem": stem_key,
                    "stills": [{"path": x.rel_path, "content_id": x.content_id} for x in stills],
                    "videos": [{"path": x.rel_path, "content_id": x.content_id} for x in videos],
                }
            )
            matched_paths.update(x.rel_path for x in stills + videos)
        else:
            possible.append(
                {
                    "status": "possible_pair",
                    "folder": folder_key,
                    "stem": stem_key,
                    "stills": [x.rel_path for x in stills],
                    "videos": [x.rel_path for x in videos],
                    "note": "Filename match without matching ContentIdentifier on both sides; review manually.",
                }
            )
            matched_paths.update(x.rel_path for x in stills + videos)

    # 3. Remaining unmatched items: only flag as orphan when proven Live Photo metadata is present
    for item in items:
        if item.rel_path in matched_paths:
            continue
        if item.content_id:
            target = orphan_motion if item.kind == "video" else orphan_still
            target.append(asdict(item))
        else:
            regular_media.append(asdict(item))

    return {
        "directory": str(root),
        "summary": {
            "total_files": len(items),
            "confirmed_pairs": len(confirmed),
            "possible_pairs": len(possible),
            "conflicts": len(conflicts),
            "orphan_motion": len(orphan_motion),
            "orphan_still": len(orphan_still),
            "regular_media": len(regular_media),
        },
        "confirmed_pairs": confirmed,
        "possible_pairs": possible,
        "conflicts": conflicts,
        "orphan_motion": orphan_motion,
        "orphan_still": orphan_still,
        "regular_media": regular_media,
    }
