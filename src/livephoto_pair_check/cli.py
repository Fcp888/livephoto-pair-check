"""CLI entrypoint for livephoto-pair-check."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from . import __version__
from .copying import copy_paired
from .metadata import exiftool_missing_notice, find_exiftool
from .report import copy_terminal, csv_manifest, html_report, terminal
from .scanner import scan_library

MAIN_EPILOG = """examples:
  # 1. Read-only audit of an iPhone backup folder (changes nothing)
  livephoto-pair-check scan ./Photos

  # 2. Generate a privacy-safe HTML report and CSV manifest
  livephoto-pair-check scan ./Photos --csv pairs.csv --report audit.html

  # 3. Preview, then safely copy & SHA-256 verify confirmed pairs to a separate folder
  livephoto-pair-check copy-paired ./Photos --out-dir ./Paired
  livephoto-pair-check copy-paired ./Photos --out-dir ./Paired --apply

  # 4. Run with pure Python stdlib readers only (no ExifTool required)
  livephoto-pair-check scan ./Photos --no-exiftool

exit codes:
  scan        : 0 clean, 1 conflicts or orphans found, 2 CLI or I/O error
  copy-paired : 0 preview or copy succeeded, 2 CLI or I/O error"""

SCAN_EPILOG = """examples:
  livephoto-pair-check scan ./Photos
  livephoto-pair-check scan ./Photos --csv pairs.csv --report audit.html
  livephoto-pair-check scan ./Photos --no-exiftool --json"""

COPY_EPILOG = """examples:
  livephoto-pair-check copy-paired ./Photos --out-dir ./Paired
  livephoto-pair-check copy-paired ./Photos --out-dir ./Paired --apply
  livephoto-pair-check copy-paired ./Photos --out-dir ./Paired --no-exiftool --json"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="livephoto-pair-check",
        description="Audit Apple Live Photos and copy confirmed pairs (HEIC/JPEG + MOV/MP4).",
        epilog=MAIN_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser(
        "scan",
        help="Audit a photo library directory without modifying files",
        epilog=SCAN_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    scan.add_argument("directory", type=Path)
    scan.add_argument("--no-recursive", action="store_true", help="Scan top-level directory only")
    scan.add_argument("--no-exiftool", action="store_true", help="Use pure Python binary readers only")
    scan.add_argument("--csv", type=Path, help="Write CSV pairing manifest (refuses overwrite)")
    scan.add_argument("--report", type=Path, help="Write standalone privacy-safe HTML report")
    scan.add_argument("--force", action="store_true", help="Allow overwriting --csv/--report")
    scan.add_argument("--json", action="store_true", help="Emit JSON summary to stdout")

    copy = sub.add_parser(
        "copy-paired",
        allow_abbrev=False,
        help="Preview or copy confirmed pairs",
        epilog=COPY_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    copy.add_argument("directory", type=Path, metavar="src-dir")
    copy.add_argument("--out-dir", type=Path, required=True, help="Separate destination directory")
    copy.add_argument("--apply", action="store_true", help="Copy and verify files (default: dry run)")
    copy.add_argument("--no-exiftool", action="store_true", help="Use pure Python binary readers only")
    copy.add_argument("--json", action="store_true", help="Emit JSON plan or results")

    args = parser.parse_args(argv)
    exiftool_notice = (
        exiftool_missing_notice()
        if not args.json and not args.no_exiftool and find_exiftool() is None
        else None
    )
    try:
        if args.command == "copy-paired":
            result = copy_paired(
                args.directory, args.out_dir, apply=args.apply, use_exiftool=not args.no_exiftool
            )
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(
                    copy_terminal(
                        result,
                        no_exiftool=args.no_exiftool,
                        exiftool_notice=exiftool_notice,
                    )
                )
            return 0

        result = scan_library(
            args.directory,
            use_exiftool=not args.no_exiftool,
            recursive=not args.no_recursive,
        )
        if args.csv and args.report and (
            args.csv.resolve() == args.report.resolve()
            or (args.csv.exists() and args.report.exists() and args.csv.samefile(args.report))
        ):
            raise ValueError("--csv and --report require different paths")
        for flag, writer, is_csv in ((args.csv, csv_manifest, True), (args.report, html_report, False)):
            if flag:
                if flag.exists() and not args.force:
                    raise ValueError(f"output already exists (re-run with --force to overwrite): {flag}")
                flag.parent.mkdir(parents=True, exist_ok=True)
                with flag.open("w", encoding="utf-8", newline="" if is_csv else None) as fh:
                    fh.write(writer(result))

        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(
                terminal(
                    result,
                    no_exiftool=args.no_exiftool,
                    exiftool_notice=exiftool_notice,
                    wrote_export=bool(args.csv or args.report),
                )
            )
        s = result["summary"]
        has_issues = s["conflicts"] > 0 or s["orphan_motion"] > 0 or s["orphan_still"] > 0
        return 1 if has_issues else 0
    except (ValueError, OSError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2
