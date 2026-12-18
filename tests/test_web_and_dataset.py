import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from traceflow.cli import DATA_DIR, ensure_sample_data
from traceflow.web.server import App, make_handler

from helpers import NPE_FEED, file_of, report

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))


class WebApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.app = App(os.path.join(cls.tmp.name, "state.db"))
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.app))
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.app.tracker.close()
        cls.tmp.cleanup()

    def call(self, path, data=None):
        request = urllib.request.Request(self.base + path, data=data, method="POST" if data is not None else "GET")
        try:
            with urllib.request.urlopen(request) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read())

    def test_upload_list_detail_reports_and_reset(self):
        self.call("/api/reset", b"")
        body = file_of(report(NPE_FEED, report_id="r_w1"), report(NPE_FEED, report_id="r_w2", user="u_2")).encode()
        status, out = self.call("/api/ingest?name=week1.txt", body)
        self.assertEqual(status, 200)
        self.assertEqual(out["result"]["added"], 2)
        status, issues = self.call("/api/issues")
        self.assertEqual(len(issues), 1)
        issue_id = issues[0]["id"]
        status, detail = self.call(f"/api/issues/{issue_id}")
        self.assertEqual(detail["users"], 2)
        status, page = self.call(f"/api/issues/{issue_id}/reports?limit=1")
        self.assertEqual((page["total"], len(page["items"])), (2, 1))
        status, _ = self.call("/api/ingest?name=again.txt", body)
        self.assertEqual(status, 409, "identical content is refused")
        status, state = self.call("/api/reset", b"")
        self.assertEqual(state["files"], [])

    def test_unknown_issue_is_404_and_static_index_served(self):
        status, _ = self.call("/api/issues/CR-NOPE")
        self.assertEqual(status, 404)
        with urllib.request.urlopen(self.base + "/") as response:
            self.assertIn(b"TraceFlow", response.read())


@unittest.skipUnless(os.path.exists(os.path.join(DATA_DIR, "sample-data.zip")), "sample data not available")
class SampleDatasetTest(unittest.TestCase):
    """Regression guard on the supplied data (numbers documented in DESIGN.md)."""

    def test_labelled_sample_grouping(self):
        ensure_sample_data()
        from evaluate import score

        from traceflow.fingerprint import compute_signature
        from traceflow.reports import Report, parse_reports, read_lines

        labels, predicted = [], []
        for item in parse_reports(read_lines(os.path.join(DATA_DIR, "labelled-sample.txt"))):
            if isinstance(item, Report):
                labels.append(item.extra["issue_id"])
                predicted.append(compute_signature(item.trace).key)
        result = score(labels, predicted)
        self.assertGreaterEqual(result["pairwise_precision"], 0.99)
        self.assertGreaterEqual(result["pairwise_recall"], 0.99)

    def test_four_weeks_end_to_end(self):
        from traceflow.tracker import Tracker

        t = Tracker(":memory:")
        summaries = [t.ingest_path(path) for path in ensure_sample_data()]
        self.assertEqual([s.invalid for s in summaries], [19, 19, 19, 19])
        self.assertTrue(all(s.duplicates > 0 for s in summaries))
        issues = t.issues()
        by_title = {i["title"].split(":")[0]: i for i in issues}
        self.assertEqual(by_title["NullPointerException in ThemeManager.apply"]["status"], "ongoing")
        self.assertEqual(by_title["IllegalArgumentException in EntryType$Companion.fromString"]["status"], "quiet")
        # The FeedAdapter crash survives the 4.3.0 refactor as one issue.
        feed = next(i for i in issues if "FeedAdapter" in i["title"])
        self.assertEqual(feed["signatures"], 2)
        self.assertEqual(feed["releases"], ["4.1.0", "4.2.0", "4.3.0", "4.4.0"])
        self.assertEqual(issues[0]["id"], feed["id"])


if __name__ == "__main__":
    unittest.main()
