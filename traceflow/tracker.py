"""The stateful core: ingest weekly files, keep issues, compute status and rank.

State lives in a single SQLite database, so it survives restarts and can be
shared by the CLI and the web UI.  Every ingest runs in one transaction: a file
is either fully applied or not at all.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections import OrderedDict, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Iterable

from .fingerprint import RESOURCE_EXHAUSTION, Signature, compute_signature, short_symbol
from .identity import KnownSignature, find_link
from .reports import InvalidReport, Report, parse_reports, read_lines

DEFAULT_STATE = os.environ.get("TRACEFLOW_STATE", os.path.join(".traceflow", "state.db"))

# Importance: a user whose app crashed is hurt more than one whose error was
# caught and the app carried on.  See DESIGN.md ("Importance").
CAUGHT_WEIGHT = 0.25

STATUSES = ("new", "ongoing", "back", "quiet")

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    seq INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    processed_at TEXT NOT NULL,
    blocks INTEGER NOT NULL,
    added INTEGER NOT NULL,
    duplicates INTEGER NOT NULL,
    invalid INTEGER NOT NULL,
    new_issues INTEGER NOT NULL,
    linked_signatures INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS issues (
    id TEXT PRIMARY KEY,
    created_seq INTEGER NOT NULL,
    title TEXT NOT NULL,
    exception TEXT NOT NULL,
    culprit TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS signatures (
    key TEXT PRIMARY KEY,
    issue_id TEXT NOT NULL REFERENCES issues(id),
    exception TEXT NOT NULL,
    template TEXT NOT NULL,
    location TEXT NOT NULL,
    path TEXT NOT NULL,
    culprit TEXT NOT NULL,
    first_seq INTEGER NOT NULL,
    link_reason TEXT,
    linked_via TEXT
);
CREATE TABLE IF NOT EXISTS signature_releases (
    key TEXT NOT NULL,
    release TEXT NOT NULL,
    PRIMARY KEY (key, release)
);
CREATE TABLE IF NOT EXISTS reports (
    id TEXT PRIMARY KEY,
    issue_id TEXT NOT NULL REFERENCES issues(id),
    signature TEXT NOT NULL,
    file_seq INTEGER NOT NULL,
    time TEXT NOT NULL,
    release TEXT NOT NULL,
    user TEXT,
    device TEXT NOT NULL,
    crashed INTEGER NOT NULL,
    trace TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reports_issue ON reports(issue_id, file_seq);
CREATE INDEX IF NOT EXISTS reports_file ON reports(file_seq, issue_id);
CREATE TABLE IF NOT EXISTS rejected (
    file_seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    report_id TEXT,
    reasons TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS rejected_file ON rejected(file_seq, kind);
"""


class AlreadyProcessed(Exception):
    """Raised when the exact same file content has already been ingested."""


@dataclass
class IngestResult:
    seq: int
    name: str
    blocks: int
    added: int
    duplicates: int
    invalid: int
    new_issues: int
    linked_signatures: int
    links: list[dict] = field(default_factory=list)
    invalid_reasons: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def issue_id_for(signature: Signature) -> str:
    return "CR-" + signature.digest[:7].upper()


def make_title(signature: Signature) -> str:
    # OOM issues are grouped per class, so name the class rather than one method.
    where = short_symbol(signature.location if signature.exception in RESOURCE_EXHAUSTION else signature.culprit_frame)
    message = signature.template
    if len(message) > 110:
        message = message[:107].rstrip() + "..."
    return f"{signature.exception} in {where}" + (f": {message}" if message else "")


def status_for(seqs: set[int], latest: int) -> str:
    if latest not in seqs:
        return "quiet"
    if min(seqs) == latest:
        return "new"
    if latest - 1 in seqs:
        return "ongoing"
    return "back"


