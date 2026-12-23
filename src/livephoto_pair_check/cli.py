"""CLI entrypoint for livephoto-pair-check."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from . import __version__
from .report import csv_manifest, html_report, terminal
from .scanner import scan_library


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="livephoto-pair-check",
        description="Read-only Apple Live Photo pairing integrity auditor (HEIC/JPEG + MOV/MP4).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="Audit a photo library directory without modifying files")
    scan.add_argument("directory", type=Path)
    scan.add_argument("--no-recursive", action="store_true", help="Scan top-level directory only")
    scan.add_argument("--no-exiftool", action="store_true", help="Use pure Python binary readers only")
    scan.add_argument("--csv", type=Path, help="Write CSV pairing manifest (refuses overwrite)")
    scan.add_argument("--report", type=Path, help="Write standalone privacy-safe HTML report")
    scan.add_argument("--force", action="store_true", help="Allow overwriting --csv/--report")
    scan.add_argument("--json", action="store_true", help="Emit JSON summary to stdout")

    args = parser.parse_args(argv)
    try:
        result = scan_library(
            args.directory,
            use_exiftool=not args.no_exiftool,
            recursive=not args.no_recursive,
        )
        for flag, writer in ((args.csv, csv_manifest), (args.report, html_report)):
            if flag:
                if flag.exists() and not args.force:
                    raise ValueError(f"output already exists (use --force): {flag}")
                flag.parent.mkdir(parents=True, exist_ok=True)
                flag.write_text(writer(result), encoding="utf-8")

        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(terminal(result))
        s = result["summary"]
        has_issues = s["conflicts"] > 0 or s["orphan_motion"] > 0 or s["orphan_still"] > 0
        return 1 if has_issues else 0
    except (ValueError, OSError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"error": str(exc)}))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2
