"""Plan flat exports and publish only verified Live Photo pairs."""

from __future__ import annotations

from contextlib import ExitStack
import errno
import hashlib
import os
from pathlib import Path
import shutil
import stat
import tempfile

from .scanner import name_key, scan_library


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _remove_copy(path: Path, identity: os.stat_result) -> None:
    try:
        if not os.path.samestat(identity, path.lstat()):
            return
    except FileNotFoundError:
        return
    try:
        path.unlink()
    except PermissionError:
        # Windows copy2 also copies the read-only attribute.
        if os.name != "nt" or path.is_symlink():
            raise
        path.chmod(stat.S_IWRITE)
        path.unlink()


def _publish(staged: Path, target: Path) -> None:
    # Neither operation replaces a target that appeared after planning.
    if os.name == "nt":
        staged.rename(target)
    else:
        try:
            os.link(staged, target)
        except OSError as exc:
            if exc.errno in (errno.EOPNOTSUPP, errno.ENOTSUP, errno.EPERM, errno.EXDEV):
                raise OSError(
                    exc.errno,
                    f"Destination filesystem does not support hard links ({target.parent}). "
                    "Use a local POSIX volume (APFS/ext4) first, then move the finished folder to exFAT/FAT32/SMB.",
                ) from exc
            raise


def _copy_pair(root: Path, dest: Path, pair: dict) -> None:
    with ExitStack() as cleanup:
        staged = []
        for kind in ("still", "video"):
            source = root / pair[kind]
            target = dest / pair["out_" + kind]
            if not source.resolve(strict=True).is_relative_to(root) or dest.resolve(strict=True) != dest:
                raise ValueError(f"source or destination changed during export: {source}")
            fd, name = tempfile.mkstemp(dir=dest, prefix=".livephoto-")
            os.close(fd)
            temp = Path(name)
            cleanup.callback(_remove_copy, temp, temp.stat())
            shutil.copy2(source, temp)
            digest = _sha256(source)
            if _sha256(temp) != digest:
                raise OSError(f"SHA-256 mismatch for {source}")
            pair[kind + "_sha256"] = digest
            staged.append((temp, target))

        # If the second name is taken, roll back only our own first file.
        if dest.resolve(strict=True) != dest:
            raise ValueError(f"destination changed during export: {dest}")
        (still, still_target), (video, video_target) = staged
        identity = still.stat()
        _publish(still, still_target)
        try:
            _publish(video, video_target)
        except BaseException:
            _remove_copy(still_target, identity)
            raise


def copy_paired(root: Path, dest: Path, *, apply: bool = False, use_exiftool: bool = True) -> dict:
    root, dest = root.resolve(), dest.resolve()
    if dest.is_relative_to(root) or root.is_relative_to(dest):
        raise ValueError(
            f"source and destination directories must not overlap (choose a separate folder outside {root})"
        )
    if dest.exists() and not dest.is_dir():
        raise ValueError(f"destination is not a directory (pass a folder path, not a file): {dest}")

    scan = scan_library(root, use_exiftool=use_exiftool)
    taken = {name_key(entry.stem) for entry in dest.iterdir()} if dest.exists() else set()
    pairs = scan["confirmed_pairs"]
    next_number: dict[str, int] = {}
    for pair in pairs:
        still, video = Path(pair["still"]), Path(pair["video"])
        for path in (still, video):
            if not (root / path).resolve(strict=True).is_relative_to(root):
                raise ValueError(f"source points outside the library: {path}")
        base = still.stem
        key = name_key(base)
        stem = base
        number = next_number.get(key, 2)
        while name_key(stem) in taken:
            stem = f"{base}_{number}"
            number += 1
        next_number[key] = number
        taken.add(name_key(stem))
        pair["out_still"] = stem + still.suffix.upper()
        pair["out_video"] = stem + video.suffix.upper()

    if apply and pairs:
        if dest.resolve() != dest:
            raise ValueError(f"destination changed during scan: {dest}")
        dest.mkdir(parents=True, exist_ok=True)
        for pair in pairs:
            _copy_pair(root, dest, pair)

    return {
        "dry_run": not apply,
        "directory": str(root),
        "out_dir": str(dest),
        "summary": {**scan["summary"], "copied_pairs": len(pairs) if apply else 0},
        "pairs": pairs,
    }
