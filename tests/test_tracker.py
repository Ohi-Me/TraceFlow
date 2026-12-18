import os
import tempfile
import unittest

from traceflow.tracker import AlreadyProcessed, Tracker, status_for

from helpers import NAN_CHART, NPE_FEED, SYNC_TIMEOUT, file_of, report


def statuses(tracker: Tracker) -> dict[str, str]:
    return {issue["title"].split(" in ")[1].split(":")[0]: issue["status"] for issue in tracker.issues()}


class StatusTest(unittest.TestCase):
    def test_status_rules(self):
        self.assertEqual(status_for({3}, 3), "new")
        self.assertEqual(status_for({2, 3}, 3), "ongoing")
        self.assertEqual(status_for({1, 3}, 3), "back")
        self.assertEqual(status_for({1, 2}, 3), "quiet")

    def test_readme_example_lifecycle(self):
        """Section 6 of the assignment: A = NaN in the mood chart, B = sync timeout."""
        t = Tracker(":memory:")
        weeks = [
            [report(NAN_CHART, report_id="r_01", line=102)],
            [report(NAN_CHART, report_id="r_02", line=102), report(SYNC_TIMEOUT, report_id="r_03", line=88)],
            [report(SYNC_TIMEOUT, report_id="r_04", line=88)],
            [report(NAN_CHART, report_id="r_05", line=102)],
        ]
        expected = [
            {"MoodChart.drawAverage": "new"},
            {"MoodChart.drawAverage": "ongoing", "SyncClient.push": "new"},
            {"MoodChart.drawAverage": "quiet", "SyncClient.push": "ongoing"},
            {"MoodChart.drawAverage": "back", "SyncClient.push": "quiet"},
        ]
        ids = None
        for n, (week, want) in enumerate(zip(weeks, expected), 1):
            t.ingest_text(f"week{n}.txt", file_of(*week))
            self.assertEqual(statuses(t), want, f"after week {n}")
            current = {i["title"].split(" in ")[1].split(":")[0]: i["id"] for i in t.issues()}
            if ids:
                for name, issue_id in ids.items():
                    self.assertEqual(current[name], issue_id, "issue IDs must never change")
            ids = current


