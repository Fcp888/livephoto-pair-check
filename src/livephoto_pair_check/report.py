"""Terminal, CSV, and privacy-safe offline HTML reporting for livephoto-pair-check."""

from __future__ import annotations

import csv
from html import escape
import io
import os
import shlex
import subprocess


def _shell_quote(value: str) -> str:
    if os.name == "nt":
        return subprocess.list2cmdline([value])
    return shlex.quote(value)


def _skipped_summary(summary: dict) -> str:
    parts = [
        f"{summary[key]} {label}"
        for key, label in (
            ("conflicts", "conflict(s)"),
            ("orphan_still", "orphan photo(s)"),
            ("orphan_motion", "orphan video(s)"),
            ("possible_pairs", "possible pair(s)"),
            ("regular_media", "regular file(s)"),
        )
        if summary[key] > 0
    ]
    return ", ".join(parts)


def terminal(
    result: dict,
    *,
    no_exiftool: bool = False,
    exiftool_notice: str | None = None,
    wrote_export: bool = False,
) -> str:
    s = result["summary"]
    lines = [
        f"LIVEPHOTO PAIR CHECK   {s['total_files']} media file(s)",
        f"  Confirmed pairs : {s['confirmed_pairs']}",
        f"  Possible pairs  : {s['possible_pairs']}",
        f"  Conflicts       : {s['conflicts']}",
        f"  Orphan MOV      : {s['orphan_motion']}",
        f"  Orphan still    : {s['orphan_still']}",
        f"  Regular media   : {s['regular_media']} (no Live Photo ContentIdentifier)",
    ]
    for c in result["conflicts"]:
        lines.append(f"  CONFLICT  {c['reason']}  {c.get('content_id') or c.get('stem')}")
    for om in result["orphan_motion"]:
        lines.append(f"  ORPHAN_MOV    {om['rel_path']}  [{om['content_id']}]")
    for os_ in result["orphan_still"]:
        lines.append(f"  ORPHAN_STILL  {os_['rel_path']}  [{os_['content_id']}]")

    lines.append("")
    lines.append("Next steps:")
    has_risk = s["conflicts"] > 0 or s["possible_pairs"] > 0
    has_orphans = s["orphan_motion"] > 0 or s["orphan_still"] > 0
    if s["confirmed_pairs"] > 0:
        lines.append(f"  Paired Live Photos : {s['confirmed_pairs']} confirmed pair(s) ready to copy safely")
    else:
        lines.append("  Paired Live Photos : 0 confirmed pair(s) found (nothing to copy yet)")
    if has_orphans:
        lines.append(
            f"  Orphan files       : {s['orphan_still']} orphan photo(s), "
            f"{s['orphan_motion']} orphan video(s) (missing the other half)"
        )
    if has_risk:
        lines.append(
            f"  Duplicate / risky  : {s['conflicts']} conflict(s), "
            f"{s['possible_pairs']} possible pair(s) (review manually; nothing was modified)"
        )
    if not has_orphans and not has_risk and s["confirmed_pairs"] > 0:
        lines.append("  Health             : clean scan, no conflicts or orphans detected")
    if s["regular_media"] > 0:
        lines.append(f"  Regular media      : {s['regular_media']} file(s) without Live Photo IDs (not broken)")
    if s["confirmed_pairs"] > 0:
        extra = " --no-exiftool" if no_exiftool else ""
        src_arg = _shell_quote(result["directory"])
        lines.append(
            f"  Preview copy (safe): livephoto-pair-check copy-paired {src_arg} --out-dir <separate-folder>{extra}"
        )
        lines.append("  Copy & verify      : re-run that command with --apply after checking the preview")
    if (has_orphans or has_risk) and not wrote_export:
        lines.append("  Inspect details    : add --report audit.html or --csv pairs.csv to review every item")
    if exiftool_notice:
        lines.append("")
        lines.append(exiftool_notice)
    return "\n".join(lines)


