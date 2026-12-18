import unittest

from traceflow.fingerprint import compute_signature, message_template
from traceflow.identity import KnownSignature, find_link
from traceflow.stacktrace import parse_stacktrace


def sig(text: str):
    return compute_signature(parse_stacktrace(text))


def trace(exc: str, *frames: str) -> str:
    return exc + "\n" + "\n".join(f"\tat {f}" for f in frames)


class MessageTemplateTest(unittest.TestCase):
    def test_volatile_values_are_replaced(self):
        cases = [
            ("Draft 9f1c2d3e-aaaa-4bbb-8ccc-1234567890ab already committed", "Draft 1d2c3b4a-0000-4111-8222-ba0987654321 already committed"),
            ("length=38; index=41", "length=2; index=9"),
            ("Unknown entry type: CHECKLIST", "Unknown entry type: VIDEO"),
            ("No prompt pack quiet-letters for locale pt_BR", "No prompt pack brave-wins for locale en_GB"),
            ('Key "tag-family" was already used.', 'Key "tag-work" was already used.'),
            ("/data/user/0/com.x/files/a/1b2c3d4e-0000-1111-2222-333344445555.jpg: open failed: ENOENT",
             "/data/user/0/com.x/files/a/9f9f9f9f-0000-1111-2222-333344445555.png: open failed: ENOENT"),
            ("ViewHolder{b1ecd7c position=18} adapter:com.x.FeedAdapter@9f82c9b", "ViewHolder{7174048 position=3} adapter:com.x.FeedAdapter@0ea8384"),
            ("HTTP 500 for GET https://api.x.app/v2/entries?since=1730598797&cursor=9d4251", "HTTP 500 for GET https://api.x.app/v2/entries?since=1&cursor=ab"),
        ]
        for a, b in cases:
            self.assertEqual(message_template(a), message_template(b), (a, b))

    def test_meaningful_differences_survive(self):
        # Date shape tells two different bad data sources apart.
        self.assertNotEqual(
            message_template("Text '2026-11-15T13:03:20' could not be parsed at index 19"),
            message_template("Text '09/11/2023' could not be parsed at index 0"),
        )
        # HTTP status and endpoint are kept.
        self.assertNotEqual(message_template("HTTP 401 for GET https://api.x.app/v2/me"),
                            message_template("HTTP 500 for GET https://api.x.app/v2/me"))
        self.assertNotEqual(message_template("HTTP 500 for GET https://api.x.app/v2/me"),
                            message_template("HTTP 500 for GET https://api.x.app/v2/entries"))
        # Plain English hyphenation is not mistaken for data.
        self.assertIn("non-null", message_template("Parameter specified as non-null is null: method a.B.c, parameter p"))

    def test_only_first_line_and_stable_truncation(self):
        long_a = "x " * 300 + "123"
        long_b = "x " * 300 + "99999999"
        self.assertEqual(message_template(long_a), message_template(long_b))
        self.assertEqual(message_template('HTTP 500\n{"request_id":"1"}'), message_template('HTTP 500\n{"request_id":"2"}'))


