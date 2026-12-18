import unittest

from traceflow.reports import InvalidReport, Report, parse_reports, parse_time
from traceflow.stacktrace import parse_stacktrace

from helpers import NAN_CHART, file_of, report


def parse(text: str):
    return list(parse_reports(text.splitlines()))


class ReportValidationTest(unittest.TestCase):
    def test_valid_report(self):
        [item] = parse(report(NAN_CHART, report_id="r_166d8905"))
        self.assertIsInstance(item, Report)
        self.assertEqual(item.id, "r_166d8905")
        self.assertEqual(item.release, "4.1.0")
        self.assertTrue(item.crashed)
        self.assertEqual(item.time_iso, "2026-11-02T09:23:00Z")
        self.assertEqual(item.trace.root.type, "java.lang.IllegalArgumentException")

    def test_user_is_optional(self):
        [item] = parse(report(NAN_CHART, user=None))
        self.assertIsInstance(item, Report)
        self.assertIsNone(item.user)

    def test_crashed_no_means_caught(self):
        [item] = parse(report(NAN_CHART, crashed="no"))
        self.assertFalse(item.crashed)

    def test_each_required_field_is_enforced(self):
        for field in ("time", "release", "device", "crashed"):
            text = "\n".join(line for line in report(NAN_CHART).splitlines() if not line.startswith(field + ":"))
            [item] = parse(text)
            self.assertIsInstance(item, InvalidReport, field)
            self.assertIn(f"missing '{field}'", item.reasons)

    def test_empty_field_value_is_missing(self):
        [item] = parse(report(NAN_CHART, release=""))
        self.assertIsInstance(item, InvalidReport)

    def test_missing_or_malformed_header(self):
        for header in ("=== report  ===", "=== report ==="):
            text = header + "\n" + "\n".join(report(NAN_CHART).splitlines()[1:])
            [item] = parse(text)
            self.assertIsInstance(item, InvalidReport)
            self.assertIsNone(item.id)

    def test_bad_timestamps_are_invalid(self):
        for value in ("yesterday", "2026-11-03T16:24:0", "2", "2026-11-02"):
            [item] = parse(report(NAN_CHART, time=value))
            self.assertIsInstance(item, InvalidReport, value)

    def test_timestamp_with_offset_is_normalised_to_utc(self):
        self.assertEqual(parse_time("2026-11-02T10:00:00+05:30").strftime("%H:%M"), "04:30")

    def test_stack_trace_required(self):
        text = "=== report r_x ===\ntime: 2026-11-02T09:23:00Z\nrelease: 4.1.0\ndevice: Pixel\ncrashed: yes\n\n"
        [item] = parse(text)
        self.assertIsInstance(item, InvalidReport)
        html = text + "<html><body><h1>502 Bad Gateway</h1></body></html>\n"
        [item] = parse(html)
        self.assertIsInstance(item, InvalidReport)

    def test_truncated_report_does_not_swallow_the_next(self):
        truncated = "=== report r_cut ===\ntime: 2026-11-03T16:24:0"
        items = parse(file_of(truncated, report(NAN_CHART, report_id="r_ok")))
        self.assertEqual([type(i).__name__ for i in items], ["InvalidReport", "Report"])
        self.assertEqual(items[1].id, "r_ok")

    def test_garbage_before_first_header_is_one_invalid_block(self):
        items = parse("random preamble\n" + report(NAN_CHART))
        self.assertEqual([type(i).__name__ for i in items], ["InvalidReport", "Report"])

    def test_crlf_and_extra_fields(self):
        text = report(NAN_CHART).replace("crashed: yes", "crashed: yes\nissue_id: issue-26").replace("\n", "\r\n")
        [item] = parse(text)
        self.assertIsInstance(item, Report)
        self.assertEqual(item.extra["issue_id"], "issue-26")

    def test_arbitrary_garbage_never_raises(self):
        import random

        rng = random.Random(7)
        alphabet = "=report: \n\tat()Caused by...0123456789abcXYZ"
        for _ in range(300):
            blob = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 400)))
            list(parse_reports(blob.splitlines()))


class StackTraceTest(unittest.TestCase):
    WRAPPED = """java.lang.RuntimeException: Sync failed for 30 entries
\tat com.example.app.sync.SyncWorker.doWork(SyncWorker.kt:44)
\tat kotlinx.coroutines.DispatchedTask.run(DispatchedTask.kt:121)
Caused by: java.io.IOException: unexpected end of stream
\tat okhttp3.internal.http1.Http1ExchangeCodec.readResponseHeaders(Http1ExchangeCodec.kt:176)
\tat com.example.app.net.ApiClient.execute(ApiClient.kt:47)
\t... 2 more
Caused by: java.net.SocketException: Socket closed
\tat java.net.SocketInputStream.read(SocketInputStream.java:187)
\t... 3 more"""

    def test_cause_chain_and_root(self):
        trace = parse_stacktrace(self.WRAPPED)
        self.assertEqual([s.short_type for s in trace.segments], ["RuntimeException", "IOException", "SocketException"])
        self.assertEqual(trace.root.message, "Socket closed")

    def test_elided_frames_are_restored_from_enclosing_trace(self):
        trace = parse_stacktrace(self.WRAPPED)
        root_frames = [f.symbol for f in trace.full_frames(2)]
        self.assertEqual(root_frames[0], "java.net.SocketInputStream.read")
        # "... 3 more" pulls the last three frames of the IOException's full stack.
        self.assertIn("com.example.app.net.ApiClient.execute", root_frames)
        self.assertIn("com.example.app.sync.SyncWorker.doWork", root_frames)

    def test_multiline_message_and_suppressed(self):
        text = """com.example.app.net.ApiException: HTTP 500 for GET https://api.example.com/v2/entries
{"error":"internal"}
\tat com.example.app.net.ApiClient.check(ApiClient.kt:71)
\tSuppressed: java.io.IOException: write failed: ENOSPC
\t\tat java.io.FileOutputStream.write(FileOutputStream.java:1)"""
        trace = parse_stacktrace(text)
        self.assertEqual(len(trace.segments), 1)
        self.assertIn('{"error":"internal"}', trace.root.message)
        self.assertEqual(trace.root.suppressed[0].short_type, "IOException")
        self.assertEqual(len(trace.root.frames), 1)

    def test_frame_parts(self):
        frame = parse_stacktrace("E: x\n\tat com.a.B$C.run(B.kt:12)").root.frames[0]
        self.assertEqual((frame.class_name, frame.method, frame.file, frame.line), ("com.a.B$C", "run", "B.kt", 12))


if __name__ == "__main__":
    unittest.main()