def copy_terminal(
    result: dict,
    *,
    no_exiftool: bool = False,
    exiftool_notice: str | None = None,
) -> str:
    applied = not result["dry_run"]
    mode = "Copied and verified" if applied else "Dry run (use --apply to copy)"
    pairs = result["pairs"]
    lines = [f"{mode}: {len(pairs)} pair(s) -> {result['out_dir']}"]
    for pair in pairs:
        for kind in ("still", "video"):
            lines.append(f"  {pair[kind]} -> {pair['out_' + kind]}")

    lines.append("")
    lines.append("Next steps:")
    skipped = _skipped_summary(result["summary"])
    if skipped:
        lines.append(f"  Skipped (not confirmed): {skipped}")
    if applied:
        if pairs:
            lines.append("  Originals are untouched; all copied files passed SHA-256 verification.")
        else:
            lines.append("  No confirmed Live Photo pairs found; destination folder was not created.")
    elif pairs:
        extra = " --no-exiftool" if no_exiftool else ""
        src_arg = _shell_quote(result["directory"])
        out_arg = _shell_quote(result["out_dir"])
        lines.append("  Nothing was written yet. Re-run to copy and SHA-256 verify:")
        lines.append(f"    livephoto-pair-check copy-paired {src_arg} --out-dir {out_arg}{extra} --apply")
    else:
        lines.append("  No confirmed Live Photo pairs to copy; no files or folders will be created.")
        lines.append(
            f"  Run `livephoto-pair-check scan {_shell_quote(result['directory'])} --report audit.html` "
            "to inspect unmatched files."
        )
    if exiftool_notice:
        lines.append("")
        lines.append(exiftool_notice)
    return "\n".join(lines)


def _fmt_items(items: list) -> str:
    parts = [x["path"] if isinstance(x, dict) else str(x) for x in items]
    return ", ".join(parts) if parts else "—"


def csv_manifest(result: dict) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["status", "content_id", "still", "video", "detail"])
    for p in result["confirmed_pairs"]:
        writer.writerow(["confirmed_pair", p["content_id"], p["still"], p["video"], "renamed" if p["renamed"] else "same-stem"])
    for p in result["possible_pairs"]:
        writer.writerow(["possible_pair", "", "; ".join(p["stills"]), "; ".join(p["videos"]), p["note"]])
    for c in result["conflicts"]:
        writer.writerow(["conflict", c.get("content_id", ""), _fmt_items(c.get("stills", [])), _fmt_items(c.get("videos", [])), c["reason"]])
    for m in result["orphan_motion"]:
        writer.writerow(["orphan_motion", m["content_id"] or "", "", m["rel_path"], "Live Photo MOV without matching still"])
    for st in result["orphan_still"]:
        writer.writerow(["orphan_still", st["content_id"] or "", st["rel_path"], "", "Live Photo still without matching MOV"])
    return buf.getvalue()


