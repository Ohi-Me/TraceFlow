"""Builders for synthetic report files used across the tests."""

from __future__ import annotations

import itertools

_counter = itertools.count(1)

NPE_FEED = """java.lang.NullPointerException: Attempt to invoke virtual method 'java.lang.String com.example.app.model.Author.getName()' on a null object reference
\tat com.example.app.feed.FeedAdapter.bindEntry(FeedAdapter.kt:{line})
\tat com.example.app.feed.FeedAdapter.onBindViewHolder(FeedAdapter.kt:61)
\tat androidx.recyclerview.widget.RecyclerView$Adapter.onBindViewHolder(RecyclerView.java:7248)
\tat android.os.Looper.loop(Looper.java:289)"""

NAN_CHART = """java.lang.IllegalArgumentException: Cannot round NaN value.
\tat kotlin.math.MathKt__MathJVMKt.roundToInt(MathJVM.kt:1166)
\tat com.example.app.insights.MoodChart.drawAverage(MoodChart.kt:{line})
\tat com.example.app.insights.MoodChart.onDraw(MoodChart.kt:61)
\tat android.view.Choreographer.doFrame(Choreographer.java:1207)"""

SYNC_TIMEOUT = """java.net.SocketTimeoutException: timeout
\tat okio.SocketAsyncTimeout.newTimeoutException(JvmOkio.kt:132)
\tat com.example.app.sync.SyncClient.push(SyncClient.kt:{line})
\tat com.example.app.sync.SyncWorker.doWork(SyncWorker.kt:40)
\tat kotlinx.coroutines.DispatchedTask.run(DispatchedTask.kt:102)"""


def report(
    trace: str,
    *,
    report_id: str | None = None,
    time: str = "2026-11-02T09:23:00Z",
    release: str = "4.1.0",
    user: str | None = "u_1",
    device: str = "Pixel 8 (Android 15)",
    crashed: str = "yes",
    line: int = 100,
) -> str:
    report_id = report_id or f"r_t{next(_counter):05d}"
    lines = [f"=== report {report_id} ===", f"time: {time}", f"release: {release}"]
    if user is not None:
        lines.append(f"user: {user}")
    lines += [f"device: {device}", f"crashed: {crashed}", "", trace.format(line=line)]
    return "\n".join(lines) + "\n"


def file_of(*reports: str) -> str:
    return "\n".join(reports)
