"""Command line interface.

    python -m traceflow ingest data/reports-week1.txt data/reports-week2.txt
    python -m traceflow issues
    python -m traceflow show CR-945D275
    python -m traceflow reports CR-945D275 --limit 20
    python -m traceflow reset
    python -m traceflow serve            # web UI on http://127.0.0.1:8000
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import zipfile

from . import __version__
from .fingerprint import short_symbol
from .tracker import DEFAULT_STATE, AlreadyProcessed, IngestResult, Tracker

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")

# ----------------------------------------------------------------------------- styling

_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
if _COLOR and os.name == "nt":
    os.system("")  # enables ANSI escape processing in the Windows console

_STATUS_STYLE = {"new": "1;35", "ongoing": "1;33", "back": "1;31", "quiet": "2"}


def style(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _COLOR else text


def _clip(text: str, width: int) -> str:
    return text if len(text) <= width else text[: max(0, width - 1)] + "…"


def _date(iso: str | None) -> str:
    return iso.replace("T", " ")[:16] if iso else "-"


def _releases(releases: list[str]) -> str:
    if len(releases) <= 5:
        return ", ".join(releases)
    return f"{releases[0]} … {releases[-1]} ({len(releases)})"


def _trend(issue: dict) -> str:
    now, prev = issue["users_now"], issue["users_prev"]
    if issue["status"] == "quiet":
        return ""
    if prev == 0:
        return style("▲new", "35")
    change = (now - prev) / prev
    if abs(change) < 0.1:
        return style("→", "2")
    return style(f"▲{change:+.0%}", "31") if change > 0 else style(f"▼{change:+.0%}", "32")


# ----------------------------------------------------------------------------- printing


def print_summary(result: IngestResult) -> None:
    print()
    print(style(f"■ File #{result.seq}: {result.name}", "1;36"))
    print(
        f"  {style(str(result.added), '1;32')} reports added to issues   "
        f"{style(str(result.duplicates), '1;33')} duplicates   "
        f"{style(str(result.invalid), '1;31')} invalid   "
        f"({result.blocks} report blocks read; {result.new_issues} new issues"
        + (f"; {result.linked_signatures} code changes linked to existing issues" if result.linked_signatures else "")
        + ")"
    )
    if result.invalid_reasons:
        reasons = ", ".join(f"{reason} ×{count}" for reason, count in result.invalid_reasons.items())
        print(style(f"  invalid: {reasons}", "2"))
    for link in result.links:
        print(style(f"  ↳ {link['issue']}: {link['reason']}", "2"))


def print_issues(issues: list[dict], top: int | None = None) -> None:
    if not issues:
        print("No issues yet - ingest a file first.")
        return
    width = shutil.get_terminal_size((240, 40)).columns if sys.stdout.isatty() else 240
    header = f"{'#':>3}  {'ID':<11} {'STATUS':<8} {'USERS NOW':>9} {'TREND':<7} {'REPORTS':>7} {'USERS':>6}  {'FIRST SEEN':<16}  {'LAST SEEN':<16}  {'RELEASES':<30} TITLE"
    fixed = len(header) - len("TITLE")
    print(style(header, "1"))
    shown = issues if top is None else issues[:top]
    for issue in shown:
        status = style(f"{issue['status']:<8}", _STATUS_STYLE[issue["status"]])
        trend = _trend(issue)
        trend_pad = 7 - len(_strip(trend))
        line = (
            f"{issue['rank']:>3}  {issue['id']:<11} {status} {issue['users_now']:>9} {trend}{' ' * trend_pad} "
            f"{issue['reports']:>7} {issue['users']:>6}  {_date(issue['first_seen']):<16}  {_date(issue['last_seen']):<16}  "
            f"{_clip(_releases(issue['releases']), 30):<30} {_clip(issue['title'], max(30, width - fixed - 1))}"
        )
        print(line)
    if top is not None and len(issues) > top:
        print(style(f"  … {len(issues) - top} more (use --top 0 to show all)", "2"))
    counts = {s: sum(1 for i in issues if i["status"] == s) for s in ("new", "ongoing", "back", "quiet")}
    print(style("  " + "   ".join(f"{k}: {v}" for k, v in counts.items()), "2"))


def _strip(text: str) -> str:
    import re

    return re.sub(r"\033\[[0-9;]*m", "", text)


def print_issue(issue: dict) -> None:
    print()
    print(style(f"{issue['id']}  ", "1;36") + style(issue["status"].upper(), _STATUS_STYLE[issue["status"]]) + f"   rank #{issue['rank']}")
    print(style(issue["title"], "1"))
    print()
    rows = [
        ("Reports", f"{issue['reports']} total ({issue['crash_reports']} crashed, {issue['reports'] - issue['crash_reports']} caught)"),
        ("Users", f"{issue['users']} total, {issue['users_now']} in the latest file ({issue['crash_users_now']} crashed)"),
        ("First seen", _date(issue["first_seen"])),
        ("Last seen", _date(issue["last_seen"])),
        ("Releases", ", ".join(f"{r['release']} ({r['reports']})" for r in issue["release_breakdown"])),
        ("Per file", "  ".join(f"#{w['seq']}: {w['reports']}r/{w['users']}u" for w in issue["weekly"])),
        ("Top devices", ", ".join(f"{d['device']} ({d['reports']})" for d in issue["devices"][:5])),
    ]
    for label, value in rows:
        print(f"  {style(f'{label:<12}', '2')} {value}")
    print()
    print(style("  Fingerprints", "1"))
    for sig in issue["signature_list"]:
        where = short_symbol(sig["culprit"])
        extra = f"  ← linked: {sig['link_reason']}" if sig["link_reason"] else ""
        print(f"   • {sig['exception']} at {where}  [{', '.join(sig['releases'])}]  {sig['reports']} reports{style(extra, '2')}")
    example = issue["example"]
    if example:
        print()
        print(style(f"  Example stack trace (report {example['id']}, {example['release']}, {_date(example['time'])})", "1"))
        for line in example["trace"].splitlines()[:40]:
            print("   " + (style(line, "36") if "at " not in line[:6] else line))
        if example["trace"].count("\n") > 40:
            print(style("   …", "2"))
    print()
    print(style(f"  All reports: python -m traceflow reports {issue['id']}", "2"))


def print_reports(page: dict, issue_id: str) -> None:
    print(style(f"{page['total']} reports for {issue_id} (showing {page['offset'] + 1}-{page['offset'] + len(page['items'])})", "1"))
    print(style(f"  {'REPORT':<12} {'TIME':<17} {'RELEASE':<8} {'USER':<10} {'CRASHED':<8} {'FILE':<20} DEVICE", "1"))
    for r in page["items"]:
        print(f"  {r['id']:<12} {_date(r['time']):<17} {r['release']:<8} {(r['user'] or '-'):<10} {('yes' if r['crashed'] else 'no'):<8} {_clip(r['file_name'], 20):<20} {r['device']}")


# ----------------------------------------------------------------------------- commands


def ensure_sample_data() -> list[str]:
    """Extract data/sample-data.zip next to it (once) and return the weekly files."""
    names = [os.path.join(DATA_DIR, f"reports-week{n}.txt") for n in range(1, 5)]
    if not all(os.path.exists(name) for name in names):
        archive = os.path.join(DATA_DIR, "sample-data.zip")
        with zipfile.ZipFile(archive) as zf:
            for member in zf.namelist():
                base = os.path.basename(member)
                if base.endswith(".txt"):
                    with zf.open(member) as src, open(os.path.join(DATA_DIR, base), "wb") as dst:
                        shutil.copyfileobj(src, dst)
    return names


def cmd_ingest(args, tracker: Tracker) -> int:
    status = 0
    for path in args.files:
        if not os.path.isfile(path):
            print(style(f"✗ {path}: no such file", "31"), file=sys.stderr)
            status = 1
            continue
        try:
            result = tracker.ingest_path(path, force=args.force)
        except AlreadyProcessed as exc:
            print(style(f"✗ skipped: {exc} (use --force to process it again)", "33"), file=sys.stderr)
            status = 1
            continue
        if args.json:
            print(json.dumps({"summary": result.to_dict(), "issues": tracker.issues()}, indent=2))
            continue
        print_summary(result)
        print()
        print_issues(tracker.issues(), None if args.top == 0 else args.top)
    return status


def cmd_issues(args, tracker: Tracker) -> int:
    issues = tracker.issues()
    if args.status:
        issues = [i for i in issues if i["status"] == args.status]
    if args.json:
        print(json.dumps(issues, indent=2))
    else:
        files = tracker.files()
        if files:
            print(style(f"After file #{files[-1]['seq']} ({files[-1]['name']})", "2"))
        print_issues(issues, None if args.top == 0 else args.top)
    return 0


def cmd_show(args, tracker: Tracker) -> int:
    issue = tracker.issue(args.issue.upper())
    if issue is None:
        print(f"No issue {args.issue}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(issue, indent=2))
    else:
        print_issue(issue)
    return 0


def cmd_reports(args, tracker: Tracker) -> int:
    issue_id = args.issue.upper()
    limit = 10**9 if args.all else args.limit
    page = tracker.reports(issue_id, offset=args.offset, limit=limit)
    if args.json:
        print(json.dumps(page, indent=2))
    elif page["total"] == 0:
        print(f"No reports for {issue_id}", file=sys.stderr)
        return 1
    else:
        print_reports(page, issue_id)
    return 0


def cmd_report(args, tracker: Tracker) -> int:
    report = tracker.report(args.report)
    if report is None:
        print(f"No report {args.report}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2) if args.json else
          f"=== report {report['id']} ===\nissue: {report['issue_id']}\ntime: {report['time']}\nrelease: {report['release']}\n"
          f"user: {report['user'] or '-'}\ndevice: {report['device']}\ncrashed: {'yes' if report['crashed'] else 'no'}\n\n{report['trace']}")
    return 0


def cmd_files(args, tracker: Tracker) -> int:
    files = tracker.files()
    if args.json:
        print(json.dumps(files, indent=2))
        return 0
    if not files:
        print("No files processed yet.")
    for f in files:
        print(f"#{f['seq']}  {f['name']:<24} added {f['added']:>6}  duplicates {f['duplicates']:>4}  invalid {f['invalid']:>4}  new issues {f['new_issues']:>3}  ({f['processed_at']})")
    return 0


def cmd_rejected(args, tracker: Tracker) -> int:
    seq = args.file or tracker.latest_seq()
    rows = tracker.rejected(seq, args.kind)
    if args.json:
        print(json.dumps(rows, indent=2))
        return 0
    for row in rows:
        print(style(f"[{row['kind']}] {row['report_id'] or '(no id)'}: {row['reasons']}", "1"))
        if row["text"] and args.verbose:
            print("   " + row["text"][:400].replace("\n", "\n   "))
    return 0


def cmd_reset(args, tracker: Tracker) -> int:
    if not args.yes and sys.stdin.isatty():
        answer = input(f"Delete all processed state in {tracker.path}? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            print("Cancelled.")
            return 1
    tracker.reset()
    print("State cleared. Process files again from the first week.")
    return 0


def cmd_sample(args, tracker: Tracker) -> int:
    for name in ensure_sample_data():
        print(os.path.relpath(name))
    return 0


def cmd_serve(args, tracker: Tracker) -> int:
    from .web.server import serve

    tracker.close()
    serve(args.state, host=args.host, port=args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="traceflow", description="Group crash reports into issues and track them week over week.")
    parser.add_argument("--state", default=DEFAULT_STATE, help=f"state database (default: {DEFAULT_STATE}, or $TRACEFLOW_STATE)")
    parser.add_argument("--version", action="version", version=f"TraceFlow {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("ingest", aliases=["process"], help="process weekly files in order and print the issue list after each")
    p.add_argument("files", nargs="+")
    p.add_argument("--force", action="store_true", help="process a file even if identical content was already processed")
    p.add_argument("--top", type=int, default=0, help="only print the top N issues (default: all)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("issues", help="list issues, most important first")
    p.add_argument("--status", choices=["new", "ongoing", "back", "quiet"])
    p.add_argument("--top", type=int, default=0)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_issues)

    p = sub.add_parser("show", help="details of one issue, with an example stack trace")
    p.add_argument("issue")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("reports", help="list the reports grouped into an issue")
    p.add_argument("issue")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--all", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_reports)

    p = sub.add_parser("report", help="print one stored report")
    p.add_argument("report")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("files", help="processed files and their summaries")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_files)

    p = sub.add_parser("rejected", help="invalid and duplicate reports of a processed file")
    p.add_argument("--file", type=int, help="file number (default: latest)")
    p.add_argument("--kind", choices=["invalid", "duplicate"])
    p.add_argument("--verbose", "-v", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_rejected)

    p = sub.add_parser("reset", help="clear all state and start from scratch")
    p.add_argument("--yes", "-y", action="store_true")
    p.set_defaults(func=cmd_reset)

    p = sub.add_parser("sample", help="extract the bundled sample dataset into data/")
    p.set_defaults(func=cmd_sample)

    p = sub.add_parser("serve", help="start the web UI")
    p.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"))
    p.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    p.set_defaults(func=cmd_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    tracker = Tracker(args.state)
    try:
        return args.func(args, tracker)
    except BrokenPipeError:
        return 0
    finally:
        try:
            tracker.close()
        except Exception:
            pass
