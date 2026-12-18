"""Ablation study: how much each fingerprinting rule contributes on a labelled file.

    python tools/ablation.py data/labelled-sample.txt

Each row disables one rule (or swaps in a naive baseline) and reports the
B-cubed / pairwise F1 against the labels.  The numbers back DESIGN.md.
"""

from __future__ import annotations

import os
import sys
from contextlib import contextmanager

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from traceflow import fingerprint as fp  # noqa: E402
from traceflow.reports import Report, parse_reports, read_lines  # noqa: E402
from evaluate import score  # noqa: E402


@contextmanager
def patched(obj, name, value):
    original = getattr(obj, name)
    setattr(obj, name, value)
    try:
        yield
    finally:
        setattr(obj, name, original)


def naive_top_frame(trace):
    seg = trace.segments[0]
    top = seg.frames[0] if seg.frames else None
    return f"{seg.type}|{seg.message}|{top.symbol}:{top.location}" if top else seg.type


def naive_type_and_top_app_frame(trace):
    seg = trace.segments[0]
    app = [f for f in seg.frames if not fp.is_library(f)]
    return f"{seg.short_type}|{app[0].symbol if app else ''}"


def outer_exception_signature(trace):
    """Our pipeline, but fingerprinting the outermost exception instead of the root cause."""
    from traceflow.stacktrace import StackTrace
    return fp.compute_signature(StackTrace(trace.segments[:1])).key


def main(path: str) -> None:
    reports = [r for r in parse_reports(read_lines(path)) if isinstance(r, Report) and "issue_id" in r.extra]
    labels = [r.extra["issue_id"] for r in reports]

    def run(name, keyfn):
        result = score(labels, [keyfn(r.trace) for r in reports])
        print(f"| {name:<58} | {result['groups']:>6} | {result['bcubed_precision']:.3f} | {result['bcubed_recall']:.3f} "
              f"| {result['bcubed_f1']:.3f} | {result['pairwise_f1']:.3f} |")

    print(f"| {'variant':<58} | groups | B3 P  | B3 R  | B3 F1 | pair F1 |")
    print("|" + "-" * 60 + "|--------|-------|-------|-------|---------|")
    full = lambda t: fp.compute_signature(t).key  # noqa: E731
    run("TraceFlow (all rules)", full)
    run("baseline: raw message + top frame with line number", naive_top_frame)
    run("baseline: exception type + top in-app frame", naive_type_and_top_app_frame)
    run("- root cause (fingerprint outermost exception)", outer_exception_signature)
    with patched(fp, "is_relay_frame", lambda frame, callee, exc: False):
        run("- relay-frame skipping (helpers, accessors, generated)", full)
    with patched(fp, "RESOURCE_EXHAUSTION", set()):
        run("- OOM grouped by class", full)
    with patched(fp, "message_template", lambda m: m.strip().split("\n")[0]):
        run("- message normalisation (raw first line)", full)
    with patched(fp, "message_template", lambda m: ""):
        run("- message entirely (type + culprit only)", full)
    with patched(fp, "_shape", lambda v: "v"):
        run("- shape of quoted values (all quoted data equal)", full)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data/labelled-sample.txt")
