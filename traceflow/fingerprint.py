"""Turning one report's stack trace into a grouping signature.

A signature depends only on the report itself (never on what else has been
seen), so a report always lands on the same signature no matter the order or
mix of files.  Linking signatures that belong to the same issue across code
changes is done later, in :mod:`traceflow.identity`.

Signature = (root exception type, message template, culprit location)

* root exception type - the innermost ``Caused by``: wrappers such as
  ``RuntimeException: Unable to start activity`` describe where an error
  surfaced, the root cause describes what went wrong.
* message template - the message with volatile values (numbers, ids, paths,
  quoted data, enum constants...) replaced by placeholders.
* culprit location - the first *meaningful* in-app frame: library frames are
  skipped, and so are in-app frames that only relay an error raised elsewhere
  (exception factories, generated code, trivial property accessors, utility
  helpers).  Allocation failures (OOM) are grouped at class level because the
  allocating method is incidental.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from .stacktrace import ExceptionSegment, Frame, StackTrace

# Frames from the platform, language runtimes and common third-party libraries.
LIBRARY_PREFIXES = (
    "java.", "javax.", "jdk.", "sun.", "com.sun.", "kotlin.", "kotlinx.", "scala.",
    "android.", "androidx.", "com.android.", "dalvik.", "libcore.", "org.apache.",
    "org.json.", "org.xml.", "org.w3c.", "org.jetbrains.", "okhttp3.", "okio.",
    "retrofit2.", "com.squareup.", "com.google.", "io.reactivex.", "rx.", "dagger.",
    "com.facebook.", "io.grpc.", "com.bumptech.", "io.realm.", "net.sqlcipher.",
    "org.chromium.", "com.crashlytics.", "io.sentry.", "coil.", "io.ktor.",
    "com.fasterxml.", "org.slf4j.", "timber.", "leakcanary.", "org.koin.",
)

# Errors whose throw site is incidental: the allocation or recursion that tipped
# the process over can happen in any method of the component at fault.
RESOURCE_EXHAUSTION = {"OutOfMemoryError"}

_GENERATED_CLASS = re.compile(
    r"(_Impl\b|_Impl\$|\$\$|_Factory\b|_MembersInjector\b|(^|\.)Dagger[A-Z]|_HiltModules|"
    r"JsonAdapter\b|ViewBinding\b|BindingImpl\b)"
)
_ACCESSOR = re.compile(r"^(get|set|is)[A-Z]\w*$")
_UTILITY_PACKAGE = {"util", "utils", "helper", "helpers", "common", "ext", "extensions", "extension"}
_UTILITY_CLASS = re.compile(r"(^Base[A-Z]|Utils?$|Helpers?$|Extensions?$|Ext$)")
_SYNTHETIC_INDEX = re.compile(r"\$(\d+)")
_LAMBDA_INDEX = re.compile(r"(lambda|access)\$\d+")

MESSAGE_MAX_CHARS = 240


@dataclass(frozen=True)
class Signature:
    exception: str  # short root exception type, e.g. "NullPointerException"
    template: str  # normalised root message
    location: str  # culprit symbol (or class for OOM), or "~lib:" fallback
    path: tuple[str, ...]  # normalised meaningful in-app frames, top first
    culprit_frame: str  # human readable culprit "Class.method"

    @property
    def key(self) -> str:
        return f"{self.exception}|{self.template}|{self.location}"

    @property
    def digest(self) -> str:
        return hashlib.sha1(self.key.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- frames


def is_library(frame: Frame) -> bool:
    return frame.symbol.startswith(LIBRARY_PREFIXES) or frame.location == "Native Method"


def normalise_symbol(symbol: str) -> str:
    """Drop compiler-assigned indices that change between builds:
    ``EditorViewModel$onTextChanged$1.invokeSuspend`` -> ``...$onTextChanged$N...``."""
    symbol = _LAMBDA_INDEX.sub(lambda m: f"{m.group(1)}$N", symbol)
    return _SYNTHETIC_INDEX.sub("$N", symbol)


def _package_parts(frame: Frame) -> list[str]:
    return frame.class_name.split(".")[:-1]


def _simple_class(frame: Frame) -> str:
    return frame.class_name.rsplit(".", 1)[-1].split("$", 1)[0]


def is_relay_frame(frame: Frame, callee: Frame | None, exception_type: str) -> bool:
    """In-app frames that pass an error along rather than cause it."""
    cls = frame.class_name
    # Factory / constructor helpers of the thrown exception itself.
    if cls == exception_type or cls.startswith(exception_type + "$"):
        return True
    if _GENERATED_CLASS.search(cls):
        return True
    # A property accessor that failed inside the runtime (e.g. a lateinit check):
    # the defect is where the property is used, one frame down.
    if _ACCESSOR.match(frame.method) and callee is not None and is_library(callee):
        return True
    if any(part in _UTILITY_PACKAGE for part in _package_parts(frame)):
        return True
    if _UTILITY_CLASS.search(_simple_class(frame)):
        return True
    return False


def _dedupe(symbols: list[str]) -> tuple[str, ...]:
    """Keep the first occurrence of each frame (collapses deep recursion)."""
    return tuple(dict.fromkeys(symbols))


def meaningful_app_frames(frames: list[Frame], exception_type: str) -> tuple[list[Frame], list[Frame]]:
    """Return (all in-app frames, in-app frames after dropping leading relays)."""
    app: list[Frame] = []
    callees: list[Frame | None] = []
    previous: Frame | None = None
    for frame in frames:
        if not is_library(frame):
            app.append(frame)
            callees.append(previous)
        previous = frame
    start = 0
    while start < len(app) and is_relay_frame(app[start], callees[start], exception_type):
        start += 1
    if start == len(app):  # everything looked like a relay: fall back to the raw top frame
        start = 0
    return app, app[start:]


# --------------------------------------------------------------------------- messages

_UUID = re.compile(r"\b[0-9a-fA-F]{8}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{4}-?[0-9a-fA-F]{12}\b")
_LOOSE_UUID = re.compile(r"\b[0-9a-fA-F]{4,}(?:-[0-9a-fA-F]{2,}){3,}\b")
_URL = re.compile(r"\b([a-zA-Z][a-zA-Z0-9+.-]*://[^\s/?#'\"]+)([^\s?#'\"]*)(\?[^\s#'\"]*)?")
_PATH = re.compile(r"(?<![\w.:/])(/[\w.@%+-]+){2,}/?")
_HEX = re.compile(r"\b0x[0-9a-fA-F]+\b|#0x[0-9a-fA-F]+|\b(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{6,}\b")
_IDENTITY_HASH = re.compile(r"(?<=[{@])[0-9a-fA-F]{4,16}\b")
_QUOTED = re.compile(r"'([^'\n]{0,200})'|\"([^\"\n]{0,200})\"")
# Data-like identifiers: "quiet-letters", "pt_BR", "tag-family" (but not "non-null").
_IDENTIFIER_TOKEN = re.compile(r"(?<![\w.$/<])[a-z][a-z0-9]*(?:[-_][a-zA-Z0-9]+)+(?![\w.$>])")
_ENGLISH_HYPHENATED = re.compile(r"^(non|pre|post|re|self|read|write|built|out|in|multi|sub|anti|co|well|up|down|long|short)-")
# Enum-like constants given as a value: "Unknown entry type: CHECKLIST", "state=PAUSED".
_ENUM_VALUE = re.compile(r"(?:(?<=: )|(?<==))[A-Z][A-Z0-9_]{2,}\b")
_NUMBER = re.compile(r"(?<![A-Za-z<])[-+]?\d+(?:[.,]\d+)*")
_STATUS_CONTEXT = re.compile(r"(?:HTTP|status|code)[ =:]*$", re.IGNORECASE)


def _shape(value: str) -> str:
    """Shape of a data value: digit runs -> N, letter runs -> a (keeps separators),
    so '2026-11-15T13:03:20' and '09/11/2023' stay distinguishable."""
    value = re.sub(r"[A-Za-z]+", lambda m: m.group(0) if m.group(0) in ("T", "Z") else "a", value)
    return re.sub(r"\d+", "N", value)


def _normalise_quoted(match: re.Match[str]) -> str:
    quote = "'" if match.group(1) is not None else '"'
    inner = match.group(1) if match.group(1) is not None else match.group(2)
    if re.search(r"\d", inner):
        return f"{quote}<{_shape(inner)}>{quote}"
    if re.fullmatch(r"[a-z][A-Za-z0-9]*(?:[-_][A-Za-z0-9]+)+", inner):
        return f"{quote}<id>{quote}"
    return match.group(0)


def _normalise_url(match: re.Match[str]) -> str:
    path = re.sub(r"\d+", "N", match.group(2) or "")
    path = _HEX.sub("<hex>", path)
    return f"{match.group(1)}{path}" + ("?<query>" if match.group(3) else "")


def _normalise_path(match: re.Match[str]) -> str:
    head = match.group(0).rstrip("/").rpartition("/")[0]
    return re.sub(r"\d+", "N", head) + "/<file>"


def _normalise_identifier(match: re.Match[str]) -> str:
    token = match.group(0)
    return token if _ENGLISH_HYPHENATED.match(token) else "<id>"


def _normalise_numbers(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        number = match.group(0)
        # HTTP / status codes carry meaning (401 vs 500 are different failures).
        if len(number) == 3 and number.isdigit() and _STATUS_CONTEXT.search(text[: match.start()]):
            return number
        return "N"

    return _NUMBER.sub(replace, text)


def message_template(message: str) -> str:
    """Normalise an exception message so reports of one defect share a template.

    Only the first line is used: later lines are typically response bodies or
    dumps whose content varies per report.
    """
    first = message.strip().split("\n", 1)[0][: MESSAGE_MAX_CHARS * 8]
    text = _URL.sub(_normalise_url, first)
    text = _PATH.sub(_normalise_path, text)
    text = _UUID.sub("<uuid>", text)
    text = _LOOSE_UUID.sub("<uuid>", text)
    text = _IDENTITY_HASH.sub("<hash>", text)
    text = _QUOTED.sub(_normalise_quoted, text)
    text = _HEX.sub("<hex>", text)
    text = _IDENTIFIER_TOKEN.sub(_normalise_identifier, text)
    text = _ENUM_VALUE.sub("<const>", text)
    text = _normalise_numbers(text)
    # Truncate only after normalising so the cut never depends on volatile values.
    return re.sub(r"\s+", " ", text).strip()[:MESSAGE_MAX_CHARS]


# --------------------------------------------------------------------------- signature


def _culprit_segment(trace: StackTrace) -> tuple[ExceptionSegment, list[Frame], list[Frame]]:
    """Pick the innermost segment that has in-app frames (the root cause usually);
    fall back to the root segment when no segment has any."""
    root = trace.root
    for index in range(len(trace.segments) - 1, -1, -1):
        frames = trace.full_frames(index)
        app, meaningful = meaningful_app_frames(frames, root.type)
        if app:
            return trace.segments[index], frames, meaningful
    return root, trace.full_frames(len(trace.segments) - 1), []


def compute_signature(trace: StackTrace) -> Signature:
    root = trace.root
    exception = root.short_type
    template = message_template(root.message)
    _segment, frames, meaningful = _culprit_segment(trace)

    path = _dedupe([normalise_symbol(frame.symbol) for frame in meaningful])
    if meaningful:
        culprit = meaningful[0]
        culprit_name = normalise_symbol(culprit.symbol)
        if exception in RESOURCE_EXHAUSTION:
            location = normalise_symbol(culprit.class_name)
        else:
            location = culprit_name
    else:
        # No in-app frames at all: the top library frames are the best location we have.
        top = _dedupe([normalise_symbol(frame.symbol) for frame in frames])[:3]
        location = "~lib:" + ">".join(top)
        culprit_name = top[0] if top else "<unknown>"
    return Signature(exception, template, location, path, culprit_name)


def short_symbol(symbol: str) -> str:
    """``com.example.app.feed.FeedAdapter.bind`` -> ``FeedAdapter.bind``."""
    parts = symbol.split(".")
    for index, part in enumerate(parts):
        if part[:1].isupper():
            return ".".join(parts[index:])
    return ".".join(parts[-2:])
