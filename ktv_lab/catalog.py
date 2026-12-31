from __future__ import annotations

import contextlib
import hashlib
import json
import math
import re
import secrets
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .lyrics import (
    LyricCandidate,
    parse_lrc,
    parse_word_lrc,
)


SCHEMA = """
CREATE TABLE IF NOT EXISTS songs (
    id TEXT PRIMARY KEY,
    bvid TEXT NOT NULL,
    cid INTEGER NOT NULL DEFAULT 0,
    page INTEGER NOT NULL DEFAULT 1,
    title TEXT NOT NULL,
    artist TEXT NOT NULL DEFAULT '',
    source_owner TEXT NOT NULL DEFAULT '',
    duration REAL NOT NULL DEFAULT 0,
    cover_url TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'processing',
    quality TEXT NOT NULL DEFAULT '',
    media_json TEXT NOT NULL DEFAULT '{}',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS songs_bvid_page
ON songs (bvid, page);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    song_id TEXT NOT NULL,
    bvid TEXT NOT NULL,
    status TEXT NOT NULL,
    stage TEXT NOT NULL,
    progress INTEGER NOT NULL DEFAULT 0,
    eta TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS jobs_updated_at
ON jobs (updated_at DESC);

-- Jobs used to contain only a display string and a coarse status.  Keep that
-- compact row for the existing UI, but put the durable execution contract in
-- additive tables so an interrupted import can be resumed without guessing
-- its source/options from a human-readable stage label.
CREATE TABLE IF NOT EXISTS job_details (
    job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
    source TEXT NOT NULL DEFAULT '',
    options_json TEXT NOT NULL DEFAULT '{}',
    phase TEXT NOT NULL DEFAULT 'queued',
    attempt INTEGER NOT NULL DEFAULT 1,
    cancel_requested_at REAL,
    checkpoint_json TEXT NOT NULL DEFAULT '{}',
    error_code TEXT NOT NULL DEFAULT '',
    started_at REAL,
    completed_at REAL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS job_details_recovery
ON job_details (phase, cancel_requested_at, updated_at DESC);

CREATE TABLE IF NOT EXISTS job_attempts (
    job_id TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    attempt INTEGER NOT NULL,
    status TEXT NOT NULL,
    phase TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT '',
    progress INTEGER NOT NULL DEFAULT 0,
    error_code TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    started_at REAL,
    finished_at REAL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (job_id, attempt)
);

CREATE INDEX IF NOT EXISTS job_attempts_recent
ON job_attempts (updated_at DESC);

-- P0-C foundation: a logical song may eventually own multiple source/build
-- versions.  The current UI continues to expose one active build, while these
-- rows make every published asset traceable instead of treating a directory
-- of files as the source of truth.
CREATE TABLE IF NOT EXISTS source_versions (
    id TEXT PRIMARY KEY,
    song_id TEXT NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    bvid TEXT NOT NULL,
    cid INTEGER NOT NULL DEFAULT 0,
    page INTEGER NOT NULL DEFAULT 1,
    audio_id INTEGER NOT NULL DEFAULT 0,
    video_id INTEGER NOT NULL DEFAULT 0,
    source_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS source_versions_song_recent
ON source_versions (song_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS media_builds (
    id TEXT PRIMARY KEY,
    song_id TEXT NOT NULL REFERENCES songs(id) ON DELETE CASCADE,
    job_id TEXT REFERENCES jobs(id) ON DELETE SET NULL,
    source_version_id TEXT REFERENCES source_versions(id) ON DELETE SET NULL,
    pipeline_version TEXT NOT NULL,
    status TEXT NOT NULL,
    manifest_path TEXT NOT NULL DEFAULT '',
    error TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    published_at REAL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS media_builds_song_recent
ON media_builds (song_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS media_assets (
    id TEXT PRIMARY KEY,
    build_id TEXT NOT NULL REFERENCES media_builds(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    bytes INTEGER NOT NULL,
    sha256 TEXT NOT NULL,
    duration_seconds REAL,
    format_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    UNIQUE (build_id, kind)
);

CREATE INDEX IF NOT EXISTS media_assets_build
ON media_assets (build_id);

CREATE TABLE IF NOT EXISTS lyrics (
    song_id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    artist TEXT NOT NULL DEFAULT '',
    album TEXT NOT NULL DEFAULT '',
    duration REAL NOT NULL DEFAULT 0,
    sync_type TEXT NOT NULL DEFAULT 'line',
    lyric TEXT NOT NULL,
    translated_lyric TEXT NOT NULL DEFAULT '',
    selected_at REAL NOT NULL
);

-- ``songs`` / ``jobs`` / ``lyrics`` shipped with the 0.4 prototype.  The
-- following tables are intentionally additive so an existing local library
-- upgrades in place without destroying cached media or lyric selections.
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS rooms (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    revision INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS device_sessions (
    id TEXT PRIMARY KEY,
    token_hash TEXT NOT NULL UNIQUE,
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    expires_at REAL NOT NULL,
    last_seen_at REAL NOT NULL,
    revoked_at REAL,
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS device_sessions_room_active
ON device_sessions (room_id, role, expires_at);

CREATE TABLE IF NOT EXISTS room_join_tokens (
    token_hash TEXT PRIMARY KEY,
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    expires_at REAL NOT NULL,
    revoked_at REAL,
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS room_join_tokens_room_active
ON room_join_tokens (room_id, expires_at);

CREATE TABLE IF NOT EXISTS queue_entries (
    id TEXT PRIMARY KEY,
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    song_id TEXT NOT NULL,
    singer TEXT NOT NULL,
    requested_by_session_id TEXT NOT NULL DEFAULT '',
    position INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS queue_entries_room_pending
ON queue_entries (room_id, status, position, created_at);

CREATE INDEX IF NOT EXISTS queue_entries_sung
ON queue_entries (room_id, song_id, updated_at)
WHERE status IN ('singing', 'played', 'finished');

CREATE TABLE IF NOT EXISTS player_state (
    room_id TEXT PRIMARY KEY REFERENCES rooms(id) ON DELETE CASCADE,
    status TEXT NOT NULL DEFAULT 'paused',
    song_id TEXT NOT NULL DEFAULT '',
    queue_entry_id TEXT NOT NULL DEFAULT '',
    singer TEXT NOT NULL DEFAULT '',
    mode TEXT NOT NULL DEFAULT 'accompaniment',
    position_seconds REAL NOT NULL DEFAULT 0,
    pitch INTEGER NOT NULL DEFAULT 0,
    tempo REAL NOT NULL DEFAULT 1,
    music_volume INTEGER NOT NULL DEFAULT 82,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS room_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    type TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    actor_session_id TEXT NOT NULL DEFAULT '',
    command_id TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS room_events_room_cursor
ON room_events (room_id, id);

CREATE TABLE IF NOT EXISTS room_commands (
    room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
    command_id TEXT NOT NULL,
    response_json TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (room_id, command_id)
);
"""


class RoomRevisionConflict(RuntimeError):
    """A room command was based on a stale queue/player revision."""

    def __init__(
        self,
        *,
        expected_revision: int,
        actual_revision: int,
        snapshot: dict[str, Any],
    ) -> None:
        super().__init__("房间状态已被其他设备更新，请刷新后重试")
        self.expected_revision = expected_revision
        self.actual_revision = actual_revision
        self.snapshot = snapshot


class RoomPermissionError(PermissionError):
    """The authenticated room role is not allowed to make a command."""