class SignatureTest(unittest.TestCase):
    def test_line_numbers_do_not_matter(self):
        a = sig(trace("java.lang.IllegalStateException: boom", "com.x.feed.Feed.bind(Feed.kt:10)", "com.x.Main.run(Main.kt:1)"))
        b = sig(trace("java.lang.IllegalStateException: boom", "com.x.feed.Feed.bind(Feed.kt:99)", "com.x.Main.run(Main.kt:7)"))
        self.assertEqual(a.key, b.key)

    def test_wrapped_error_groups_with_unwrapped_root_cause(self):
        bare = sig(trace("java.lang.IllegalArgumentException: Unknown entry type: VOICE",
                         "com.x.model.EntryType$Companion.fromString(EntryType.kt:30)", "com.x.entry.EntryActivity.onCreate(EntryActivity.kt:41)"))
        wrapped = sig(
            "java.lang.RuntimeException: Unable to start activity ComponentInfo{com.x/com.x.entry.EntryActivity}: java.lang.IllegalArgumentException: Unknown entry type: VIDEO\n"
            "\tat android.app.ActivityThread.performLaunchActivity(ActivityThread.java:3645)\n"
            "Caused by: java.lang.IllegalArgumentException: Unknown entry type: VIDEO\n"
            "\tat com.x.model.EntryType$Companion.fromString(EntryType.kt:31)\n"
            "\tat com.x.entry.EntryActivity.onCreate(EntryActivity.kt:44)\n"
            "\t... 1 more")
        self.assertEqual(bare.key, wrapped.key)

    def test_exception_type_is_part_of_identity(self):
        npe = sig(trace("java.lang.NullPointerException", "com.x.sync.SyncWorker.mergeRemote(SyncWorker.kt:127)"))
        iae = sig(trace("java.lang.IllegalArgumentException: Required value was null.", "com.x.sync.SyncWorker.mergeRemote(SyncWorker.kt:158)"))
        self.assertNotEqual(npe.key, iae.key)

    def test_accessor_relays_to_its_caller(self):
        """lateinit accessed too early: the bug is in the lifecycle method that used it."""
        def access(caller):
            return sig(trace("kotlin.UninitializedPropertyAccessException: lateinit property binding has not been initialized",
                             "kotlin.jvm.internal.Intrinsics.throwUninitializedPropertyAccessException(Intrinsics.java:128)",
                             "com.x.ui.BaseFragment.getBinding(BaseFragment.kt:22)", caller))
        profile = access("com.x.profile.ProfileFragment.onDestroyView(ProfileFragment.kt:140)")
        search = access("com.x.search.SearchFragment.onResume(SearchFragment.kt:77)")
        self.assertNotEqual(profile.key, search.key)
        self.assertEqual(profile.culprit_frame, "com.x.profile.ProfileFragment.onDestroyView")

    def test_generated_code_and_exception_factories_are_skipped(self):
        dao = sig(trace("android.database.sqlite.SQLiteDatabaseLockedException: database is locked (code 5 SQLITE_BUSY)",
                        "android.database.sqlite.SQLiteConnection.nativeExecute(Native Method)",
                        "com.x.data.EntryDao_Impl.insert(EntryDao_Impl.java:88)", "com.x.data.EntryRepository.save(EntryRepository.kt:40)",
                        "com.x.sync.SyncWorker.applyRemote(SyncWorker.kt:10)"))
        dao2 = sig(trace("android.database.sqlite.SQLiteDatabaseLockedException: database is locked (code 5 SQLITE_BUSY)",
                         "com.x.data.EntryDao_Impl.update(EntryDao_Impl.java:120)", "com.x.data.EntryRepository.save(EntryRepository.kt:40)",
                         "com.x.editor.EditorViewModel$onSave$1.invokeSuspend(EditorViewModel.kt:9)"))
        self.assertEqual(dao.key, dao2.key)
        api = sig(trace("com.x.net.ApiException: HTTP 401 for GET https://api.x.app/v2/me",
                        "com.x.net.ApiException$Companion.from(ApiException.kt:19)", "com.x.net.ApiClient.check(ApiClient.kt:71)"))
        self.assertEqual(api.culprit_frame, "com.x.net.ApiClient.check")

    def test_utility_helpers_are_skipped(self):
        s = sig(trace("java.time.format.DateTimeParseException: Text '09/11/2023' could not be parsed at index 0",
                      "java.time.Instant.parse(Instant.java:404)", "com.x.util.Dates.parseInstant(Dates.kt:22)",
                      "com.x.util.Dates.parse(Dates.kt:15)", "com.x.backup.BackupImporter.readEntries(BackupImporter.kt:140)"))
        self.assertEqual(s.culprit_frame, "com.x.backup.BackupImporter.readEntries")

    def test_out_of_memory_is_grouped_by_class(self):
        def oom(*frames):
            return sig(trace("java.lang.OutOfMemoryError: Failed to allocate a 41551771 byte allocation with 2923113 free bytes", *frames))
        a = oom("java.util.Arrays.copyOf(Arrays.java:3587)", "com.x.image.ImageLoader.readAll(ImageLoader.kt:172)", "com.x.image.ImageLoader.decode(ImageLoader.kt:96)")
        b = oom("android.graphics.Bitmap.createBitmap(Bitmap.java:1)", "com.x.image.ImageLoader.scale(ImageLoader.kt:210)", "com.x.image.ImageLoader.decode(ImageLoader.kt:99)")
        self.assertEqual(a.key, b.key)

    def test_recursion_is_collapsed(self):
        frames = ["com.x.tags.TagTree.visit(TagTree.kt:40)", "com.x.tags.TagTree.flatten(TagTree.kt:20)"]
        deep = sig(trace("java.lang.StackOverflowError: stack size 8192KB", *(frames * 50)))
        shallow = sig(trace("java.lang.StackOverflowError: stack size 1024KB", *(frames * 7)))
        self.assertEqual(deep.key, shallow.key)
        self.assertEqual(deep.path, ("com.x.tags.TagTree.visit", "com.x.tags.TagTree.flatten"))

    def test_no_app_frames_falls_back_to_library_frames(self):
        a = sig(trace("com.squareup.moshi.JsonDataException: Expected BEGIN_OBJECT but was STRING at path $.entries[3].mood",
                      "com.squareup.moshi.JsonUtf8Reader.beginObject(JsonUtf8Reader.java:174)"))
        b = sig(trace("com.squareup.moshi.JsonDataException: Expected BEGIN_OBJECT but was STRING at path $.entries[0].mood",
                      "com.squareup.moshi.JsonUtf8Reader.beginObject(JsonUtf8Reader.java:181)"))
        self.assertEqual(a.key, b.key)
        self.assertTrue(a.location.startswith("~lib:"))

    def test_compiler_lambda_indices_are_ignored(self):
        a = sig(trace("java.lang.IllegalStateException: x", "com.x.editor.EditorViewModel$onTextChanged$1.invokeSuspend(EditorViewModel.kt:96)"))
        b = sig(trace("java.lang.IllegalStateException: x", "com.x.editor.EditorViewModel$onTextChanged$2.invokeSuspend(EditorViewModel.kt:96)"))
        self.assertEqual(a.key, b.key)


