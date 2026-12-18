"""Parsing JVM-style stack traces into an exception chain.

Handles ``Caused by:`` chains, ``Suppressed:`` blocks, ``... N more`` elisions,
multi-line exception messages (JSON / HTML bodies) and truncated frame lines.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_MORE = re.compile(r"^\s*\.\.\.\s*(\d+)\s+more\s*$")
_CAUSED_BY = re.compile(r"^\s*Caused by:\s*(.*)$")
_SUPPRESSED = re.compile(r"^\s*Suppressed:\s*(.*)$")
# "java.lang.IllegalStateException: message" / "kotlin.KotlinNullPointerException"
_EXCEPTION_HEAD = re.compile(r"^(?P<type>[A-Za-z_$][\w$]*(?:\.[\w$]+)*)(?::\s?(?P<message>.*))?$")


@dataclass(frozen=True)
class Frame:
    symbol: str  # fully qualified "package.Class.method"
    location: str  # "File.kt:12", "Native Method", "" when truncated

    @property
    def class_name(self) -> str:
        return self.symbol.rsplit(".", 1)[0] if "." in self.symbol else self.symbol

    @property
    def method(self) -> str:
        return self.symbol.rsplit(".", 1)[1] if "." in self.symbol else ""

    @property
    def file(self) -> str:
        return self.location.split(":", 1)[0]

    @property
    def line(self) -> int | None:
        parts = self.location.rsplit(":", 1)
        return int(parts[1]) if len(parts) == 2 and parts[1].isdigit() else None


@dataclass
class ExceptionSegment:
    type: str
    message: str
    frames: list[Frame] = field(default_factory=list)
    elided: int = 0  # the "... N more" count
    suppressed: list["ExceptionSegment"] = field(default_factory=list)

    @property
    def short_type(self) -> str:
        return self.type.rsplit(".", 1)[-1]


@dataclass
class StackTrace:
    segments: list[ExceptionSegment]  # outermost first; segments[-1] is the root cause

    @property
    def is_valid(self) -> bool:
        return bool(self.segments) and any(segment.frames for segment in self.segments)

    @property
    def root(self) -> ExceptionSegment:
        return self.segments[-1]

    def full_frames(self, index: int) -> list[Frame]:
        """Frames of segment ``index`` with its ``... N more`` tail restored from
        the enclosing segment, as the JVM would have printed them."""
        segment = self.segments[index]
        frames = list(segment.frames)
        if segment.elided and index > 0:
            parent = self.full_frames(index - 1)
            frames.extend(parent[-segment.elided:])
        return frames


def _parse_head(line: str) -> ExceptionSegment | None:
    match = _EXCEPTION_HEAD.match(line.strip())
    if not match:
        return None
    return ExceptionSegment(type=match.group("type"), message=(match.group("message") or "").strip())


def parse_stacktrace(text: str) -> StackTrace:
    segments: list[ExceptionSegment] = []
    current: ExceptionSegment | None = None

    for raw in text.splitlines():
        line = raw.rstrip()
        stripped = line.lstrip()
        if not stripped:
            continue

        # Cheap prefix checks first: frames are ~95% of all lines.
        if stripped.startswith("at "):
            body = stripped[3:].strip()
            paren = body.find("(")
            if paren == -1:  # truncated line, e.g. "at kotlinx.coroutines.Di"
                symbol, location = body, ""
            else:
                symbol = body[:paren].strip()
                location = body[paren + 1:].rstrip(")").strip()
            if symbol and " " not in symbol:
                if current is not None:
                    current.frames.append(Frame(symbol, location))
                continue

        if stripped.startswith("..."):
            more = _MORE.match(line)
            if more:
                if current is not None:
                    current.elided = int(more.group(1))
                continue

        caused = _CAUSED_BY.match(line) if stripped.startswith("Caused by:") else None
        if caused:
            segment = _parse_head(caused.group(1)) or ExceptionSegment(type="UnknownException", message=caused.group(1))
            segments.append(segment)
            current = segment
            continue

        suppressed = _SUPPRESSED.match(line) if stripped.startswith("Suppressed:") else None
        if suppressed:
            segment = _parse_head(suppressed.group(1)) or ExceptionSegment(type="UnknownException", message=suppressed.group(1))
            owner = segments[-1] if segments else None
            if owner is not None:
                owner.suppressed.append(segment)
            current = segment
            continue

        if current is None and not segments:
            segment = _parse_head(line)
            if segment is None:
                # Free text where an exception should be (e.g. an HTML error page).
                segment = ExceptionSegment(type="UnknownException", message=line.strip())
            segments.append(segment)
            current = segment
            continue

        # Continuation of a multi-line message (JSON body, wrapped text...).
        target = current if current is not None else segments[-1]
        if not target.frames:
            target.message = f"{target.message}\n{line.strip()}" if target.message else line.strip()
        # Any other text after frames is ignored.

    return StackTrace(segments)