class LibraryStore:
    """Small SQLite catalog for imported media, jobs and lyric selections."""

    def __init__(self, path: Path) -> None:
        self.path = path.resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(
            self.path,
            timeout=10,
            isolation_level=None,
        )
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 10000")
        return connection

    @contextlib.contextmanager
    def _connection(self) -> Any:
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @contextlib.contextmanager
    def _transaction(self) -> Any:
        """Open a write transaction that also protects room revision checks.

        ``sqlite3`` is deliberately configured in autocommit mode for the
        small catalog methods above.  Room commands need a stronger guarantee:
        reading a revision, reordering entries, updating the player and
        appending an event must be one indivisible operation.  ``BEGIN
        IMMEDIATE`` obtains SQLite's single writer lock before that read, so a
        second HTTP worker cannot accept the same expected revision.
        """
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
        except BaseException:
            connection.rollback()
            raise
        else:
            connection.commit()
        finally:
            connection.close()

    def _initialize(self) -> None:
        with self._lock, self._connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(SCHEMA)
            now = time.time()
            connection.execute(
                """
                INSERT OR IGNORE INTO schema_migrations (version, applied_at)
                VALUES (1, ?)
                """,
                (now,),
            )
            connection.execute(
                """
                INSERT OR IGNORE INTO schema_migrations (version, applied_at)
                VALUES (2, ?)
                """,
                (now,),
            )
            connection.execute(
                """
                UPDATE jobs
                SET status = 'failed',
                    stage = '旧版任务无法恢复',
                    error = '该任务创建于可恢复任务规格落地前，请重新导入。',
                    eta = '可重试',
                    updated_at = ?
                WHERE status IN ('waiting', 'running')
                  AND NOT EXISTS (
                      SELECT 1 FROM job_details
                      WHERE job_details.job_id = jobs.id
                  )
                """,
                (now,),
            )
            connection.execute(
                """
                UPDATE songs
                SET status = 'failed', updated_at = ?
                WHERE status = 'processing'
                  AND id IN (
                      SELECT song_id FROM jobs
                      WHERE stage = '旧版任务无法恢复'
                  )
                """,
                (now,),
            )

    @staticmethod
    def _decode_json(value: object) -> dict[str, Any]:
        try:
            parsed = json.loads(str(value or "{}"))
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    @classmethod
    def _song_from_row(cls, row: sqlite3.Row) -> dict[str, Any]:
        media = cls._decode_json(row["media_json"])
        metadata = cls._decode_json(row["metadata_json"])
        status = str(row["status"])
        return {
            "id": row["id"],
            "bvid": row["bvid"],
            "cid": int(row["cid"]),
            "page": int(row["page"]),
            "title": row["title"],
            "artist": row["artist"],
            "sourceOwner": row["source_owner"],
            "duration": _format_duration(float(row["duration"])),
            "durationSeconds": float(row["duration"]),
            "coverUrl": row["cover_url"],
            "status": status,
            "ready": status == "ready",
            "quality": row["quality"],
            "media": media,
            "hasEmbeddedLyrics": bool(
                metadata.get("hasEmbeddedLyrics", False)
            ),
            "source": "Bilibili",
            "sourceUrl": (
                f"https://www.bilibili.com/video/{row['bvid']}"
                f"?p={int(row['page'])}"
            ),
            "remote": False,
            "category": ["all"],
            "tags": ["Bilibili", "本地导入"],
            "colors": ["#223b58", "#6e8fd0"],
            "createdAt": float(row["created_at"]),
            "updatedAt": float(row["updated_at"]),
        }

    def upsert_song(self, song: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        song_id = str(song["id"])
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO songs (
                    id, bvid, cid, page, title, artist, source_owner,
                    duration, cover_url, status, quality, media_json,
                    metadata_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    bvid = excluded.bvid,
                    cid = excluded.cid,
                    page = excluded.page,
                    title = excluded.title,
                    artist = excluded.artist,
                    source_owner = excluded.source_owner,
                    duration = excluded.duration,
                    cover_url = excluded.cover_url,
                    status = excluded.status,
                    quality = excluded.quality,
                    media_json = excluded.media_json,
                    metadata_json = excluded.metadata_json,
                    updated_at = excluded.updated_at
                """,
                (
                    song_id,
                    str(song.get("bvid") or ""),
                    int(song.get("cid") or 0),
                    int(song.get("page") or 1),
                    str(song.get("title") or song_id),
                    str(song.get("artist") or ""),
                    str(song.get("sourceOwner") or ""),
                    float(song.get("durationSeconds") or 0),
                    str(song.get("coverUrl") or ""),
                    str(song.get("status") or "processing"),
                    str(song.get("quality") or ""),
                    json.dumps(
                        song.get("media") or {},
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    json.dumps(
                        song.get("metadata") or {},
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    float(song.get("createdAt") or now),
                    now,
                ),
            )
        stored = self.get_song(song_id)
        if stored is None:
            raise RuntimeError("歌曲写入后无法读取")
        return stored

    def get_song(self, song_id: str) -> dict[str, Any] | None:
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM songs WHERE id = ?",
                (song_id,),
            ).fetchone()
        return self._song_from_row(row) if row else None

    def update_song_media(
        self,
        song_id: str,
        media: dict[str, Any],
    ) -> dict[str, Any]:
        """Replace only a song's media map without losing hidden metadata."""
        now = time.time()
        with self._lock, self._connection() as connection:
            existing = connection.execute(
                "SELECT id FROM songs WHERE id = ?",
                (song_id,),
            ).fetchone()
            if existing is None:
                raise KeyError(f"歌曲不存在：{song_id}")
            connection.execute(
                """
                UPDATE songs
                SET media_json = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    json.dumps(
                        media,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    now,
                    song_id,
                ),
            )
        stored = self.get_song(song_id)
        if stored is None:
            raise RuntimeError("歌曲媒体更新后无法读取")
        return stored

    def list_songs(self) -> list[dict[str, Any]]:
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM songs ORDER BY updated_at DESC"
            ).fetchall()
        return [self._song_from_row(row) for row in rows]

    def delete_song(self, song_id: str) -> dict[str, Any] | None:
        """Delete one catalog entry and all catalog data owned by it.

        Media files live outside SQLite and are removed by the web service only
        after it has checked the exact song directory.  Keeping the database
        cleanup here ensures a removed song cannot leave lyrics or completed
        import jobs behind in the UI.
        """
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM songs WHERE id = ?",
                (song_id,),
            ).fetchone()
            if row is None:
                return None
            song = self._song_from_row(row)
            connection.execute(
                "DELETE FROM lyrics WHERE song_id = ?",
                (song_id,),
            )
            connection.execute(
                "DELETE FROM jobs WHERE song_id = ?",
                (song_id,),
            )
            connection.execute(
                "DELETE FROM songs WHERE id = ?",
                (song_id,),
            )
        return song

    def create_job(
        self,
        *,
        job_id: str,
        song_id: str,
        bvid: str,
        stage: str = "等待处理",
        source: str | None = None,
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a durable import job.

        ``jobs`` remains the small UI-facing summary table introduced in 0.4.
        New importers also provide a source/options spec, which is persisted in
        ``job_details`` and is what makes a later retry or process restart
        possible.  The optional arguments keep old catalog callers readable
        while deliberately marking those legacy rows as non-recoverable.
        """
        now = time.time()
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO jobs (
                    id, song_id, bvid, status, stage, progress,
                    eta, error, created_at, updated_at
                )
                VALUES (?, ?, ?, 'waiting', ?, 0, '队列中', '', ?, ?)
                """,
                (job_id, song_id, bvid, stage, now, now),
            )
            if options is not None:
                connection.execute(
                    """
                    INSERT INTO job_details (
                        job_id, source, options_json, phase, attempt,
                        checkpoint_json, error_code, created_at, updated_at
                    )
                    VALUES (?, ?, ?, 'queued', 1, '{}', '', ?, ?)
                    """,
                    (
                        job_id,
                        str(source or bvid),
                        json.dumps(
                            options,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                        now,
                        now,
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO job_attempts (
                        job_id, attempt, status, phase, stage, progress,
                        updated_at
                    )
                    VALUES (?, 1, 'waiting', 'queued', ?, 0, ?)
                    """,
                    (job_id, stage, now),
                )
        job = self.get_job(job_id)
        if job is None:
            raise RuntimeError("任务写入后无法读取")
        return job

    def update_job(
        self,
        job_id: str,
        *,
        status: str | None = None,
        stage: str | None = None,
        progress: int | None = None,
        eta: str | None = None,
        error: str | None = None,
        phase: str | None = None,
        checkpoint: dict[str, Any] | None = None,
        error_code: str | None = None,
    ) -> dict[str, Any]:
        """Update the UI summary and, when present, its durable run state."""
        now = time.time()
        with self._lock, self._connection() as connection:
            existing = connection.execute(
                "SELECT * FROM jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
            if existing is None:
                raise KeyError(f"任务不存在：{job_id}")

            assignments = ["updated_at = ?"]
            values: list[Any] = [now]
            for column, value in (
                ("status", status),
                ("stage", stage),
                ("progress", progress),
                ("eta", eta),
                ("error", error),
            ):
                if value is None:
                    continue
                assignments.append(f"{column} = ?")
                values.append(value)
            values.append(job_id)
            connection.execute(
                f"UPDATE jobs SET {', '.join(assignments)} WHERE id = ?",
                values,
            )

            detail = connection.execute(
                "SELECT * FROM job_details WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if detail is not None:
                final_status = str(status or existing["status"])
                final_stage = str(stage or existing["stage"])
                final_progress = int(
                    progress
                    if progress is not None
                    else existing["progress"]
                )
                final_error = str(
                    error if error is not None else existing["error"]
                )
                final_phase = str(phase or detail["phase"])
                final_error_code = str(
                    error_code
                    if error_code is not None
                    else detail["error_code"]
                )
                detail_assignments = ["updated_at = ?"]
                detail_values: list[Any] = [now]
                if phase is not None:
                    detail_assignments.append("phase = ?")
                    detail_values.append(final_phase)
                if checkpoint is not None:
                    detail_assignments.append("checkpoint_json = ?")
                    detail_values.append(
                        json.dumps(
                            checkpoint,
                            ensure_ascii=False,
                            separators=(",", ":"),
                        )
                    )
                if error_code is not None:
                    detail_assignments.append("error_code = ?")
                    detail_values.append(final_error_code)
                started_at = detail["started_at"]
                if final_status == "running" and started_at is None:
                    detail_assignments.append("started_at = ?")
                    detail_values.append(now)
                    started_at = now
                finished_at = detail["completed_at"]
                if final_status in {"completed", "failed", "cancelled"}:
                    detail_assignments.append("completed_at = ?")
                    detail_values.append(now)
                    finished_at = now
                detail_values.append(job_id)
                connection.execute(
                    "UPDATE job_details SET "
                    + ", ".join(detail_assignments)
                    + " WHERE job_id = ?",
                    detail_values,
                )
                connection.execute(
                    """
                    INSERT INTO job_attempts (
                        job_id, attempt, status, phase, stage, progress,
                        error_code, error, started_at, finished_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(job_id, attempt) DO UPDATE SET
                        status = excluded.status,
                        phase = excluded.phase,
                        stage = excluded.stage,
                        progress = excluded.progress,
                        error_code = excluded.error_code,
                        error = excluded.error,
                        started_at = COALESCE(
                            job_attempts.started_at,
                            excluded.started_at
                        ),
                        finished_at = COALESCE(
                            excluded.finished_at,
                            job_attempts.finished_at
                        ),
                        updated_at = excluded.updated_at
                    """,
                    (
                        job_id,
                        int(detail["attempt"]),
                        final_status,
                        final_phase,
                        final_stage,
                        max(0, min(100, final_progress)),
                        final_error_code,
                        final_error,
                        started_at,
                        finished_at,
                        now,
                    ),
                )
        job = self.get_job(job_id)
        if job is None:
            raise KeyError(f"任务不存在：{job_id}")
        return job

    @staticmethod
    def _job_select() -> str:
        return """
            SELECT
                jobs.*,
                job_details.source AS detail_source,
                job_details.options_json AS detail_options_json,
                job_details.phase AS detail_phase,
                job_details.attempt AS detail_attempt,
                job_details.cancel_requested_at AS detail_cancel_requested_at,
                job_details.checkpoint_json AS detail_checkpoint_json,
                job_details.error_code AS detail_error_code,
                job_details.started_at AS detail_started_at,
                job_details.completed_at AS detail_completed_at
            FROM jobs
            LEFT JOIN job_details ON job_details.job_id = jobs.id
        """

    @staticmethod
    def _job_from_row(row: sqlite3.Row) -> dict[str, Any]:
        phase_by_status = {
            "waiting": "queued",
            "running": "resolving",
            "completed": "ready",
            "failed": "failed",
            "cancelled": "cancelled",
        }
        keys = set(row.keys())
        detail_phase = (
            row["detail_phase"]
            if "detail_phase" in keys and row["detail_phase"]
            else phase_by_status.get(str(row["status"]), "legacy")
        )
        attempt = (
            int(row["detail_attempt"])
            if "detail_attempt" in keys and row["detail_attempt"] is not None
            else 0
        )
        cancel_requested = bool(
            "detail_cancel_requested_at" in keys
            and row["detail_cancel_requested_at"] is not None
        )
        return {
            "id": row["id"],
            "songId": row["song_id"],
            "bvid": row["bvid"],
            "status": row["status"],
            "phase": detail_phase,
            "attempt": attempt,
            "cancelRequested": cancel_requested,
            "canRetry": row["status"] in {"failed", "cancelled"}
            and attempt > 0,
            "canCancel": row["status"] in {"waiting", "running"}
            and not cancel_requested,
            "stage": row["stage"],
            "progress": int(row["progress"]),
            "eta": row["eta"],
            "error": row["error"],
            "errorCode": (
                row["detail_error_code"]
                if "detail_error_code" in keys
                and row["detail_error_code"] is not None
                else ""
            ),
            "createdAt": float(row["created_at"]),
            "updatedAt": float(row["updated_at"]),
        }

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock, self._connection() as connection:
            row = connection.execute(
                self._job_select() + " WHERE jobs.id = ?",
                (job_id,),
            ).fetchone()
        return self._job_from_row(row) if row else None

    def list_jobs(self, *, limit: int = 40) -> list[dict[str, Any]]:
        limit = max(1, min(200, limit))
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                self._job_select()
                + """
                ORDER BY
                    CASE jobs.status
                        WHEN 'running' THEN 0
                        WHEN 'waiting' THEN 1
                        WHEN 'failed' THEN 2
                        WHEN 'cancelled' THEN 3
                        ELSE 3
                    END,
                    jobs.updated_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [self._job_from_row(row) for row in rows]

    def get_job_spec(self, job_id: str) -> dict[str, Any] | None:
        """Return the persisted, non-secret source/options contract for a job."""
        with self._lock, self._connection() as connection:
            row = connection.execute(
                """
                SELECT source, options_json, checkpoint_json
                FROM job_details
                WHERE job_id = ?
                """,
                (job_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "source": str(row["source"]),
            "options": self._decode_json(row["options_json"]),
            "checkpoint": self._decode_json(row["checkpoint_json"]),
        }

    def get_job_detail(self, job_id: str) -> dict[str, Any] | None:
        job = self.get_job(job_id)
        if job is None:
            return None
        spec = self.get_job_spec(job_id)
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM job_attempts
                WHERE job_id = ?
                ORDER BY attempt DESC
                """,
                (job_id,),
            ).fetchall()
        job["source"] = spec["source"] if spec else ""
        job["resumeAvailable"] = spec is not None
        job["attempts"] = [
            {
                "attempt": int(row["attempt"]),
                "status": row["status"],
                "phase": row["phase"],
                "stage": row["stage"],
                "progress": int(row["progress"]),
                "errorCode": row["error_code"],
                "error": row["error"],
                "startedAt": row["started_at"],
                "finishedAt": row["finished_at"],
                "updatedAt": float(row["updated_at"]),
            }
            for row in rows
        ]
        return job

    def is_job_cancel_requested(self, job_id: str) -> bool:
        with self._lock, self._connection() as connection:
            row = connection.execute(
                """
                SELECT cancel_requested_at FROM job_details
                WHERE job_id = ?
                """,
                (job_id,),
            ).fetchone()
        return bool(row and row["cancel_requested_at"] is not None)

    def request_job_cancel(self, job_id: str) -> dict[str, Any]:
        """Persist a cancellation request; active workers stop at checkpoints."""
        with self._lock, self._connection() as connection:
            row = connection.execute(
                """
                SELECT jobs.status, job_details.job_id
                FROM jobs
                LEFT JOIN job_details ON job_details.job_id = jobs.id
                WHERE jobs.id = ?
                """,
                (job_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"任务不存在：{job_id}")
            if row["job_id"] is None:
                raise ValueError("该旧版任务没有可取消的执行规格")
            if row["status"] not in {"waiting", "running"}:
                raise ValueError("只有等待或运行中的任务可以取消")
            connection.execute(
                """
                UPDATE job_details
                SET cancel_requested_at = ?, updated_at = ?
                WHERE job_id = ?
                """,
                (time.time(), time.time(), job_id),
            )
        if row["status"] == "waiting":
            return self.update_job(
                job_id,
                status="cancelled",
                phase="cancelled",
                stage="已取消",
                eta="已取消",
                error="",
                error_code="cancelled",
            )
        return self.update_job(
            job_id,
            stage="正在请求取消",
            eta="将在当前安全检查点停止",
        )

    def retry_job(self, job_id: str) -> dict[str, Any]:
        """Create the next durable attempt while retaining staging checkpoints."""
        now = time.time()
        with self._lock, self._connection() as connection:
            row = connection.execute(
                """
                SELECT jobs.*, job_details.attempt, job_details.job_id
                FROM jobs
                LEFT JOIN job_details ON job_details.job_id = jobs.id
                WHERE jobs.id = ?
                """,
                (job_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"任务不存在：{job_id}")
            if row["job_id"] is None:
                raise ValueError("该旧版任务没有可恢复的导入规格")
            if row["status"] not in {"failed", "cancelled"}:
                raise ValueError("只有失败或已取消的任务可以重试")
            previous_attempt = int(row["attempt"])
            next_attempt = previous_attempt + 1
            connection.execute(
                """
                UPDATE job_attempts
                SET finished_at = COALESCE(finished_at, ?), updated_at = ?
                WHERE job_id = ? AND attempt = ?
                """,
                (now, now, job_id, previous_attempt),
            )
            connection.execute(
                """
                UPDATE jobs
                SET status = 'waiting', stage = '等待重试', progress = 0,
                    eta = '队列中', error = '', updated_at = ?
                WHERE id = ?
                """,
                (now, job_id),
            )
            connection.execute(
                """
                UPDATE job_details
                SET phase = 'queued', attempt = ?, cancel_requested_at = NULL,
                    error_code = '', started_at = NULL, completed_at = NULL,
                    updated_at = ?
                WHERE job_id = ?
                """,
                (next_attempt, now, job_id),
            )
            connection.execute(
                """
                INSERT INTO job_attempts (
                    job_id, attempt, status, phase, stage, progress,
                    updated_at
                )
                VALUES (?, ?, 'waiting', 'queued', '等待重试', 0, ?)
                """,
                (job_id, next_attempt, now),
            )
        job = self.get_job(job_id)
        if job is None:
            raise KeyError(f"任务不存在：{job_id}")
        return job

    def recoverable_jobs(self) -> list[dict[str, Any]]:
        """Move persisted imports back to a safely retryable queued state.

        A running worker cannot survive a Python process restart, but its
        source/options and staging path can.  On recovery we re-resolve the
        source (CDN URLs may have expired), keep the staging directory, and
        create a new attempt record instead of lying that the old thread is
        still alive.
        """
        now = time.time()
        job_ids: list[str] = []
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                """
                SELECT jobs.id, jobs.status, job_details.attempt,
                       job_details.cancel_requested_at
                FROM jobs
                JOIN job_details ON job_details.job_id = jobs.id
                WHERE jobs.status IN ('waiting', 'running')
                ORDER BY jobs.created_at ASC
                """
            ).fetchall()
            for row in rows:
                job_id = str(row["id"])
                attempt = int(row["attempt"])
                if row["cancel_requested_at"] is not None:
                    # A cancellation request may have been persisted just
                    # before the service stopped.  There is no live worker
                    # after restart to observe that flag, so settle it here
                    # instead of leaving a permanently "running" task.
                    connection.execute(
                        """
                        UPDATE job_attempts
                        SET status = 'cancelled', phase = 'cancelled',
                            stage = '服务重启时确认取消',
                            error_code = 'cancelled', error = '',
                            finished_at = COALESCE(finished_at, ?),
                            updated_at = ?
                        WHERE job_id = ? AND attempt = ?
                        """,
                        (now, now, job_id, attempt),
                    )
                    connection.execute(
                        """
                        UPDATE jobs
                        SET status = 'cancelled', stage = '服务重启时确认取消',
                            progress = 0, eta = '可重试', error = '',
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (now, job_id),
                    )
                    connection.execute(
                        """
                        UPDATE job_details
                        SET phase = 'cancelled', error_code = 'cancelled',
                            completed_at = COALESCE(completed_at, ?),
                            updated_at = ?
                        WHERE job_id = ?
                        """,
                        (now, now, job_id),
                    )
                    continue
                if row["status"] == "running":
                    connection.execute(
                        """
                        UPDATE job_attempts
                        SET status = 'interrupted', phase = 'interrupted',
                            stage = '服务重启，等待恢复',
                            error_code = 'service_restarted',
                            error = '执行进程退出；将重新解析片源后继续。',
                            finished_at = ?, updated_at = ?
                        WHERE job_id = ? AND attempt = ?
                        """,
                        (now, now, job_id, attempt),
                    )
                    attempt += 1
                    connection.execute(
                        """
                        INSERT INTO job_attempts (
                            job_id, attempt, status, phase, stage,
                            progress, updated_at
                        )
                        VALUES (?, ?, 'waiting', 'queued',
                                '服务重启后等待恢复', 0, ?)
                        """,
                        (job_id, attempt, now),
                    )
                connection.execute(
                    """
                    UPDATE jobs
                    SET status = 'waiting', stage = '服务重启后等待恢复',
                        progress = 0, eta = '将重新解析 B站片源', error = '',
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (now, job_id),
                )
                connection.execute(
                    """
                    UPDATE job_details
                    SET phase = 'queued', attempt = ?, error_code = '',
                        started_at = NULL, completed_at = NULL, updated_at = ?
                    WHERE job_id = ?
                    """,
                    (attempt, now, job_id),
                )
                job_ids.append(job_id)
        restored: list[dict[str, Any]] = []
        for job_id in job_ids:
            job = self.get_job(job_id)
            spec = self.get_job_spec(job_id)
            if job is not None and spec is not None:
                restored.append({"job": job, "spec": spec})
        return restored

    def upsert_source_version(
        self,
        *,
        source_id: str,
        song_id: str,
        bvid: str,
        cid: int,
        page: int,
        audio_id: int,
        video_id: int,
        source: dict[str, Any],
    ) -> None:
        now = time.time()
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO source_versions (
                    id, song_id, bvid, cid, page, audio_id, video_id,
                    source_json, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    song_id = excluded.song_id,
                    bvid = excluded.bvid,
                    cid = excluded.cid,
                    page = excluded.page,
                    audio_id = excluded.audio_id,
                    video_id = excluded.video_id,
                    source_json = excluded.source_json,
                    updated_at = excluded.updated_at
                """,
                (
                    source_id,
                    song_id,
                    bvid,
                    cid,
                    page,
                    audio_id,
                    video_id,
                    json.dumps(
                        source,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    now,
                    now,
                ),
            )

    def create_media_build(
        self,
        *,
        build_id: str,
        song_id: str,
        job_id: str,
        source_version_id: str,
        pipeline_version: str,
    ) -> None:
        now = time.time()
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO media_builds (
                    id, song_id, job_id, source_version_id, pipeline_version,
                    status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, 'building', ?, ?)
                """,
                (
                    build_id,
                    song_id,
                    job_id,
                    source_version_id,
                    pipeline_version,
                    now,
                    now,
                ),
            )

    def publish_media_build(
        self,
        *,
        build_id: str,
        manifest_path: str,
        assets: list[dict[str, Any]],
    ) -> None:
        """Record a verified, already atomically-published build and assets."""
        now = time.time()
        with self._lock, self._transaction() as connection:
            build = connection.execute(
                "SELECT id FROM media_builds WHERE id = ?",
                (build_id,),
            ).fetchone()
            if build is None:
                raise KeyError(f"媒体构建不存在：{build_id}")
            connection.execute(
                "DELETE FROM media_assets WHERE build_id = ?",
                (build_id,),
            )
            for asset in assets:
                connection.execute(
                    """
                    INSERT INTO media_assets (
                        id, build_id, kind, relative_path, bytes, sha256,
                        duration_seconds, format_json, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(asset["id"]),
                        build_id,
                        str(asset["kind"]),
                        str(asset["relativePath"]),
                        int(asset["bytes"]),
                        str(asset["sha256"]),
                        asset.get("durationSeconds"),
                        json.dumps(
                            asset.get("format") or {},
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                        now,
                    ),
                )
            connection.execute(
                """
                UPDATE media_builds
                SET status = 'published', manifest_path = ?, error = '',
                    published_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (manifest_path, now, now, build_id),
            )

    def fail_media_build(self, build_id: str, error: str) -> None:
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                UPDATE media_builds
                SET status = 'failed', error = ?, updated_at = ?
                WHERE id = ?
                """,
                (error[:2000], time.time(), build_id),
            )

    def save_lyrics(
        self,
        song_id: str,
        candidate: LyricCandidate,
    ) -> dict[str, Any]:
        now = time.time()
        with self._lock, self._connection() as connection:
            connection.execute(
                """
                INSERT INTO lyrics (
                    song_id, candidate_id, provider, title, artist,
                    album, duration, sync_type, lyric,
                    translated_lyric, selected_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(song_id) DO UPDATE SET
                    candidate_id = excluded.candidate_id,
                    provider = excluded.provider,
                    title = excluded.title,
                    artist = excluded.artist,
                    album = excluded.album,
                    duration = excluded.duration,
                    sync_type = excluded.sync_type,
                    lyric = excluded.lyric,
                    translated_lyric = excluded.translated_lyric,
                    selected_at = excluded.selected_at
                """,
                (
                    song_id,
                    candidate.id,
                    candidate.provider,
                    candidate.title,
                    candidate.artist,
                    candidate.album,
                    candidate.duration,
                    candidate.sync_type,
                    candidate.lyric,
                    candidate.translated_lyric,
                    now,
                ),
            )
        selected = self.get_lyrics(song_id)
        if selected is None:
            raise RuntimeError("歌词写入后无法读取")
        return selected

    def get_lyrics(self, song_id: str) -> dict[str, Any] | None:
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM lyrics WHERE song_id = ?",
                (song_id,),
            ).fetchone()
        if row is None:
            return None
        lyric = str(row["lyric"])
        translated = str(row["translated_lyric"])
        lines = parse_lrc(lyric)
        source_word_lines = parse_word_lrc(lyric)
        return {
            "songId": row["song_id"],
            "candidateId": row["candidate_id"],
            "provider": row["provider"],
            "title": row["title"],
            "artist": row["artist"],
            "album": row["album"],
            "duration": float(row["duration"]),
            "syncType": row["sync_type"],
            "wordTiming": (
                "source"
                if source_word_lines
                else "none"
            ),
            "lyric": lyric,
            "translatedLyric": translated,
            "lines": [
                line.public_dict()
                for line in lines
            ],
            "translatedLines": [
                line.public_dict()
                for line in parse_lrc(translated)
            ],
            "wordLines": [
                line.public_dict()
                for line in source_word_lines
            ],
            "selectedAt": float(row["selected_at"]),
        }

    # ------------------------------------------------------------------
    # Persisted room state
    # ------------------------------------------------------------------
    # These methods intentionally live beside the existing catalog instead of
    # introducing a second database.  A low-spec installation has one SQLite
    # file, one WAL and one backup unit; keeping all durable KTV metadata in
    # that unit makes restart semantics much easier to reason about.

    @staticmethod
    def _room_id(value: str) -> str:
        room_id = str(value or "").strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", room_id):
            raise ValueError("房间 ID 只能包含小写字母、数字、- 或 _")
        return room_id

    @staticmethod
    def _command_id(value: str) -> str:
        command_id = str(value or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{7,127}", command_id):
            raise ValueError("command_id 必须是 8–128 位安全字符")
        return command_id

    @staticmethod
    def _token_hash(token: str) -> str:
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @staticmethod
    def _queue_entry_from_row(
        row: sqlite3.Row,
        *,
        viewer_session_id: str = "",
        include_owner: bool = False,
    ) -> dict[str, Any]:
        item = {
            "id": row["id"],
            "songId": row["song_id"],
            "singer": row["singer"],
            "position": int(row["position"]),
            "status": row["status"],
            "createdAt": float(row["created_at"]),
            "updatedAt": float(row["updated_at"]),
            "isOwn": bool(
                viewer_session_id
                and row["requested_by_session_id"] == viewer_session_id
            ),
        }
        if include_owner:
            item["requestedBySessionId"] = row["requested_by_session_id"]
        return item

    @staticmethod
    def _player_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "status": row["status"],
            "songId": row["song_id"],
            "queueItemId": row["queue_entry_id"],
            "singer": row["singer"],
            "mode": row["mode"],
            "positionSeconds": float(row["position_seconds"]),
            "pitch": int(row["pitch"]),
            "tempo": float(row["tempo"]),
            "musicVolume": int(row["music_volume"]),
            "updatedAt": float(row["updated_at"]),
        }

    def _ensure_room_in_connection(
        self,
        connection: sqlite3.Connection,
        room_id: str,
        *,
        name: str | None = None,
    ) -> None:
        now = time.time()
        connection.execute(
            """
            INSERT OR IGNORE INTO rooms (
                id, name, revision, created_at, updated_at
            ) VALUES (?, ?, 0, ?, ?)
            """,
            (room_id, (name or f"包厢 {room_id}")[:80], now, now),
        )
        connection.execute(
            """
            INSERT OR IGNORE INTO player_state (
                room_id, status, song_id, queue_entry_id, singer, mode,
                position_seconds, pitch, tempo, music_volume, updated_at
            ) VALUES (?, 'paused', '', '', '', 'accompaniment', 0, 0, 1, 82, ?)
            """,
            (room_id, now),
        )

    def ensure_room(
        self,
        room_id: str,
        *,
        name: str | None = None,
    ) -> dict[str, Any]:
        normalized = self._room_id(room_id)
        with self._lock, self._transaction() as connection:
            self._ensure_room_in_connection(connection, normalized, name=name)
            row = connection.execute(
                "SELECT * FROM rooms WHERE id = ?",
                (normalized,),
            ).fetchone()
            if row is None:  # Defensive; INSERT OR IGNORE above must create it.
                raise RuntimeError("房间创建后无法读取")
            return {
                "id": row["id"],
                "name": row["name"],
                "revision": int(row["revision"]),
                "createdAt": float(row["created_at"]),
                "updatedAt": float(row["updated_at"]),
            }

    def _room_snapshot_from_connection(
        self,
        connection: sqlite3.Connection,
        room_id: str,
        *,
        viewer_session_id: str = "",
    ) -> dict[str, Any]:
        room = connection.execute(
            "SELECT * FROM rooms WHERE id = ?",
            (room_id,),
        ).fetchone()
        player = connection.execute(
            "SELECT * FROM player_state WHERE room_id = ?",
            (room_id,),
        ).fetchone()
        if room is None or player is None:
            raise KeyError(f"房间不存在：{room_id}")
        queue_rows = connection.execute(
            """
            SELECT * FROM queue_entries
            WHERE room_id = ? AND status = 'pending'
            ORDER BY position ASC, created_at ASC, id ASC
            """,
            (room_id,),
        ).fetchall()
        history_rows = connection.execute(
            """
            SELECT * FROM queue_entries
            WHERE room_id = ? AND status IN ('singing', 'played', 'finished')
            ORDER BY (status = 'singing') DESC, updated_at DESC, created_at DESC, id DESC
            LIMIT 30
            """,
            (room_id,),
        ).fetchall()
        # Count starts, including the active entry. A pause/resume, replay
        # or command retry refers to the same entry. Never count cancellations.
        ranking_rows = connection.execute(
            """
            SELECT song_id, COUNT(*) AS starts, MAX(updated_at) AS latest
            FROM queue_entries
            WHERE room_id = ? AND status IN ('singing', 'played', 'finished')
            GROUP BY song_id ORDER BY starts DESC, latest DESC, song_id
            """,
            (room_id,),
        ).fetchall()
        event_row = connection.execute(
            "SELECT COALESCE(MAX(id), 0) AS latest_id FROM room_events WHERE room_id = ?",
            (room_id,),
        ).fetchone()
        return {
            "room": {
                "id": room["id"],
                "name": room["name"],
                "revision": int(room["revision"]),
            },
            "revision": int(room["revision"]),
            "eventId": int(event_row["latest_id"] if event_row else 0),
            "queue": [
                self._queue_entry_from_row(
                    row,
                    viewer_session_id=viewer_session_id,
                )
                for row in queue_rows
            ],
            "history": [
                self._queue_entry_from_row(
                    row,
                    viewer_session_id=viewer_session_id,
                )
                for row in history_rows
            ],
            "ranking": [
                {"songId": row["song_id"], "count": row["starts"]}
                for row in ranking_rows
            ],
            "player": self._player_from_row(player),
            "serverTime": int(time.time()),
        }

    def room_snapshot(
        self,
        room_id: str,
        *,
        viewer_session_id: str = "",
    ) -> dict[str, Any]:
        normalized = self._room_id(room_id)
        # Ensure first so a new room consistently has both its room and player
        # rows before a read-only snapshot connection is opened.
        self.ensure_room(normalized)
        with self._lock, self._connection() as connection:
            return self._room_snapshot_from_connection(
                connection,
                normalized,
                viewer_session_id=viewer_session_id,
            )

    @staticmethod
    def _decode_command_response(value: object) -> dict[str, Any] | None:
        try:
            payload = json.loads(str(value))
        except (TypeError, json.JSONDecodeError):
            return None
        return payload if isinstance(payload, dict) else None

    def _previous_command_response(
        self,
        connection: sqlite3.Connection,
        room_id: str,
        command_id: str,
    ) -> dict[str, Any] | None:
        row = connection.execute(
            """
            SELECT response_json FROM room_commands
            WHERE room_id = ? AND command_id = ?
            """,
            (room_id, command_id),
        ).fetchone()
        if row is None:
            return None
        response = self._decode_command_response(row["response_json"])
        if response is None:
            raise RuntimeError("已保存的房间命令响应损坏")
        response["replayed"] = True
        return response

    @staticmethod
    def _remember_command(
        connection: sqlite3.Connection,
        room_id: str,
        command_id: str,
        response: dict[str, Any],
    ) -> None:
        connection.execute(
            """
            INSERT INTO room_commands (
                room_id, command_id, response_json, created_at
            ) VALUES (?, ?, ?, ?)
            """,
            (
                room_id,
                command_id,
                json.dumps(response, ensure_ascii=False, separators=(",", ":")),
                time.time(),
            ),
        )

    def _assert_expected_revision(
        self,
        connection: sqlite3.Connection,
        room_id: str,
        expected_revision: int,
        *,
        viewer_session_id: str = "",
    ) -> None:
        if isinstance(expected_revision, bool) or not isinstance(
            expected_revision,
            int,
        ):
            raise ValueError("expected_revision 必须是整数")
        row = connection.execute(
            "SELECT revision FROM rooms WHERE id = ?",
            (room_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"房间不存在：{room_id}")
        actual_revision = int(row["revision"])
        if expected_revision != actual_revision:
            raise RoomRevisionConflict(
                expected_revision=expected_revision,
                actual_revision=actual_revision,
                snapshot=self._room_snapshot_from_connection(
                    connection,
                    room_id,
                    viewer_session_id=viewer_session_id,
                ),
            )

    @staticmethod
    def _bump_room_revision(
        connection: sqlite3.Connection,
        room_id: str,
    ) -> int:
        now = time.time()
        connection.execute(
            """
            UPDATE rooms
            SET revision = revision + 1, updated_at = ?
            WHERE id = ?
            """,
            (now, room_id),
        )
        row = connection.execute(
            "SELECT revision FROM rooms WHERE id = ?",
            (room_id,),
        ).fetchone()
        if row is None:
            raise KeyError(f"房间不存在：{room_id}")
        return int(row["revision"])

    @staticmethod
    def _append_room_event(
        connection: sqlite3.Connection,
        *,
        room_id: str,
        revision: int,
        event_type: str,
        payload: dict[str, Any],
        actor_session_id: str,
        command_id: str,
    ) -> int:
        cursor = connection.execute(
            """
            INSERT INTO room_events (
                room_id, revision, type, payload_json, actor_session_id,
                command_id, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                room_id,
                revision,
                event_type,
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
                actor_session_id,
                command_id,
                time.time(),
            ),
        )
        return int(cursor.lastrowid)

    @staticmethod
    def _renumber_pending_queue(
        connection: sqlite3.Connection,
        room_id: str,
    ) -> None:
        rows = connection.execute(
            """
            SELECT id FROM queue_entries
            WHERE room_id = ? AND status = 'pending'
            ORDER BY position ASC, created_at ASC, id ASC
            """,
            (room_id,),
        ).fetchall()
        now = time.time()
        for position, row in enumerate(rows, start=1):
            connection.execute(
                """
                UPDATE queue_entries
                SET position = ?, updated_at = ?
                WHERE id = ?
                """,
                (position, now, row["id"]),
            )

    # ------------------------------------------------------------------
    # Device sessions and QR join credentials
    # ------------------------------------------------------------------

    def _create_session_in_connection(
        self,
        connection: sqlite3.Connection,
        *,
        room_id: str,
        role: str,
        display_name: str,
        ttl_seconds: float,
    ) -> dict[str, Any]:
        if role not in {"host", "guest", "display", "worker"}:
            raise ValueError("未知房间角色")
        if not math.isfinite(ttl_seconds) or ttl_seconds <= 0:
            raise ValueError("会话有效期无效")
        now = time.time()
        session_id = f"session-{uuid.uuid4().hex}"
        token = secrets.token_urlsafe(32)
        expires_at = now + min(float(ttl_seconds), 31 * 24 * 60 * 60)
        connection.execute(
            """
            INSERT INTO device_sessions (
                id, token_hash, room_id, role, display_name, expires_at,
                last_seen_at, revoked_at, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, ?)
            """,
            (
                session_id,
                self._token_hash(token),
                room_id,
                role,
                str(display_name or "").strip()[:32],
                expires_at,
                now,
                now,
            ),
        )
        return {
            "id": session_id,
            "token": token,
            "roomId": room_id,
            "role": role,
            "displayName": str(display_name or "").strip()[:32],
            "expiresAt": expires_at,
        }

    def create_session(
        self,
        room_id: str,
        *,
        role: str,
        display_name: str = "",
        ttl_seconds: float = 12 * 60 * 60,
    ) -> dict[str, Any]:
        normalized = self._room_id(room_id)
        with self._lock, self._transaction() as connection:
            self._ensure_room_in_connection(connection, normalized)
            return self._create_session_in_connection(
                connection,
                room_id=normalized,
                role=role,
                display_name=display_name,
                ttl_seconds=ttl_seconds,
            )

    def get_session(
        self,
        token: str,
        *,
        touch: bool = True,
    ) -> dict[str, Any] | None:
        raw_token = str(token or "").strip()
        if not raw_token or len(raw_token) > 512:
            return None
        now = time.time()
        with self._lock, self._connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM device_sessions
                WHERE token_hash = ? AND revoked_at IS NULL AND expires_at > ?
                """,
                (self._token_hash(raw_token), now),
            ).fetchone()
            if row is None:
                return None
            if touch:
                connection.execute(
                    "UPDATE device_sessions SET last_seen_at = ? WHERE id = ?",
                    (now, row["id"]),
                )
            return {
                "id": row["id"],
                "roomId": row["room_id"],
                "role": row["role"],
                "displayName": row["display_name"],
                "expiresAt": float(row["expires_at"]),
                "lastSeenAt": now if touch else float(row["last_seen_at"]),
            }

    def revoke_session(self, token: str) -> bool:
        raw_token = str(token or "").strip()
        if not raw_token:
            return False
        with self._lock, self._connection() as connection:
            cursor = connection.execute(
                """
                UPDATE device_sessions
                SET revoked_at = ?
                WHERE token_hash = ? AND revoked_at IS NULL
                """,
                (time.time(), self._token_hash(raw_token)),
            )
        return cursor.rowcount > 0

    def create_join_token(
        self,
        room_id: str,
        *,
        ttl_seconds: float = 15 * 60,
    ) -> str:
        normalized = self._room_id(room_id)
        if not math.isfinite(ttl_seconds) or not 30 <= ttl_seconds <= 24 * 60 * 60:
            raise ValueError("加入码有效期必须在 30 秒到 24 小时之间")
        token = secrets.token_urlsafe(24)
        now = time.time()
        with self._lock, self._transaction() as connection:
            self._ensure_room_in_connection(connection, normalized)
            # One active QR credential per room is easy to revoke and avoids a
            # growing pile of equally valid links in a small home deployment.
            connection.execute(
                """
                UPDATE room_join_tokens
                SET revoked_at = ?
                WHERE room_id = ? AND revoked_at IS NULL
                """,
                (now, normalized),
            )
            connection.execute(
                """
                INSERT INTO room_join_tokens (
                    token_hash, room_id, expires_at, revoked_at, created_at
                ) VALUES (?, ?, ?, NULL, ?)
                """,
                (
                    self._token_hash(token),
                    normalized,
                    now + float(ttl_seconds),
                    now,
                ),
            )
        return token

    def join_room(
        self,
        room_id: str,
        join_token: str,
        *,
        display_name: str = "手机用户",
        ttl_seconds: float = 12 * 60 * 60,
    ) -> dict[str, Any]:
        normalized = self._room_id(room_id)
        raw_token = str(join_token or "").strip()
        if not raw_token or len(raw_token) > 512:
            raise RoomPermissionError("房间加入码无效或已过期")
        now = time.time()
        with self._lock, self._transaction() as connection:
            self._ensure_room_in_connection(connection, normalized)
            row = connection.execute(
                """
                SELECT * FROM room_join_tokens
                WHERE token_hash = ? AND room_id = ?
                  AND revoked_at IS NULL AND expires_at > ?
                """,
                (self._token_hash(raw_token), normalized, now),
            ).fetchone()
            if row is None:
                raise RoomPermissionError("房间加入码无效或已过期")
            return self._create_session_in_connection(
                connection,
                room_id=normalized,
                role="guest",
                display_name=display_name,
                ttl_seconds=ttl_seconds,
            )

    def room_events_since(
        self,
        room_id: str,
        *,
        after_event_id: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        normalized = self._room_id(room_id)
        after = max(0, int(after_event_id))
        bounded_limit = max(1, min(250, int(limit)))
        self.ensure_room(normalized)
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                """
                SELECT * FROM room_events
                WHERE room_id = ? AND id > ?
                ORDER BY id ASC
                LIMIT ?
                """,
                (normalized, after, bounded_limit + 1),
            ).fetchall()
        has_more = len(rows) > bounded_limit
        rows = rows[:bounded_limit]
        events: list[dict[str, Any]] = []
        for row in rows:
            payload = self._decode_json(row["payload_json"])
            events.append(
                {
                    "id": int(row["id"]),
                    "roomId": row["room_id"],
                    "revision": int(row["revision"]),
                    "type": row["type"],
                    "payload": payload,
                    "createdAt": float(row["created_at"]),
                }
            )
        return {"events": events, "hasMore": has_more}

    def get_queue_entry(
        self,
        room_id: str,
        queue_entry_id: str,
    ) -> dict[str, Any] | None:
        normalized = self._room_id(room_id)
        entry_id = str(queue_entry_id or "").strip()
        if not entry_id:
            return None
        self.ensure_room(normalized)
        with self._lock, self._connection() as connection:
            row = connection.execute(
                """
                SELECT * FROM queue_entries
                WHERE room_id = ? AND id = ?
                """,
                (normalized, entry_id),
            ).fetchone()
        return (
            self._queue_entry_from_row(row, include_owner=True)
            if row is not None
            else None
        )

    def enqueue_room_song(
        self,
        room_id: str,
        *,
        song_id: str,
        singer: str,
        requested_by_session_id: str,
        expected_revision: int,
        command_id: str,
    ) -> dict[str, Any]:
        normalized = self._room_id(room_id)
        normalized_song_id = str(song_id or "").strip()
        if not normalized_song_id or len(normalized_song_id) > 255:
            raise ValueError("songId 无效")
        requester = str(requested_by_session_id or "").strip()
        if not requester:
            raise RoomPermissionError("点歌需要有效的房间会话")
        normalized_command_id = self._command_id(command_id)
        normalized_singer = str(singer or "").strip()[:12] or "本桌"
        with self._lock, self._transaction() as connection:
            self._ensure_room_in_connection(connection, normalized)
            previous = self._previous_command_response(
                connection,
                normalized,
                normalized_command_id,
            )
            if previous is not None:
                return previous
            self._assert_expected_revision(
                connection,
                normalized,
                expected_revision,
                viewer_session_id=requester,
            )
            position_row = connection.execute(
                """
                SELECT COALESCE(MAX(position), 0) AS max_position
                FROM queue_entries
                WHERE room_id = ? AND status = 'pending'
                """,
                (normalized,),
            ).fetchone()
            position = int(position_row["max_position"] or 0) + 1
            entry_id = f"queue-{uuid.uuid4().hex[:20]}"
            now = time.time()
            connection.execute(
                """
                INSERT INTO queue_entries (
                    id, room_id, song_id, singer, requested_by_session_id,
                    position, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                """,
                (
                    entry_id,
                    normalized,
                    normalized_song_id,
                    normalized_singer,
                    requester,
                    position,
                    now,
                    now,
                ),
            )
            revision = self._bump_room_revision(connection, normalized)
            event_id = self._append_room_event(
                connection,
                room_id=normalized,
                revision=revision,
                event_type="queue.changed",
                payload={
                    "action": "added",
                    "entryId": entry_id,
                    "songId": normalized_song_id,
                },
                actor_session_id=requester,
                command_id=normalized_command_id,
            )
            row = connection.execute(
                "SELECT * FROM queue_entries WHERE id = ?",
                (entry_id,),
            ).fetchone()
            if row is None:
                raise RuntimeError("队列条目写入后无法读取")
            snapshot = self._room_snapshot_from_connection(
                connection,
                normalized,
                viewer_session_id=requester,
            )
            response = {
                "item": self._queue_entry_from_row(
                    row,
                    viewer_session_id=requester,
                ),
                "queue": snapshot["queue"],
                "player": snapshot["player"],
                "snapshot": snapshot,
                "revision": revision,
                "eventId": event_id,
            }
            self._remember_command(
                connection,
                normalized,
                normalized_command_id,
                response,
            )
            return response

    def remove_room_queue_entry(
        self,
        room_id: str,
        queue_entry_id: str,
        *,
        actor_session_id: str,
        can_manage: bool,
        expected_revision: int,
        command_id: str,
    ) -> dict[str, Any]:
        normalized = self._room_id(room_id)
        entry_id = str(queue_entry_id or "").strip()
        actor = str(actor_session_id or "").strip()
        if not entry_id:
            raise ValueError("队列条目 ID 不能为空")
        if not actor:
            raise RoomPermissionError("移除点歌需要有效的房间会话")
        normalized_command_id = self._command_id(command_id)
        with self._lock, self._transaction() as connection:
            self._ensure_room_in_connection(connection, normalized)
            previous = self._previous_command_response(
                connection,
                normalized,
                normalized_command_id,
            )
            if previous is not None:
                return previous
            self._assert_expected_revision(
                connection,
                normalized,
                expected_revision,
                viewer_session_id=actor,
            )
            row = connection.execute(
                """
                SELECT * FROM queue_entries
                WHERE room_id = ? AND id = ? AND status = 'pending'
                """,
                (normalized, entry_id),
            ).fetchone()
            if row is None:
                raise KeyError(f"已点队列中不存在：{entry_id}")
            if not can_manage and row["requested_by_session_id"] != actor:
                raise RoomPermissionError("客人只能撤回自己尚未开始的点歌")
            now = time.time()
            connection.execute(
                """
                UPDATE queue_entries
                SET status = 'cancelled', updated_at = ?
                WHERE id = ?
                """,
                (now, entry_id),
            )
            self._renumber_pending_queue(connection, normalized)
            revision = self._bump_room_revision(connection, normalized)
            event_id = self._append_room_event(
                connection,
                room_id=normalized,
                revision=revision,
                event_type="queue.changed",
                payload={"action": "removed", "entryId": entry_id},
                actor_session_id=actor,
                command_id=normalized_command_id,
            )
            item = self._queue_entry_from_row(
                row,
                viewer_session_id=actor,
            )
            item["status"] = "cancelled"
            item["updatedAt"] = now
            snapshot = self._room_snapshot_from_connection(
                connection,
                normalized,
                viewer_session_id=actor,
            )
            response = {
                "item": item,
                "queue": snapshot["queue"],
                "player": snapshot["player"],
                "snapshot": snapshot,
                "revision": revision,
                "eventId": event_id,
            }
            self._remember_command(
                connection,
                normalized,
                normalized_command_id,
                response,
            )
            return response

    def prioritize_room_queue_entry(
        self,
        room_id: str,
        queue_entry_id: str,
        *,
        actor_session_id: str,
        expected_revision: int,
        command_id: str,
    ) -> dict[str, Any]:
        normalized = self._room_id(room_id)
        entry_id = str(queue_entry_id or "").strip()
        actor = str(actor_session_id or "").strip()
        if not entry_id:
            raise ValueError("队列条目 ID 不能为空")
        normalized_command_id = self._command_id(command_id)
        with self._lock, self._transaction() as connection:
            self._ensure_room_in_connection(connection, normalized)
            previous = self._previous_command_response(
                connection,
                normalized,
                normalized_command_id,
            )
            if previous is not None:
                return previous
            self._assert_expected_revision(
                connection,
                normalized,
                expected_revision,
                viewer_session_id=actor,
            )
            rows = connection.execute(
                """
                SELECT * FROM queue_entries
                WHERE room_id = ? AND status = 'pending'
                ORDER BY position ASC, created_at ASC, id ASC
                """,
                (normalized,),
            ).fetchall()
            target_index = next(
                (
                    index
                    for index, row in enumerate(rows)
                    if row["id"] == entry_id
                ),
                None,
            )
            if target_index is None:
                raise KeyError(f"已点队列中不存在：{entry_id}")
            target = rows[target_index]
            if target_index:
                rows.insert(0, rows.pop(target_index))
                now = time.time()
                for position, row in enumerate(rows, start=1):
                    connection.execute(
                        """
                        UPDATE queue_entries
                        SET position = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (position, now, row["id"]),
                    )
                revision = self._bump_room_revision(connection, normalized)
                event_id = self._append_room_event(
                    connection,
                    room_id=normalized,
                    revision=revision,
                    event_type="queue.changed",
                    payload={"action": "prioritized", "entryId": entry_id},
                    actor_session_id=actor,
                    command_id=normalized_command_id,
                )
            else:
                room_row = connection.execute(
                    "SELECT revision FROM rooms WHERE id = ?",
                    (normalized,),
                ).fetchone()
                revision = int(room_row["revision"])
                event_id = 0
            refreshed = connection.execute(
                "SELECT * FROM queue_entries WHERE id = ?",
                (entry_id,),
            ).fetchone()
            if refreshed is None:
                raise RuntimeError("优先队列条目读取失败")
            snapshot = self._room_snapshot_from_connection(
                connection,
                normalized,
                viewer_session_id=actor,
            )
            response = {
                "item": self._queue_entry_from_row(
                    refreshed,
                    viewer_session_id=actor,
                ),
                "queue": snapshot["queue"],
                "player": snapshot["player"],
                "snapshot": snapshot,
                "revision": revision,
                "eventId": event_id,
            }
            self._remember_command(
                connection,
                normalized,
                normalized_command_id,
                response,
            )
            return response

    def clear_room_queue(
        self,
        room_id: str,
        *,
        actor_session_id: str,
        expected_revision: int,
        command_id: str,
    ) -> dict[str, Any]:
        normalized = self._room_id(room_id)
        actor = str(actor_session_id or "").strip()
        normalized_command_id = self._command_id(command_id)
        with self._lock, self._transaction() as connection:
            self._ensure_room_in_connection(connection, normalized)
            previous = self._previous_command_response(
                connection,
                normalized,
                normalized_command_id,
            )
            if previous is not None:
                return previous
            self._assert_expected_revision(
                connection,
                normalized,
                expected_revision,
                viewer_session_id=actor,
            )
            count_row = connection.execute(
                """
                SELECT COUNT(*) AS count FROM queue_entries
                WHERE room_id = ? AND status = 'pending'
                """,
                (normalized,),
            ).fetchone()
            removed = int(count_row["count"] or 0)
            event_id = 0
            if removed:
                now = time.time()
                connection.execute(
                    """
                    UPDATE queue_entries
                    SET status = 'cancelled', updated_at = ?
                    WHERE room_id = ? AND status = 'pending'
                    """,
                    (now, normalized),
                )
                revision = self._bump_room_revision(connection, normalized)
                event_id = self._append_room_event(
                    connection,
                    room_id=normalized,
                    revision=revision,
                    event_type="queue.changed",
                    payload={"action": "cleared", "removed": removed},
                    actor_session_id=actor,
                    command_id=normalized_command_id,
                )
            else:
                room_row = connection.execute(
                    "SELECT revision FROM rooms WHERE id = ?",
                    (normalized,),
                ).fetchone()
                revision = int(room_row["revision"])
            snapshot = self._room_snapshot_from_connection(
                connection,
                normalized,
                viewer_session_id=actor,
            )
            response = {
                "removed": removed,
                "queue": snapshot["queue"],
                "player": snapshot["player"],
                "snapshot": snapshot,
                "revision": revision,
                "eventId": event_id,
            }
            self._remember_command(
                connection,
                normalized,
                normalized_command_id,
                response,
            )
            return response

    @staticmethod
    def _finite_nonnegative(value: object, field_name: str) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{field_name} 必须是数字") from exc
        if not math.isfinite(number):
            raise ValueError(f"{field_name} 必须是有限数字")
        return max(0.0, number)

    def control_room_player(
        self,
        room_id: str,
        *,
        action: str,
        payload: dict[str, Any],
        actor_session_id: str,
        expected_revision: int,
        command_id: str,
    ) -> dict[str, Any]:
        """Apply one persisted player command and append a room event.

        The player state owns the active queue entry.  Entries remain in the
        history as ``singing``, ``played`` or ``finished`` rows rather than being
        deleted, while snapshots expose only ``pending`` entries as the
        upcoming queue.  That makes a restart or a second display unambiguous.
        """
        normalized = self._room_id(room_id)
        normalized_action = str(action or "").strip().lower()
        actor = str(actor_session_id or "").strip()
        normalized_command_id = self._command_id(command_id)
        if normalized_action not in {
            "toggle",
            "play",
            "pause",
            "mode",
            "seek",
            "replay",
            "next",
            "finish",
            "stop",
        }:
            raise ValueError(f"不支持的播放控制：{normalized_action or action}")
        if not actor:
            raise RoomPermissionError("播放控制需要有效的房间会话")
        song_id = str(payload.get("songId") or "").strip()
        queue_item_id = str(payload.get("queueItemId") or "").strip()
        if len(song_id) > 255 or len(queue_item_id) > 255:
            raise ValueError("播放器参数过长")
        with self._lock, self._transaction() as connection:
            self._ensure_room_in_connection(connection, normalized)
            previous_response = self._previous_command_response(
                connection,
                normalized,
                normalized_command_id,
            )
            if previous_response is not None:
                return previous_response
            self._assert_expected_revision(
                connection,
                normalized,
                expected_revision,
                viewer_session_id=actor,
            )
            player_row = connection.execute(
                "SELECT * FROM player_state WHERE room_id = ?",
                (normalized,),
            ).fetchone()
            if player_row is None:
                raise RuntimeError("房间播放器状态不存在")
            player = self._player_from_row(player_row)
            previous_queue_entry_id = str(player["queueItemId"] or "")
            previous_song_id = str(player["songId"] or "")
            # The next entry is the destination. A delayed media-ended event
            # must also identify the performance it intends to finish.
            if (
                normalized_action == "next"
                and payload.get("fromQueueItemId")
                and payload["fromQueueItemId"] != previous_queue_entry_id
            ):
                raise ValueError("当前歌曲已切换")
            next_player = dict(player)
            selected_queue_row: sqlite3.Row | None = None

            def select_pending_queue_entry() -> sqlite3.Row:
                if not queue_item_id:
                    raise ValueError("切换队列歌曲需要 queueItemId")
                row = connection.execute(
                    """
                    SELECT * FROM queue_entries
                    WHERE room_id = ? AND id = ? AND status = 'pending'
                    """,
                    (normalized, queue_item_id),
                ).fetchone()
                if row is None:
                    raise KeyError(f"已点队列中不存在：{queue_item_id}")
                if not song_id:
                    raise ValueError("开始演唱需要 songId")
                if row["song_id"] != song_id:
                    raise ValueError("待唱条目与切换歌曲不一致")
                return row

            if normalized_action == "toggle":
                next_player["status"] = (
                    "paused"
                    if player["status"] == "playing"
                    else "playing"
                )
            elif normalized_action in {"finish", "stop"}:
                if (not previous_song_id or song_id != previous_song_id
                        or (queue_item_id and queue_item_id != previous_queue_entry_id)):
                    raise ValueError("当前歌曲已切换")
                next_player.update(
                    status="paused", songId="", singer="", queueItemId="", positionSeconds=0.0
                )
            elif normalized_action == "pause":
                next_player["status"] = "paused"
            elif normalized_action == "mode":
                mode = str(payload.get("mode") or "").strip()
                if mode not in {"original", "accompaniment"}:
                    raise ValueError("mode 必须是 original 或 accompaniment")
                next_player["mode"] = mode
            elif normalized_action == "seek":
                next_player["positionSeconds"] = self._finite_nonnegative(
                    payload.get("positionSeconds", 0),
                    "positionSeconds",
                )
            elif normalized_action == "replay":
                next_player["positionSeconds"] = 0.0
            elif normalized_action in {"play", "next"}:
                already_current = bool(
                    queue_item_id
                    and queue_item_id == previous_queue_entry_id
                    and song_id == previous_song_id
                )
                if queue_item_id and not already_current:
                    selected_queue_row = select_pending_queue_entry()
                    next_player["songId"] = song_id
                    next_player["queueItemId"] = queue_item_id
                    next_player["singer"] = selected_queue_row["singer"]
                elif song_id:
                    # A direct start gets its own history row without
                    # changing the pending queue or claiming a guest order.
                    next_player["songId"] = song_id
                    if (normalized_action == "next" or song_id != previous_song_id
                            or not previous_queue_entry_id or payload.get("newStart") is True):
                        next_player["queueItemId"] = ""
                        next_player["singer"] = (
                            str(payload.get("singer") or "本桌").strip()[:12]
                            or "本桌"
                        )
                elif normalized_action == "next":
                    raise ValueError("切歌需要 songId")
                next_player["status"] = "playing"
                if normalized_action == "next":
                    next_player["positionSeconds"] = 0.0

            if (
                "positionSeconds" in payload
                and normalized_action not in {"next", "seek", "replay", "finish", "stop"}
            ):
                next_player["positionSeconds"] = self._finite_nonnegative(
                    payload["positionSeconds"],
                    "positionSeconds",
                )

            if (next_player["songId"] and not next_player["queueItemId"]
                    and normalized_action in {"play", "next"}):
                entry_id = f"direct-{uuid.uuid4().hex}"
                now = time.time()
                connection.execute(
                    """
                    INSERT INTO queue_entries (
                        id, room_id, song_id, singer, requested_by_session_id,
                        position, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, 0, 'singing', ?, ?)
                    """,
                    (entry_id, normalized, next_player["songId"],
                     next_player["singer"], actor, now, now),
                )
                next_player["queueItemId"] = entry_id

            current_queue_entry_id = str(next_player["queueItemId"] or "")
            if (
                previous_queue_entry_id
                and previous_queue_entry_id != current_queue_entry_id
            ):
                connection.execute(
                    """
                    UPDATE queue_entries
                    SET status = ?, updated_at = ?
                    WHERE room_id = ? AND id = ? AND status = 'singing'
                    """,
                    (
                        "finished" if normalized_action == "finish" or (
                            normalized_action == "next" and payload.get("ended") is True
                        ) else "played",
                        time.time(), normalized, previous_queue_entry_id,
                    ),
                )
            if selected_queue_row is not None:
                connection.execute(
                    """
                    UPDATE queue_entries
                    SET status = 'singing', updated_at = ?
                    WHERE room_id = ? AND id = ? AND status = 'pending'
                    """,
                    (time.time(), normalized, selected_queue_row["id"]),
                )
                self._renumber_pending_queue(connection, normalized)

            now = time.time()
            connection.execute(
                """
                UPDATE player_state
                SET status = ?, song_id = ?, queue_entry_id = ?, singer = ?,
                    mode = ?, position_seconds = ?, updated_at = ?
                WHERE room_id = ?
                """,
                (
                    next_player["status"],
                    next_player["songId"],
                    next_player["queueItemId"],
                    next_player["singer"],
                    next_player["mode"],
                    float(next_player["positionSeconds"]),
                    now,
                    normalized,
                ),
            )
            revision = self._bump_room_revision(connection, normalized)
            event_id = self._append_room_event(
                connection,
                room_id=normalized,
                revision=revision,
                event_type="player.changed",
                payload={
                    "action": normalized_action,
                    "songId": next_player["songId"],
                    "queueItemId": next_player["queueItemId"],
                },
                actor_session_id=actor,
                command_id=normalized_command_id,
            )
            updated_player_row = connection.execute(
                "SELECT * FROM player_state WHERE room_id = ?",
                (normalized,),
            ).fetchone()
            if updated_player_row is None:
                raise RuntimeError("播放器状态更新后无法读取")
            snapshot = self._room_snapshot_from_connection(
                connection,
                normalized,
                viewer_session_id=actor,
            )
            response = {
                "player": self._player_from_row(updated_player_row),
                "queue": snapshot["queue"],
                "snapshot": snapshot,
                "revision": revision,
                "eventId": event_id,
            }
            self._remember_command(
                connection,
                normalized,
                normalized_command_id,
                response,
            )
            return response

    def remove_song_from_room_queue(
        self,
        room_id: str,
        song_id: str,
        *,
        actor_session_id: str = "",
    ) -> int:
        """Cancel pending entries for a deleted library song.

        The caller must check media/host authorization first.  This method
        keeps persistent room state coherent with the pre-existing catalog
        deletion path and refuses to invalidate the currently playing media.
        """
        normalized = self._room_id(room_id)
        normalized_song_id = str(song_id or "").strip()
        if not normalized_song_id:
            raise ValueError("歌曲 ID 不能为空")
        with self._lock, self._transaction() as connection:
            self._ensure_room_in_connection(connection, normalized)
            player = connection.execute(
                "SELECT song_id FROM player_state WHERE room_id = ?",
                (normalized,),
            ).fetchone()
            if player is not None and player["song_id"] == normalized_song_id:
                raise ValueError("正在演唱或待唱这首歌，请先切换歌曲后再删除")
            row = connection.execute(
                """
                SELECT COUNT(*) AS count FROM queue_entries
                WHERE room_id = ? AND song_id = ? AND status = 'pending'
                """,
                (normalized, normalized_song_id),
            ).fetchone()
            removed = int(row["count"] or 0)
            if not removed:
                return 0
            now = time.time()
            connection.execute(
                """
                UPDATE queue_entries
                SET status = 'cancelled', updated_at = ?
                WHERE room_id = ? AND song_id = ? AND status = 'pending'
                """,
                (now, normalized, normalized_song_id),
            )
            self._renumber_pending_queue(connection, normalized)
            revision = self._bump_room_revision(connection, normalized)
            self._append_room_event(
                connection,
                room_id=normalized,
                revision=revision,
                event_type="queue.changed",
                payload={
                    "action": "song_deleted",
                    "songId": normalized_song_id,
                    "removed": removed,
                },
                actor_session_id=str(actor_session_id or "").strip(),
                command_id="catalog-delete",
            )
            return removed


def _format_duration(seconds: float) -> str:
    total = max(0, round(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"