class IdentityLinkTest(unittest.TestCase):
    MESSAGE = "Draft <uuid> already committed"

    def known(self, path, releases=("4.1.0", "4.2.0"), template=MESSAGE, exception="IllegalStateException"):
        return KnownSignature("old", "CR-OLD", exception, template, path[0], tuple(path), frozenset(releases))

    def test_renamed_class_and_method_in_a_new_release(self):
        old = self.known(["com.x.editor.DraftStore.autosave", "com.x.editor.EditorViewModel$onTextChanged$N.invokeSuspend"])
        link = find_link("IllegalStateException", self.MESSAGE, "com.x.editor.DraftRepository.persistDraft",
                         ("com.x.editor.DraftRepository.persistDraft", "com.x.editor.EditorViewModel$onTextChanged$N.invokeSuspend"),
                         frozenset({"4.3.0"}), [old])
        self.assertIsNotNone(link)
        self.assertEqual(link.issue_id, "CR-OLD")

    def test_extracted_method_keeps_old_culprit_on_stack(self):
        template = "Attempt to invoke virtual method 'java.lang.String com.x.Author.getName()' on a null object reference"
        old = self.known(["com.x.feed.FeedAdapter.bindEntry", "com.x.feed.FeedAdapter.onBindViewHolder"], template=template,
                         exception="NullPointerException")
        link = find_link("NullPointerException", template, "com.x.feed.FeedAdapter.bindAuthor",
                         ("com.x.feed.FeedAdapter.bindAuthor", "com.x.feed.FeedAdapter.bindEntry", "com.x.feed.FeedAdapter.onBindViewHolder"),
                         frozenset({"4.3.0"}), [old])
        self.assertIsNotNone(link)

    def test_code_paths_seen_in_the_same_release_stay_apart(self):
        old = self.known(["com.x.editor.DraftStore.autosave", "com.x.editor.EditorViewModel$onTextChanged$N.invokeSuspend"])
        link = find_link("IllegalStateException", self.MESSAGE, "com.x.editor.DraftRepository.persistDraft",
                         ("com.x.editor.DraftRepository.persistDraft", "com.x.editor.EditorViewModel$onTextChanged$N.invokeSuspend"),
                         frozenset({"4.2.0"}), [old])
        self.assertIsNone(link)

    def test_generic_message_needs_real_stack_overlap(self):
        old = self.known(["com.x.sync.SyncWorker.mergeRemote", "com.x.sync.SyncWorker.doWork"], template="", exception="NullPointerException")
        link = find_link("NullPointerException", "", "com.x.sync.SyncWorker.applyRemote",
                         ("com.x.sync.SyncWorker.applyRemote", "com.x.sync.SyncWorker.doWork"), frozenset({"4.3.0"}), [old])
        self.assertIsNone(link)

    def test_different_exception_never_links(self):
        old = self.known(["com.x.sync.SyncWorker.mergeRemote", "com.x.sync.SyncWorker.doWork"], template="", exception="NullPointerException")
        link = find_link("IllegalArgumentException", "", "com.x.sync.SyncWorker.mergeRemote",
                         ("com.x.sync.SyncWorker.mergeRemote", "com.x.sync.SyncWorker.doWork"), frozenset({"4.3.0"}), [old])
        self.assertIsNone(link)

    def test_message_variant_with_one_unnormalised_word(self):
        old = KnownSignature("old", "CR-OLD", "IllegalStateException", "No theme named Midnight for this device",
                             "com.x.ui.Theme.apply", ("com.x.ui.Theme.apply",), frozenset({"4.1.0"}))
        link = find_link("IllegalStateException", "No theme named Sunrise for this device", "com.x.ui.Theme.apply",
                         ("com.x.ui.Theme.apply",), frozenset({"4.1.0"}), [old])
        self.assertIsNotNone(link)
        self.assertIsNone(find_link("IllegalStateException", "Text '<N/N/N>' could not be parsed at index N", "com.x.ui.Theme.apply",
                                    ("com.x.ui.Theme.apply",), frozenset({"4.1.0"}),
                                    [KnownSignature("o", "CR-O", "IllegalStateException", "Text '<N-N-NTN:N:N>' could not be parsed at index N",
                                                    "com.x.ui.Theme.apply", ("com.x.ui.Theme.apply",), frozenset({"4.1.0"}))]))


if __name__ == "__main__":
    unittest.main()