def html_report(result: dict) -> str:
    def e(v: object) -> str:
        return escape(str(v), quote=True)

    s = result["summary"]
    rows: list[str] = []
    for p in result["confirmed_pairs"]:
        tag = "Moved / Renamed" if p["renamed"] else "Exact"
        rows.append(
            f'<tr><td><span class="b ok">CONFIRMED</span></td><td><code>{e(p["content_id"])}</code></td>'
            f'<td><code>{e(p["still"])}</code></td><td><code>{e(p["video"])}</code></td><td>{e(tag)}</td></tr>'
        )
    for p in result["possible_pairs"]:
        rows.append(
            f'<tr><td><span class="b warn">POSSIBLE</span></td><td>—</td>'
            f'<td><code>{e(", ".join(p["stills"]))}</code></td><td><code>{e(", ".join(p["videos"]))}</code></td>'
            f'<td>Stem match only</td></tr>'
        )
    for c in result["conflicts"]:
        rows.append(
            f'<tr><td><span class="b err">CONFLICT</span></td><td><code>{e(c.get("content_id") or "—")}</code></td>'
            f'<td><code>{e(_fmt_items(c["stills"]))}</code></td><td><code>{e(_fmt_items(c["videos"]))}</code></td><td>{e(c["reason"])}</td></tr>'
        )
    for m in result["orphan_motion"]:
        rows.append(
            f'<tr><td><span class="b err">ORPHAN MOV</span></td><td><code>{e(m["content_id"])}</code></td>'
            f'<td>—</td><td><code>{e(m["rel_path"])}</code></td><td>Missing matching still</td></tr>'
        )
    for st in result["orphan_still"]:
        rows.append(
            f'<tr><td><span class="b warn">ORPHAN STILL</span></td><td><code>{e(st["content_id"])}</code></td>'
            f'<td><code>{e(st["rel_path"])}</code></td><td>—</td><td>Missing matching MOV</td></tr>'
        )

    table = (
        '<table><thead><tr><th>Status</th><th>ContentIdentifier</th><th>Still</th><th>Video</th><th>Detail</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table>'
        if rows
        else '<p class="empty">No Live Photo pairs or anomalies detected.</p>'
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Live Photo Pair Check · Audit Report</title>
<style>
:root{{color-scheme:dark;--bg:#0d121c;--card:#151d2b;--line:#263246;--fg:#e8eef7;--muted:#93a6c2}}
*{{box-sizing:border-box}}
body{{margin:0;padding:28px 32px;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,-apple-system,sans-serif}}
header,main,footer{{max-width:1180px;margin:0 auto}}
.kicker{{color:#63b3ed;font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase}}
h1{{margin:6px 0 4px;font-size:26px}}
.sub{{color:var(--muted);font-size:13px;margin:0 0 18px}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin-bottom:18px}}
.kpi{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px}}
.kpi span{{display:block;font-size:12px;color:var(--muted)}}
.kpi b{{font-size:23px}}
.kpi.ok b{{color:#68d391}}.kpi.warn b{{color:#f6e05e}}.kpi.err b{{color:#fc8181}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px;overflow:auto}}
table{{width:100%;border-collapse:collapse;font-size:13px}}
th,td{{text-align:left;padding:9px 10px;border-top:1px solid var(--line);vertical-align:top;overflow-wrap:anywhere}}
th{{border-top:none;color:var(--muted);font-weight:600}}
code{{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-size:12px}}
.b{{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:700;white-space:nowrap}}
.b.ok{{background:rgba(104,211,145,.16);color:#9ae6b4}}
.b.warn{{background:rgba(246,224,94,.16);color:#faf089}}
.b.err{{background:rgba(252,129,129,.18);color:#feb2b2}}
.privacy{{color:var(--muted);font-size:12px;margin-top:14px}}
@media(max-width:640px){{body{{padding:16px 14px}}}}
@media print{{body{{background:#fff;color:#111;padding:12px}}.kpi,.card{{background:#fff;border-color:#ccc}}}}
</style>
</head>
<body>
<header>
  <div class="kicker">livephoto-pair-check · offline read-only audit</div>
  <h1>Live Photo Migration Integrity</h1>
  <p class="sub">Directory: <code>{e(result["directory"])}</code> · No thumbnails embedded · Zero external requests</p>
  <div class="kpis">
    <div class="kpi ok"><span>Confirmed pairs</span><b>{s["confirmed_pairs"]}</b></div>
    <div class="kpi warn"><span>Possible pairs</span><b>{s["possible_pairs"]}</b></div>
    <div class="kpi err"><span>Conflicts</span><b>{s["conflicts"]}</b></div>
    <div class="kpi err"><span>Orphan MOV</span><b>{s["orphan_motion"]}</b></div>
    <div class="kpi warn"><span>Orphan still</span><b>{s["orphan_still"]}</b></div>
    <div class="kpi"><span>Regular media</span><b>{s["regular_media"]}</b></div>
  </div>
</header>
<main><section class="card">{table}</section></main>
<footer><p class="privacy">Regular photos without Apple ContentIdentifier are never flagged as broken Live Photos. Paths may be private — review before sharing.</p></footer>
</body>
</html>
"""
