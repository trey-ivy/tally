"""Persistence for polls and votes. Supports SQLite (default) and PostgreSQL.

What is stored, and nothing more:
  * the poll itself (question, options, settings) and where it was posted
    (channel ID + message timestamp) so the message can be updated;
  * the creator's Slack user ID, so only they can close or delete it;
  * one row per vote. For normal polls the voter is a Slack user ID (needed to
    show who voted). For anonymous polls it is an HMAC of (poll, user) under a
    server-side key, so the database never contains who voted for what.

No names, emails, profiles, message content, IP addresses or timestamps of
individual votes are stored. Closed polls are deleted after a retention period.
"""

from __future__ import annotations

import secrets
import sqlite3
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tally_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS polls (
  id TEXT PRIMARY KEY,
  channel_id TEXT NOT NULL,
  message_ts TEXT,
  creator_id TEXT NOT NULL,
  question TEXT NOT NULL,
  anonymous INTEGER NOT NULL DEFAULT 0,
  multiple INTEGER NOT NULL DEFAULT 0,
  max_choices INTEGER NOT NULL DEFAULT 0,
  hide_results INTEGER NOT NULL DEFAULT 0,
  closed INTEGER NOT NULL DEFAULT 0,
  created_at BIGINT NOT NULL,
  closes_at BIGINT,
  closed_at BIGINT
);
CREATE INDEX IF NOT EXISTS polls_open_idx ON polls (closed, closes_at);
CREATE TABLE IF NOT EXISTS options (
  poll_id TEXT NOT NULL REFERENCES polls (id) ON DELETE CASCADE,
  idx INTEGER NOT NULL,
  text TEXT NOT NULL,
  PRIMARY KEY (poll_id, idx)
);
CREATE TABLE IF NOT EXISTS votes (
  poll_id TEXT NOT NULL,
  idx INTEGER NOT NULL,
  voter TEXT NOT NULL,
  PRIMARY KEY (poll_id, idx, voter),
  FOREIGN KEY (poll_id, idx) REFERENCES options (poll_id, idx) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS votes_voter_idx ON votes (poll_id, voter)
"""


@dataclass
class Option:
    text: str
    voters: list[str] = field(default_factory=list)

    @property
    def count(self) -> int:
        return len(self.voters)


@dataclass
class Poll:
    question: str
    options: list[Option]
    creator_id: str
    channel_id: str
    anonymous: bool = False
    multiple: bool = False
    max_choices: int = 0
    hide_results: bool = False
    closes_at: int | None = None
    id: str = ""
    message_ts: str | None = None
    closed: bool = False
    created_at: int = 0
    closed_at: int | None = None

    @property
    def total_votes(self) -> int:
        return sum(o.count for o in self.options)

    @property
    def voter_count(self) -> int:
        return len({v for o in self.options for v in o.voters})


class VoteOutcome(Enum):
    ADDED = "added"
    CHANGED = "changed"  # single-choice poll: previous choice replaced
    REMOVED = "removed"
    LIMIT_REACHED = "limit_reached"
    CLOSED = "closed"
    NOT_FOUND = "not_found"


def new_poll_id() -> str:
    # 72 bits of randomness, URL-safe, fits easily in a Block Kit button value.
    return secrets.token_urlsafe(9)


class _Cursor:
    """Tiny facade so the same SQL (with ``?`` placeholders) runs on both engines."""

    def __init__(self, raw: Any, postgres: bool):
        self._raw = raw
        self._pg = postgres

    def _sql(self, sql: str) -> str:
        return sql.replace("?", "%s") if self._pg else sql

    def run(self, sql: str, *params: Any) -> int:
        cur = self._raw.execute(self._sql(sql), params)
        return cur.rowcount

    def all(self, sql: str, *params: Any) -> list[Sequence[Any]]:
        return list(self._raw.execute(self._sql(sql), params).fetchall())

    def one(self, sql: str, *params: Any) -> Sequence[Any] | None:
        return self._raw.execute(self._sql(sql), params).fetchone()


class Store:
    def __init__(self, url: str):
        self.url = url
        if url.startswith("sqlite://"):
            self.postgres = False
            path = url[len("sqlite://"):]
            # sqlite:///data/tally.db -> /data/tally.db ; sqlite://tally.db -> tally.db
            self._path = path
            if path not in ("", ":memory:"):
                Path(path).parent.mkdir(parents=True, exist_ok=True)
            else:
                raise ValueError("in-memory SQLite is not supported; use a file path")
        elif url.startswith(("postgres://", "postgresql://")):
            self.postgres = True
            try:
                import psycopg  # noqa: F401
            except ImportError as exc:  # pragma: no cover
                raise RuntimeError("PostgreSQL support requires: pip install 'tally[postgres]'") from exc
        else:
            raise ValueError("TALLY_DATABASE_URL must start with sqlite:// or postgres://")

    # ------------------------------------------------------------------ plumbing
    @contextmanager
    def _tx(self, write: bool = False) -> Iterator[_Cursor]:
        if self.postgres:
            import psycopg

            with psycopg.connect(self.url, autocommit=False, connect_timeout=10) as conn:
                yield _Cursor(conn, postgres=True)
            return

        conn = sqlite3.connect(self._path, timeout=15, isolation_level=None)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 15000")
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield _Cursor(conn, postgres=False)
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.close()

    def migrate(self) -> None:
        if not self.postgres:
            conn = sqlite3.connect(self._path, isolation_level=None)
            try:
                conn.execute("PRAGMA journal_mode = WAL")
            finally:
                conn.close()
        with self._tx(write=True) as c:
            if self.postgres:
                # Serialise concurrent migrations from multiple replicas.
                c.run("SELECT pg_advisory_xact_lock(74617279)")
            for stmt in _SCHEMA.split(";"):
                if stmt.strip():
                    c.run(stmt)
            row = c.one("SELECT value FROM tally_meta WHERE key = 'schema_version'")
            if row is None:
                c.run("INSERT INTO tally_meta (key, value) VALUES ('schema_version', ?)", str(SCHEMA_VERSION))
            elif int(row[0]) > SCHEMA_VERSION:
                raise RuntimeError(
                    f"database schema v{row[0]} is newer than this build (v{SCHEMA_VERSION}); refusing to start"
                )

    def ping(self) -> None:
        with self._tx() as c:
            c.one("SELECT 1")

    # ------------------------------------------------------------------ polls
    def create_poll(self, poll: Poll, now: int | None = None) -> Poll:
        poll.id = poll.id or new_poll_id()
        poll.created_at = now or int(time.time())
        with self._tx(write=True) as c:
            c.run(
                "INSERT INTO polls (id, channel_id, creator_id, question, anonymous, multiple, max_choices,"
                " hide_results, closed, created_at, closes_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                poll.id, poll.channel_id, poll.creator_id, poll.question, int(poll.anonymous),
                int(poll.multiple), poll.max_choices, int(poll.hide_results), poll.created_at, poll.closes_at,
            )
            for i, opt in enumerate(poll.options):
                c.run("INSERT INTO options (poll_id, idx, text) VALUES (?, ?, ?)", poll.id, i, opt.text)
        return poll

    def set_message(self, poll_id: str, channel_id: str, ts: str) -> None:
        with self._tx(write=True) as c:
            c.run("UPDATE polls SET channel_id = ?, message_ts = ? WHERE id = ?", channel_id, ts, poll_id)

    def get(self, poll_id: str) -> Poll | None:
        with self._tx() as c:
            row = c.one(
                "SELECT id, channel_id, message_ts, creator_id, question, anonymous, multiple, max_choices,"
                " hide_results, closed, created_at, closes_at, closed_at FROM polls WHERE id = ?",
                poll_id,
            )
            if row is None:
                return None
            opts = c.all("SELECT idx, text FROM options WHERE poll_id = ? ORDER BY idx", poll_id)
            votes = c.all("SELECT idx, voter FROM votes WHERE poll_id = ? ORDER BY idx, voter", poll_id)
        options = [Option(text=t) for _, t in opts]
        for idx, voter in votes:
            if 0 <= idx < len(options):
                options[idx].voters.append(voter)
        return Poll(
            id=row[0], channel_id=row[1], message_ts=row[2], creator_id=row[3], question=row[4],
            anonymous=bool(row[5]), multiple=bool(row[6]), max_choices=int(row[7]),
            hide_results=bool(row[8]), closed=bool(row[9]), created_at=int(row[10]),
            closes_at=None if row[11] is None else int(row[11]),
            closed_at=None if row[12] is None else int(row[12]),
            options=options,
        )

    def toggle_vote(self, poll_id: str, idx: int, voter: str) -> VoteOutcome:
        """Toggle ``voter``'s vote on option ``idx`` atomically, enforcing poll rules."""
        lock = " FOR UPDATE" if self.postgres else ""
        with self._tx(write=True) as c:
            row = c.one(f"SELECT closed, multiple, max_choices FROM polls WHERE id = ?{lock}", poll_id)
            if row is None:
                return VoteOutcome.NOT_FOUND
            closed, multiple, max_choices = bool(row[0]), bool(row[1]), int(row[2])
            if closed:
                return VoteOutcome.CLOSED
            if c.one("SELECT 1 FROM options WHERE poll_id = ? AND idx = ?", poll_id, idx) is None:
                return VoteOutcome.NOT_FOUND
            if c.one("SELECT 1 FROM votes WHERE poll_id = ? AND idx = ? AND voter = ?", poll_id, idx, voter):
                c.run("DELETE FROM votes WHERE poll_id = ? AND idx = ? AND voter = ?", poll_id, idx, voter)
                return VoteOutcome.REMOVED
            outcome = VoteOutcome.ADDED
            if not multiple:
                if c.run("DELETE FROM votes WHERE poll_id = ? AND voter = ?", poll_id, voter) > 0:
                    outcome = VoteOutcome.CHANGED
            elif max_choices > 0:
                (n,) = c.one("SELECT COUNT(*) FROM votes WHERE poll_id = ? AND voter = ?", poll_id, voter)
                if int(n) >= max_choices:
                    return VoteOutcome.LIMIT_REACHED
            c.run("INSERT INTO votes (poll_id, idx, voter) VALUES (?, ?, ?)", poll_id, idx, voter)
            return outcome

    def votes_by(self, poll_id: str, voter: str) -> list[int]:
        with self._tx() as c:
            rows = c.all("SELECT idx FROM votes WHERE poll_id = ? AND voter = ? ORDER BY idx", poll_id, voter)
        return [int(r[0]) for r in rows]

    def close(self, poll_id: str, now: int | None = None) -> bool:
        """Close a poll. Returns True only if this call closed it."""
        with self._tx(write=True) as c:
            n = c.run(
                "UPDATE polls SET closed = 1, closed_at = ? WHERE id = ? AND closed = 0",
                now or int(time.time()), poll_id,
            )
        return n > 0

    def claim_due(self, now: int | None = None, max_age_seconds: int | None = None) -> list[str]:
        """Atomically close every poll whose deadline (or max age) has passed.

        Uses UPDATE ... RETURNING so that with several replicas each poll is
        claimed exactly once.
        """
        now = now or int(time.time())
        oldest = now - max_age_seconds if max_age_seconds else -1
        with self._tx(write=True) as c:
            rows = c.all(
                "UPDATE polls SET closed = 1, closed_at = ? WHERE closed = 0 AND message_ts IS NOT NULL AND"
                " ((closes_at IS NOT NULL AND closes_at <= ?) OR created_at <= ?) RETURNING id",
                now, now, oldest,
            )
        return [r[0] for r in rows]

    def delete(self, poll_id: str) -> None:
        with self._tx(write=True) as c:
            c.run("DELETE FROM votes WHERE poll_id = ?", poll_id)
            c.run("DELETE FROM options WHERE poll_id = ?", poll_id)
            c.run("DELETE FROM polls WHERE id = ?", poll_id)

    def purge(self, closed_before: int, abandoned_before: int | None = None) -> int:
        """Delete closed polls older than ``closed_before`` (and never-posted drafts)."""
        abandoned_before = abandoned_before or int(time.time()) - 3600
        with self._tx(write=True) as c:
            ids = [
                r[0]
                for r in c.all(
                    "SELECT id FROM polls WHERE (closed = 1 AND closed_at <= ?)"
                    " OR (message_ts IS NULL AND created_at <= ?)",
                    closed_before, abandoned_before,
                )
            ]
            for pid in ids:
                c.run("DELETE FROM votes WHERE poll_id = ?", pid)
                c.run("DELETE FROM options WHERE poll_id = ?", pid)
                c.run("DELETE FROM polls WHERE id = ?", pid)
        return len(ids)