class IngestTest(unittest.TestCase):
    def setUp(self):
        self.t = Tracker(":memory:")

    def test_summary_counts_and_duplicates_across_files(self):
        r1 = report(NPE_FEED, report_id="r_a")
        first = self.t.ingest_text("w1.txt", file_of(r1, r1, report(NPE_FEED, report_id="r_b"), "=== report ===\ntime: x\n"))
        self.assertEqual((first.added, first.duplicates, first.invalid), (2, 1, 1))
        second = self.t.ingest_text("w2.txt", file_of(report(NPE_FEED, report_id="r_a"), report(NPE_FEED, report_id="r_c")))
        self.assertEqual((second.added, second.duplicates, second.invalid), (1, 1, 0))

    def test_invalid_first_copy_does_not_block_a_later_valid_copy(self):
        truncated = "=== report r_x ===\ntime: 2026-11-03T16:24:0"
        result = self.t.ingest_text("w1.txt", file_of(truncated, report(NPE_FEED, report_id="r_x")))
        self.assertEqual((result.added, result.duplicates, result.invalid), (1, 0, 1))

    def test_invalid_and_duplicates_are_excluded_from_issues(self):
        self.t.ingest_text("w1.txt", file_of(report(NPE_FEED, report_id="r_a"), report(NPE_FEED, report_id="r_a", user="u_other")))
        [issue] = self.t.issues()
        self.assertEqual((issue["reports"], issue["users"]), (1, 1))

    def test_cumulative_statistics(self):
        self.t.ingest_text("w1.txt", file_of(
            report(NPE_FEED, user="u_1", time="2026-11-02T10:00:00Z", release="4.1.0"),
            report(NPE_FEED, user=None, time="2026-11-03T10:00:00Z", release="4.1.0"),
        ))
        self.t.ingest_text("w2.txt", file_of(
            report(NPE_FEED, user="u_1", time="2026-11-10T10:00:00Z", release="4.2.0", line=140),
            report(NPE_FEED, user="u_2", time="2026-11-09T10:00:00Z", release="4.2.0", crashed="no"),
        ))
        [issue] = self.t.issues()
        self.assertEqual(issue["reports"], 4)
        self.assertEqual(issue["users"], 2, "anonymous reports count as reports, not users")
        self.assertEqual(issue["first_seen"], "2026-11-02T10:00:00Z")
        self.assertEqual(issue["last_seen"], "2026-11-10T10:00:00Z")
        self.assertEqual(issue["releases"], ["4.1.0", "4.2.0"])
        self.assertEqual(issue["status"], "ongoing")
        self.assertEqual([w["reports"] for w in issue["weekly"]], [2, 2])
        detail = self.t.issue(issue["id"])
        self.assertEqual(detail["example"]["time"], "2026-11-10T10:00:00Z")
        self.assertEqual(self.t.reports(issue["id"])["total"], 4)

    def test_same_file_twice_is_refused_unless_forced(self):
        text = file_of(report(NPE_FEED, report_id="r_a"))
        self.t.ingest_text("w1.txt", text)
        with self.assertRaises(AlreadyProcessed):
            self.t.ingest_text("copy.txt", text)
        forced = self.t.ingest_text("copy.txt", text, force=True)
        self.assertEqual((forced.added, forced.duplicates), (0, 1))

    def test_ranking_prefers_people_hurt_now_over_report_volume(self):
        loop = [report(NAN_CHART, user="u_loop", report_id=f"r_loop{i}") for i in range(50)]
        many = [report(NPE_FEED, user=f"u_{i}", report_id=f"r_npe{i}") for i in range(10)]
        caught = [report(SYNC_TIMEOUT, user=f"u_c{i}", report_id=f"r_sync{i}", crashed="no") for i in range(12)]
        self.t.ingest_text("w1.txt", file_of(*loop, *many, *caught))
        order = [i["title"].split(" in ")[1].split(":")[0] for i in self.t.issues()]
        # 10 crashing users > 12 caught-only users (weighted 0.25) > 1 user crash-looping 50 times.
        self.assertEqual(order, ["FeedAdapter.bindEntry", "SyncClient.push", "MoodChart.drawAverage"])

    def test_quiet_issues_rank_last(self):
        self.t.ingest_text("w1.txt", file_of(*[report(NPE_FEED, user=f"u_{i}") for i in range(30)]))
        self.t.ingest_text("w2.txt", file_of(report(NAN_CHART, user="u_x")))
        self.assertEqual([i["status"] for i in self.t.issues()], ["new", "quiet"])

    def test_reset_clears_everything_and_ids_are_reproducible(self):
        text = file_of(report(NPE_FEED, report_id="r_a"), report(NAN_CHART, report_id="r_b"))
        self.t.ingest_text("w1.txt", text)
        before = sorted(i["id"] for i in self.t.issues())
        self.t.reset()
        self.assertEqual(self.t.issues(), [])
        self.assertEqual(self.t.files(), [])
        self.t.ingest_text("w1.txt", text)
        self.assertEqual(sorted(i["id"] for i in self.t.issues()), before)

    def test_rename_in_new_release_keeps_issue_id(self):
        old = """java.lang.IllegalStateException: Draft 9f1c2d3e-aaaa-4bbb-8ccc-1234567890ab already committed
\tat com.example.app.editor.DraftStore.autosave(DraftStore.kt:73)
\tat com.example.app.editor.EditorViewModel$onTextChanged$1.invokeSuspend(EditorViewModel.kt:96)"""
        new = """java.lang.IllegalStateException: Draft 1d2c3b4a-0000-4111-8222-ba0987654321 already committed
\tat com.example.app.editor.DraftRepository.persistDraft(DraftRepository.kt:78)
\tat com.example.app.editor.EditorViewModel$onTextChanged$2.invokeSuspend(EditorViewModel.kt:101)"""
        self.t.ingest_text("w1.txt", file_of(report(old, release="4.2.0")))
        [before] = self.t.issues()
        result = self.t.ingest_text("w2.txt", file_of(report(new, release="4.3.0")))
        self.assertEqual(result.linked_signatures, 1)
        [after] = self.t.issues()
        self.assertEqual(after["id"], before["id"])
        self.assertEqual(after["status"], "ongoing")
        self.assertIn("DraftRepository.persistDraft", after["title"])


class PersistenceTest(unittest.TestCase):
    def test_state_survives_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "state.db")
            t = Tracker(path)
            t.ingest_text("w1.txt", file_of(report(NPE_FEED, report_id="r_a")))
            t.close()
            t = Tracker(path)
            result = t.ingest_text("w2.txt", file_of(report(NPE_FEED, report_id="r_a"), report(NPE_FEED, report_id="r_b")))
            self.assertEqual((result.added, result.duplicates), (1, 1))
            self.assertEqual(t.issues()[0]["status"], "ongoing")
            t.close()


if __name__ == "__main__":
    unittest.main()
