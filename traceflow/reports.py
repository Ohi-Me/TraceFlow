"""Splitting a weekly file into reports and validating each one.

The input is deliberately messy (truncated reports, missing headers, broken
timestamps, HTML bodies instead of stack traces...).  Parsing never raises: every
chunk of text that looks like a report becomes either a valid :class:`Report` or
an :class:`InvalidReport` carrying the reasons it was rejected.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Iterator

from .stacktrace import StackTrace, parse_stacktrace

# Any line that starts a report block, even a malformed one ("=== report  ===").
_BLOCK_START = re.compile(r"^\s*=+\s*report\b", re.IGNORECASE)
# A well-formed header: "=== report <ID> ===".
_HEADER = re.compile(r"^\s*=+\s*report\s+([^\s=]\S*?)\s*=+\s*$", re.IGNORECASE)
_FIELD = re.compile(r"^([A-Za-z_][A-Za-z0-9_ ]*?)\s*:\s*(.*)$")

REQUIRED_FIELDS = ("time", "release", "device", "crashed")
_CRASHED_VALUES = {"yes": True, "true": True, "no": False, "false": False}
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:?\d{2})?")


@dataclass
class Report:
    id: str
    time: datetime
    release: str
    device: str
    crashed: bool
    user: str | None
    raw_trace: str
    trace: StackTrace
    extra: dict[str, str] = field(default_factory=dict)

    @property
    def time_iso(self) -> str:
        return self.time.strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class InvalidReport:
    id: str | None
    reasons: list[str]
    text: str


def parse_time(value: str) -> datetime | None:
    """Parse an ISO-8601 timestamp, returning ``None`` when it is not one.

    ``2026-11-02T09:23:00Z`` and offsets such as ``+05:30`` are accepted;
    partial values ("2026-11-03T16:24:0") and prose ("yesterday") are not.
    """
    value = value.strip()
    if not _TIME.fullmatch(value):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def split_blocks(lines: Iterable[str]) -> Iterator[list[str]]:
    """Yield the lines of each report block.

    A block starts at any line that looks like a report header, even a broken
    one, so a malformed header never swallows the following report.  Non-blank
    text before the first header is yielded as its own (invalid) block.
    """
    block: list[str] = []
    for line in lines:
        line = line.rstrip("\r\n")
        if _BLOCK_START.match(line):
            if any(part.strip() for part in block):
                yield block
            block = [line]
        else:
            block.append(line)
    if any(part.strip() for part in block):
        yield block


def parse_block(block: list[str]) -> Report | InvalidReport:
    text = "\n".join(block).strip("\n")
    reasons: list[str] = []

    has_header_line = bool(_BLOCK_START.match(block[0]))
    header = _HEADER.match(block[0])
    report_id = header.group(1) if header else None
    if report_id is None:
        reasons.append("missing or malformed '=== report <ID> ===' header")

    # Header fields run until the first blank line or first non "key: value" line.
    fields: dict[str, str] = {}
    body_start = len(block)
    for index in range(1 if has_header_line else 0, len(block)):
        line = block[index]
        if not line.strip():
            body_start = index + 1
            break
        match = _FIELD.match(line)
        if not match or line[:1].isspace():
            body_start = index
            break
        fields.setdefault(match.group(1).strip().lower(), match.group(2).strip())
    body = block[body_start:]

    for name in REQUIRED_FIELDS:
        if not fields.get(name):
            reasons.append(f"missing '{name}'")

    time = None
    if fields.get("time"):
        time = parse_time(fields["time"])
        if time is None:
            reasons.append(f"unparseable time: {fields['time']!r}")

    crashed = None
    if fields.get("crashed"):
        crashed = _CRASHED_VALUES.get(fields["crashed"].lower())
        if crashed is None:
            reasons.append(f"crashed is not yes/no: {fields['crashed']!r}")

    raw_trace = "\n".join(body).strip("\n")
    trace = parse_stacktrace(raw_trace)
    if not trace.is_valid:
        reasons.append("missing stack trace (needs an exception line and at least one 'at' frame)")

    if reasons:
        return InvalidReport(report_id, reasons, text)

    extra = {k: v for k, v in fields.items() if k not in (*REQUIRED_FIELDS, "user")}
    return Report(
        id=report_id,  # type: ignore[arg-type]
        time=time,  # type: ignore[arg-type]
        release=fields["release"],
        device=fields["device"],
        crashed=crashed,  # type: ignore[arg-type]
        user=fields.get("user") or None,
        raw_trace=raw_trace,
        trace=trace,
        extra=extra,
    )


def parse_reports(lines: Iterable[str]) -> Iterator[Report | InvalidReport]:
    for block in split_blocks(lines):
        try:
            yield parse_block(block)
        except Exception as exc:  # last line of defence: odd input must never crash a run
            yield InvalidReport(None, [f"parser error: {exc}"], "\n".join(block))


def read_lines(path: str) -> Iterator[str]:
    """Read a text file tolerantly (BOM, CRLF, invalid UTF-8)."""
    with open(path, "r", encoding="utf-8-sig", errors="replace", newline=None) as handle:
        yield from handle