class Tracker:
    def __init__(self, path: str = DEFAULT_STATE):
        self.path = path
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL" if path != ":memory:" else "PRAGMA journal_mode=MEMORY")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # ------------------------------------------------------------------ ingest

    def ingest_path(self, path: str, force: bool = False) -> IngestResult:
        with open(path, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        return self._ingest(os.path.basename(path), digest, read_lines(path), force)

    def ingest_text(self, name: str, text: str, force: bool = False) -> IngestResult:
        digest = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()
        return self._ingest(name, digest, text.lstrip("\ufeff").splitlines(), force)

    def _ingest(self, name: str, digest: str, lines: Iterable[str], force: bool) -> IngestResult:
        if not force:
            row = self.db.execute("SELECT seq, name FROM files WHERE sha256 = ?", (digest,)).fetchone()
            if row:
                raise AlreadyProcessed(
                    f"{name} has the same content as file #{row['seq']} ({row['name']}), which was already processed"
                )

        seq = self.latest_seq() + 1
        blocks = 0
        invalid: list[InvalidReport] = []
        duplicates: list[Report] = []
        accepted: list[Report] = []
        seen_here: set[str] = set()
        valid: list[Report] = []

        for item in parse_reports(lines):
            blocks += 1
            if isinstance(item, InvalidReport):
                invalid.append(item)
            else:
                valid.append(item)

        already = self._known_report_ids([report.id for report in valid])
        for report in valid:
            if report.id in already or report.id in seen_here:
                duplicates.append(report)
            else:
                seen_here.add(report.id)
                accepted.append(report)

        # Deterministic processing order regardless of how the file is shuffled.
        accepted.sort(key=lambda report: (report.time, report.id))
        signed: list[tuple[Report, Signature]] = [(report, compute_signature(report.trace)) for report in accepted]

        by_key: "OrderedDict[str, Signature]" = OrderedDict()
        releases_by_key: dict[str, set[str]] = defaultdict(set)
        for report, signature in signed:
            by_key.setdefault(signature.key, signature)
            releases_by_key[signature.key].add(report.release)

        cur = self.db.cursor()
        try:
            cur.execute("BEGIN")
            known = self._known_signatures()
            known_keys = {k.key: k for k in known}
            issue_for_key: dict[str, str] = {}
            new_issues = 0
            links: list[dict] = []

            for key, signature in by_key.items():
                releases = frozenset(releases_by_key[key])
                if key in known_keys:
                    issue_for_key[key] = known_keys[key].issue_id
                    continue
                link = find_link(
                    signature.exception, signature.template, signature.location, signature.path, releases, known
                )
                if link:
                    issue_id = link.issue_id
                    links.append({"issue": issue_id, "signature": key, "via": link.via, "reason": link.reason})
                    cur.execute(
                        "UPDATE issues SET title = ?, culprit = ? WHERE id = ?",
                        (make_title(signature), signature.culprit_frame, issue_id),
                    )
                else:
                    issue_id = self._unique_issue_id(issue_id_for(signature))
                    new_issues += 1
                    cur.execute(
                        "INSERT INTO issues (id, created_seq, title, exception, culprit) VALUES (?, ?, ?, ?, ?)",
                        (issue_id, seq, make_title(signature), signature.exception, signature.culprit_frame),
                    )
                cur.execute(
                    "INSERT INTO signatures (key, issue_id, exception, template, location, path, culprit, first_seq,"
                    " link_reason, linked_via) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        key, issue_id, signature.exception, signature.template, signature.location,
                        json.dumps(signature.path), signature.culprit_frame, seq,
                        link.reason if link else None, link.via if link else None,
                    ),
                )
                issue_for_key[key] = issue_id
                entry = KnownSignature(
                    key, issue_id, signature.exception, signature.template, signature.location, signature.path, releases
                )
                known.append(entry)
                known_keys[key] = entry

            cur.executemany(
                "INSERT OR IGNORE INTO signature_releases (key, release) VALUES (?, ?)",
                [(key, release) for key, rels in releases_by_key.items() for release in rels],
            )
            cur.executemany(
                "INSERT INTO reports (id, issue_id, signature, file_seq, time, release, user, device, crashed, trace)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        report.id, issue_for_key[signature.key], signature.key, seq, report.time_iso,
                        report.release, report.user, report.device, int(report.crashed), report.raw_trace,
                    )
                    for report, signature in signed
                ],
            )
            reasons_count: dict[str, int] = defaultdict(int)
            rejected_rows = []
            for item in invalid:
                for reason in item.reasons:
                    reasons_count[reason.split(": ")[0].split(" (")[0]] += 1
                rejected_rows.append((seq, "invalid", item.id, "; ".join(item.reasons), item.text[:4000]))
            for report in duplicates:
                rejected_rows.append((seq, "duplicate", report.id, "report ID already processed", ""))
            cur.executemany(
                "INSERT INTO rejected (file_seq, kind, report_id, reasons, text) VALUES (?, ?, ?, ?, ?)", rejected_rows
            )
            cur.execute(
                "INSERT INTO files (seq, name, sha256, processed_at, blocks, added, duplicates, invalid, new_issues,"
                " linked_signatures) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    seq, name, digest, datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), blocks,
                    len(accepted), len(duplicates), len(invalid), new_issues, len(links),
                ),
            )
            cur.execute("COMMIT")
        except BaseException:
            cur.execute("ROLLBACK")
            raise

        return IngestResult(
            seq, name, blocks, len(accepted), len(duplicates), len(invalid), new_issues, len(links), links,
            dict(sorted(reasons_count.items(), key=lambda kv: -kv[1])),
        )

    def _known_report_ids(self, ids: list[str]) -> set[str]:
        found: set[str] = set()
        for start in range(0, len(ids), 500):
            chunk = ids[start:start + 500]
            marks = ",".join("?" * len(chunk))
            found.update(row[0] for row in self.db.execute(f"SELECT id FROM reports WHERE id IN ({marks})", chunk))
        return found

    def _known_signatures(self) -> list[KnownSignature]:
        releases: dict[str, set[str]] = defaultdict(set)
        for row in self.db.execute("SELECT key, release FROM signature_releases"):
            releases[row["key"]].add(row["release"])
        return [
            KnownSignature(
                row["key"], row["issue_id"], row["exception"], row["template"], row["location"],
                tuple(json.loads(row["path"])), frozenset(releases[row["key"]]),
            )
            for row in self.db.execute("SELECT * FROM signatures ORDER BY first_seq, rowid")
        ]

    def _unique_issue_id(self, candidate: str) -> str:
        issue_id, n = candidate, 1
        while self.db.execute("SELECT 1 FROM issues WHERE id = ?", (issue_id,)).fetchone():
            n += 1
            issue_id = f"{candidate}-{n}"
        return issue_id

    # ------------------------------------------------------------------ queries

    def latest_seq(self) -> int:
        return self.db.execute("SELECT COALESCE(MAX(seq), 0) FROM files").fetchone()[0]

    def files(self) -> list[dict]:
        return [dict(row) for row in self.db.execute("SELECT * FROM files ORDER BY seq")]

    def issues(self) -> list[dict]:
        """All issues, ranked by importance (most hurtful right now first)."""
        latest = self.latest_seq()
        if latest == 0:
            return []
        db = self.db
        totals = {
            row["issue_id"]: row
            for row in db.execute(
                "SELECT issue_id, COUNT(*) AS reports, COUNT(DISTINCT user) AS users, MIN(time) AS first_seen,"
                " MAX(time) AS last_seen, SUM(crashed) AS crash_reports FROM reports GROUP BY issue_id"
            )
        }
        weekly: dict[str, dict[int, dict]] = defaultdict(dict)
        for row in db.execute(
            "SELECT issue_id, file_seq, COUNT(*) AS reports, COUNT(DISTINCT user) AS users,"
            " COUNT(DISTINCT CASE WHEN crashed = 1 THEN user END) AS crash_users,"
            " SUM(crashed) AS crash_reports FROM reports GROUP BY issue_id, file_seq"
        ):
            weekly[row["issue_id"]][row["file_seq"]] = dict(row)
        releases: dict[str, list[str]] = defaultdict(list)
        for row in db.execute(
            "SELECT issue_id, release, COUNT(*) AS n FROM reports GROUP BY issue_id, release ORDER BY issue_id"
        ):
            releases[row["issue_id"]].append(row["release"])
        signature_counts = {
            row["issue_id"]: row["n"]
            for row in db.execute("SELECT issue_id, COUNT(*) AS n FROM signatures GROUP BY issue_id")
        }

        result = []
        for issue in db.execute("SELECT * FROM issues"):
            issue_id = issue["id"]
            total = totals.get(issue_id)
            if total is None:
                continue
            per_file = weekly[issue_id]
            now = per_file.get(latest, {})
            prev = per_file.get(latest - 1, {})
            users_now = now.get("users", 0)
            crash_users_now = now.get("crash_users", 0)
            impact = crash_users_now + CAUGHT_WEIGHT * (users_now - crash_users_now)
            result.append({
                "id": issue_id,
                "title": issue["title"],
                "exception": issue["exception"],
                "culprit": issue["culprit"],
                "status": status_for(set(per_file), latest),
                "reports": total["reports"],
                "users": total["users"],
                "crash_reports": total["crash_reports"],
                "first_seen": total["first_seen"],
                "last_seen": total["last_seen"],
                "releases": sorted(releases[issue_id], key=_release_sort_key),
                "reports_now": now.get("reports", 0),
                "users_now": users_now,
                "crash_users_now": crash_users_now,
                "users_prev": prev.get("users", 0),
                "impact": round(impact, 2),
                "weekly": [
                    {"seq": s, "reports": per_file.get(s, {}).get("reports", 0), "users": per_file.get(s, {}).get("users", 0)}
                    for s in range(1, latest + 1)
                ],
                "signatures": signature_counts.get(issue_id, 1),
                "created_seq": issue["created_seq"],
            })
        result.sort(key=lambda i: (-i["impact"], -i["users_now"], -i["reports_now"], -i["users"], i["id"]))
        for rank, item in enumerate(result, 1):
            item["rank"] = rank
        return result

    def issue(self, issue_id: str) -> dict | None:
        summary = next((i for i in self.issues() if i["id"] == issue_id), None)
        if summary is None:
            return None
        db = self.db
        example = db.execute(
            "SELECT * FROM reports WHERE issue_id = ? ORDER BY time DESC, id LIMIT 1", (issue_id,)
        ).fetchone()
        summary["example"] = dict(example) if example else None
        summary["release_breakdown"] = [
            dict(row) for row in db.execute(
                "SELECT release, COUNT(*) AS reports, COUNT(DISTINCT user) AS users FROM reports WHERE issue_id = ?"
                " GROUP BY release", (issue_id,)
            )
        ]
        summary["release_breakdown"].sort(key=lambda r: _release_sort_key(r["release"]))
        summary["devices"] = [
            dict(row) for row in db.execute(
                "SELECT device, COUNT(*) AS reports FROM reports WHERE issue_id = ? GROUP BY device"
                " ORDER BY reports DESC LIMIT 8", (issue_id,)
            )
        ]
        summary["signature_list"] = []
        for row in db.execute("SELECT * FROM signatures WHERE issue_id = ? ORDER BY first_seq, rowid", (issue_id,)):
            count = db.execute("SELECT COUNT(*) FROM reports WHERE signature = ?", (row["key"],)).fetchone()[0]
            rels = [r[0] for r in db.execute("SELECT release FROM signature_releases WHERE key = ?", (row["key"],))]
            summary["signature_list"].append({
                "key": row["key"], "location": row["location"],
                "exception": row["exception"], "template": row["template"], "culprit": row["culprit"],
                "path": json.loads(row["path"]), "first_seq": row["first_seq"], "link_reason": row["link_reason"],
                "reports": count, "releases": sorted(rels, key=_release_sort_key),
            })
        return summary

    def reports(self, issue_id: str, offset: int = 0, limit: int = 50, query: str = "") -> dict:
        where, params = "issue_id = ?", [issue_id]
        if query:
            where += " AND (id LIKE ? OR user LIKE ? OR device LIKE ? OR release LIKE ?)"
            params += [f"%{query}%"] * 4
        total = self.db.execute(f"SELECT COUNT(*) FROM reports WHERE {where}", params).fetchone()[0]
        rows = self.db.execute(
            f"SELECT r.*, f.name AS file_name FROM reports r JOIN files f ON f.seq = r.file_seq WHERE {where}"
            " ORDER BY time DESC, id LIMIT ? OFFSET ?", [*params, limit, offset]
        ).fetchall()
        return {"total": total, "offset": offset, "limit": limit, "items": [dict(row) for row in rows]}

    def report(self, report_id: str) -> dict | None:
        row = self.db.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()
        return dict(row) if row else None

    def rejected(self, seq: int, kind: str | None = None, limit: int = 200) -> list[dict]:
        sql, params = "SELECT * FROM rejected WHERE file_seq = ?", [seq]
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        return [dict(row) for row in self.db.execute(sql + " LIMIT ?", [*params, limit])]

    # ------------------------------------------------------------------ reset

    def reset(self) -> None:
        self.db.executescript(
            "DROP TABLE IF EXISTS files; DROP TABLE IF EXISTS issues; DROP TABLE IF EXISTS signatures;"
            " DROP TABLE IF EXISTS signature_releases; DROP TABLE IF EXISTS reports; DROP TABLE IF EXISTS rejected;"
        )
        self.db.executescript(SCHEMA)
        self.db.execute("VACUUM")


def _release_sort_key(release: str):
    parts = []
    for piece in release.replace("-", ".").split("."):
        parts.append((0, int(piece), "") if piece.isdigit() else (1, 0, piece))
    return parts
