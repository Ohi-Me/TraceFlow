# TraceFlow — crash report categoriser

Groups mobile crash reports into issues, tracks those issues across weekly files (`new` / `ongoing` / `back` / `quiet`), and ranks them by how many people they are hurting right now. It has a CLI and a web UI, both pure Python standard library, with **no dependencies to install**.

* **Grouping:** 100% pairwise and B-cubed F1 on the supplied `labelled-sample.txt` (37/37 issues, no false merges).**.
* **State:** SQLite, so it persists across restarts. Every file is applied in one transaction. `reset` starts from scratch.
* **Robust input:** never crashes on messy input. Invalid and duplicate reports are counted, kept out of issues, and can be inspected.

![issues](docs/screenshot-issues.jpg)

**Live Application:** [https://3-82-21-100.sslip.io/](https://3-82-21-100.sslip.io/) — Deployed on AWS EC2 and accessible through a web browser.

## Requirements

* Python **3.10+** (developed and tested on **Windows 11** with Python 3.11.9; nothing is OS-specific).
* Nothing else. No `pip install` is needed to run it. Fonts in the web UI load from Google Fonts when online and fall back to system fonts.

```bash
git clone <this repo> traceflow && cd traceflow
python --version          # 3.10 or newer ("python3" on macOS/Linux, "py" on Windows)
```

Optional: `pip install .` installs a `traceflow` command, equivalent to `python -m traceflow`.

## Run on the supplied weekly files

The sample dataset ships as `data/sample-data.zip`. Extract it into `data/` (once):

```bash
python -m traceflow sample
```

Process the weeks **in order**. After each file the program prints the file summary (reports added, duplicates, invalid) and the ranked issue list:

```bash
python -m traceflow ingest data/reports-week1.txt
python -m traceflow ingest data/reports-week2.txt
python -m traceflow ingest data/reports-week3.txt
python -m traceflow ingest data/reports-week4.txt
```

(or all at once: `python -m traceflow ingest data/reports-week1.txt data/reports-week2.txt data/reports-week3.txt data/reports-week4.txt`)

Inspect issues and their reports:

```bash
python -m traceflow issues                 # ranked list again (add --status back, --top 10, --json)
python -m traceflow show CR-945D275        # details + example stack trace + fingerprints
python -m traceflow reports CR-945D275     # every report in the issue (--limit, --offset, --all)
python -m traceflow report r_8d6f503f      # one full report
python -m traceflow files                  # processed files and their summaries
python -m traceflow rejected --file 1 -v   # invalid / duplicate reports of a file and why
```

Start from scratch (for example before running on another app's data):

```bash
python -m traceflow reset --yes
python -m traceflow ingest path/to/other-app-week1.txt
```

State lives in `.traceflow/state.db`. Use `--state PATH` (or `TRACEFLOW_STATE`) to keep separate datasets apart, e.g. `python -m traceflow --state other.db ingest ...`.

### Web UI

```bash
python -m traceflow serve            # http://127.0.0.1:8000  (--port 9000, --host 0.0.0.0)
```

Drop a weekly file onto the page, or click **Week 1 … Week 4** to process the bundled samples in order. The page shows:

* the processing summary of the latest file, with clickable duplicate and invalid counts;
* a status breakdown and a ranked issue table you can filter by status, search and sort;
* for each issue: stats, reports per file, affected releases, the fingerprints merged into it (with the reason when renamed code was matched), an example stack trace with the culprit frame highlighted, and every report, paginated, searchable and expandable to its trace.

**Reset** clears everything. The CLI and the UI share the same state file.

## What the output contains

For every issue: a stable ID (`CR-` + hash of the signature that founded it, never reassigned), a title (`ExceptionType in Class.method: message template`), its status after the latest file, cumulative report and user counts (reports without a user count as reports only), first and last report timestamps, affected releases, an example stack trace (the latest report) and access to all its reports. Per file: reports added to issues, duplicates, invalid (with reasons).

Expected summary on the sample data:

| file | blocks | added | duplicates | invalid | new issues | statuses after the file |
|---|---|---|---|---|---|---|
| week 1 | 5,598 | 5,525 | 54 | 19 | 37 | 37 new |
| week 2 | 6,365 | 6,275 | 71 | 19 | 3 (+2 renames matched) | 36 ongoing, 3 new, 1 quiet |
| week 3 | 6,343 | 6,272 | 52 | 19 | 1 | 37 ongoing, 1 new, 1 back, 2 quiet |
| week 4 | 6,433 | 6,338 | 76 | 19 | 0 | 36 ongoing, 5 quiet |

## Tests and evaluation

```bash
python -m unittest discover -s tests           # 52 tests, ~15 s (includes the 4-week end-to-end run)
python tools/evaluate.py data/labelled-sample.txt -v   # grouping accuracy vs labels
cd tools && python ablation.py ../data/labelled-sample.txt   # contribution of each rule (table in DESIGN.md)
```

The tests cover parsing and validation of messy input, fuzzed garbage, every grouping rule, rename linking and its guards, the assignment's A/B lifecycle example (statuses and stable IDs), cumulative stats, ranking, duplicates across files, persistence across restarts, reset, the web API, and regression checks on the sample data.

## Project layout

```
traceflow/
  reports.py      split files into report blocks, validate fields      (never raises)
  stacktrace.py   exception chain: Caused by, Suppressed, "... N more", multi-line messages
  fingerprint.py  signature = root exception | message template | culprit frame
  identity.py     match new signatures to existing issues after code moves / renames
  tracker.py      SQLite state, ingest (transactional), status, ranking, queries
  cli.py          command line            web/server.py + web/static/  web UI (no build step)
tests/            unittest suite           tools/  evaluate.py, ablation.py
```

## Assumptions

* **Validity:** a report needs a well-formed `=== report <ID> ===` header, non-empty `time`, `release`, `device` and `crashed`, an ISO-8601 time (`2026-11-02T09:23:00Z`; offsets accepted), `crashed` ∈ yes/no, and a stack trace with an exception line and at least one `at` frame. `user` is optional. Unknown extra fields (such as `issue_id`) are ignored.
* **Duplicates:** an ID counts as read once a *valid* report with it was accepted (in this file or an earlier one). A truncated, invalid copy therefore does not block a later complete copy; it is counted as invalid. Validity is checked first, so an invalid report is never also counted as a duplicate.
* **Re-processing the same file** (identical content) is refused with a message, because it would only produce duplicates and mark every issue quiet. `--force` (or "Process anyway" in the UI) overrides this.
* **Statuses** are relative to the order files were processed, not to timestamps inside them. "Previous file" means the file processed just before.
* **"Right now"** means the latest processed file. Trends compare it with the previous file.
* Within a file, reports are processed in timestamp order so results do not depend on line order.
* Stack traces are JVM-style (Java/Kotlin/Android), as in the specification. Any package not on the platform/library list is treated as app code, so other apps' packages work without configuration.

* the grouping rules came from inspecting the labelled sample's confusable pairs (e.g. two `getBinding` crashes that are different issues, one ImageLoader OOM with three top frames);
* each rule's contribution was measured by ablation;
* every rename link across the four weeks was reviewed by hand;
* the test suite caught one real bug (a header regex that accepted `==` as an ID) before it shipped.
