"""SQLite state: what we have already seen, and what you did about it.

The point of keeping state is the "new since last run" list - after the first
run, that is the only part of the report worth reading.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .models import ScoredJob

SCHEMA = """
CREATE TABLE IF NOT EXISTS postings (
    fingerprint TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    company     TEXT NOT NULL,
    location    TEXT,
    tier        TEXT,
    score       REAL,
    url         TEXT,
    source      TEXT,
    posted_at   TEXT,
    first_seen  TEXT NOT NULL,
    last_seen   TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'new',
    note        TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_postings_status ON postings(status);
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    fetched     INTEGER DEFAULT 0,
    matched     INTEGER DEFAULT 0,
    new_matches INTEGER DEFAULT 0,
    errors      INTEGER DEFAULT 0
);
"""

VALID_STATUSES = ("new", "seen", "applied", "interviewing", "ignored", "closed")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    # ---------------------------------------------------------------- records

    def record(self, scored: ScoredJob) -> ScoredJob:
        """Insert or refresh a posting; sets is_new/first_seen on the object."""
        job = scored.job
        fingerprint = job.fingerprint
        now = _now()
        row = self.conn.execute(
            "SELECT first_seen, status FROM postings WHERE fingerprint = ?", (fingerprint,)
        ).fetchone()
        if row is None:
            self.conn.execute(
                "INSERT INTO postings (fingerprint, title, company, location, tier, score,"
                " url, source, posted_at, first_seen, last_seen, status)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,'new')",
                (fingerprint, job.title, job.company, job.location_raw, scored.geo.tier,
                 scored.score, job.url, job.source, job.posted_at, now, now),
            )
            scored.is_new = True
            scored.first_seen = now
        else:
            self.conn.execute(
                "UPDATE postings SET last_seen = ?, score = ?, tier = ?, url = ?"
                " WHERE fingerprint = ?",
                (now, scored.score, scored.geo.tier, job.url, fingerprint),
            )
            scored.is_new = False
            scored.first_seen = row["first_seen"]
        self.conn.commit()
        return scored

    def set_status(self, fingerprint: str, status: str, note: str = "") -> bool:
        if status not in VALID_STATUSES:
            raise ValueError(f"status must be one of {', '.join(VALID_STATUSES)}")
        cursor = self.conn.execute(
            "UPDATE postings SET status = ?, note = COALESCE(NULLIF(?,''), note)"
            " WHERE fingerprint = ?",
            (status, note, fingerprint),
        )
        self.conn.commit()
        return cursor.rowcount > 0

    def ignored_fingerprints(self) -> set[str]:
        rows = self.conn.execute(
            "SELECT fingerprint FROM postings WHERE status IN ('ignored','closed')"
        ).fetchall()
        return {row["fingerprint"] for row in rows}

    def pipeline(self) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM postings WHERE status NOT IN ('ignored','closed')"
            " ORDER BY score DESC, last_seen DESC"
        ).fetchall()

    # ------------------------------------------------------------------- runs

    def start_run(self) -> int:
        cursor = self.conn.execute(
            "INSERT INTO runs (started_at) VALUES (?)", (_now(),)
        )
        self.conn.commit()
        return int(cursor.lastrowid)

    def finish_run(self, run_id: int, *, fetched: int, matched: int,
                   new_matches: int, errors: int) -> None:
        self.conn.execute(
            "UPDATE runs SET finished_at = ?, fetched = ?, matched = ?, new_matches = ?,"
            " errors = ? WHERE id = ?",
            (_now(), fetched, matched, new_matches, errors, run_id),
        )
        self.conn.commit()

    def previous_run_at(self) -> str | None:
        row = self.conn.execute(
            "SELECT finished_at FROM runs WHERE finished_at IS NOT NULL"
            " ORDER BY id DESC LIMIT 1 OFFSET 1"
        ).fetchone()
        return row["finished_at"] if row else None
