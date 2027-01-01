"""SQLite state, album metadata cache, track index, and job persistence."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS albums_cache (
    browse_id TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS tracks (
    video_id TEXT NOT NULL,
    audio_format TEXT NOT NULL,
    title TEXT NOT NULL,
    artist TEXT NOT NULL,
    album_artist TEXT NOT NULL,
    album TEXT NOT NULL,
    track_number INTEGER,
    total_tracks INTEGER,
    disc_number INTEGER,
    total_discs INTEGER,
    year TEXT,
    duration_seconds INTEGER,
    cover_url TEXT,
    artwork_sha256 TEXT,
    local_path TEXT,
    file_size INTEGER,
    rockbox_relpath TEXT,
    status TEXT NOT NULL DEFAULT 'ready',
    updated_at REAL NOT NULL,
    PRIMARY KEY (video_id, audio_format)
);

CREATE TABLE IF NOT EXISTS track_metadata_overrides (
    video_id TEXT PRIMARY KEY,
    overrides_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS ipod_synced_tracks (
    ipod_id TEXT NOT NULL,
    video_id TEXT NOT NULL,
    audio_format TEXT NOT NULL,
    ipod_relpath TEXT NOT NULL,
    file_size INTEGER NOT NULL,
    synced_at REAL NOT NULL,
    PRIMARY KEY (ipod_id, video_id, audio_format)
);

CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    audio_format TEXT NOT NULL,
    storage_mode TEXT NOT NULL,
    status TEXT NOT NULL,
    total_items INTEGER NOT NULL DEFAULT 0,
    completed_items INTEGER NOT NULL DEFAULT 0,
    failed_items INTEGER NOT NULL DEFAULT 0,
    playlists_json TEXT NOT NULL DEFAULT '[]',
    error_message TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS job_items (
    item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL,
    video_id TEXT NOT NULL,
    playlist_id TEXT,
    playlist_title TEXT,
    title TEXT NOT NULL,
    artist TEXT NOT NULL,
    album TEXT NOT NULL,
    cover_url TEXT,
    state TEXT NOT NULL,
    progress REAL NOT NULL DEFAULT 0.0,
    error_message TEXT,
    metadata_json TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL,
    FOREIGN KEY (job_id) REFERENCES jobs(job_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_job_items_job_id ON job_items(job_id);
CREATE INDEX IF NOT EXISTS idx_ipod_synced_video ON ipod_synced_tracks(video_id, audio_format);
"""


class Database:
    """Thread-safe SQLite database wrapper running in WAL mode."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            str(self.db_path),
            timeout=15.0,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA busy_timeout=5000;")
        return conn

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._connect()
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self.connection() as conn:
            conn.executescript(SCHEMA_SQL)

    # --- Album cache ---

    def get_cached_album(self, browse_id: str, max_age_seconds: float = 86400 * 30) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT payload_json, updated_at FROM albums_cache WHERE browse_id = ?",
                (browse_id,),
            ).fetchone()
            if not row:
                return None
            if (time.time() - float(row["updated_at"])) > max_age_seconds:
                return None
            try:
                return json.loads(row["payload_json"])
            except json.JSONDecodeError:
                return None

    def set_cached_album(self, browse_id: str, payload: dict[str, Any]) -> None:
        now = time.time()
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO albums_cache (browse_id, payload_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(browse_id) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (browse_id, json.dumps(payload), now),
            )

    # --- Track index ---

    def upsert_track(self, record: dict[str, Any]) -> None:
        now = time.time()
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO tracks (
                    video_id, audio_format, title, artist, album_artist, album,
                    track_number, total_tracks, disc_number, total_discs, year,
                    duration_seconds, cover_url, artwork_sha256, local_path,
                    file_size, rockbox_relpath, status, updated_at
                ) VALUES (
                    :video_id, :audio_format, :title, :artist, :album_artist, :album,
                    :track_number, :total_tracks, :disc_number, :total_discs, :year,
                    :duration_seconds, :cover_url, :artwork_sha256, :local_path,
                    :file_size, :rockbox_relpath, :status, :updated_at
                )
                ON CONFLICT(video_id, audio_format) DO UPDATE SET
                    title = excluded.title,
                    artist = excluded.artist,
                    album_artist = excluded.album_artist,
                    album = excluded.album,
                    track_number = excluded.track_number,
                    total_tracks = excluded.total_tracks,
                    disc_number = excluded.disc_number,
                    total_discs = excluded.total_discs,
                    year = excluded.year,
                    duration_seconds = excluded.duration_seconds,
                    cover_url = excluded.cover_url,
                    artwork_sha256 = COALESCE(excluded.artwork_sha256, tracks.artwork_sha256),
                    local_path = excluded.local_path,
                    file_size = excluded.file_size,
                    rockbox_relpath = excluded.rockbox_relpath,
                    status = excluded.status,
                    updated_at = excluded.updated_at
                """,
                {
                    "video_id": record["video_id"],
                    "audio_format": record["audio_format"],
                    "title": record.get("title") or "Untitled",
                    "artist": record.get("artist") or "Unknown Artist",
                    "album_artist": record.get("album_artist") or record.get("artist") or "Unknown Artist",
                    "album": record.get("album") or "Unknown Album",
                    "track_number": record.get("track_number"),
                    "total_tracks": record.get("total_tracks"),
                    "disc_number": record.get("disc_number"),
                    "total_discs": record.get("total_discs"),
                    "year": record.get("year"),
                    "duration_seconds": record.get("duration_seconds"),
                    "cover_url": record.get("cover_url"),
                    "artwork_sha256": record.get("artwork_sha256"),
                    "local_path": record.get("local_path"),
                    "file_size": record.get("file_size"),
                    "rockbox_relpath": record.get("rockbox_relpath"),
                    "status": record.get("status", "ready"),
                    "updated_at": now,
                },
            )

    def get_track(self, video_id: str, audio_format: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT * FROM tracks WHERE video_id = ? AND audio_format = ?",
                (video_id, audio_format),
            ).fetchone()
            return dict(row) if row else None

    def get_tracks_for_video(self, video_id: str) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM tracks WHERE video_id = ?",
                (video_id,),
            ).fetchall()
            return [dict(row) for row in rows]

    def get_tracks_map(self, video_ids: list[str], audio_format: str) -> dict[str, dict[str, Any]]:
        if not video_ids:
            return {}
        placeholders = ",".join("?" for _ in video_ids)
        with self.connection() as conn:
            rows = conn.execute(
                f"SELECT * FROM tracks WHERE audio_format = ? AND video_id IN ({placeholders})",
                [audio_format, *video_ids],
            ).fetchall()
            return {row["video_id"]: dict(row) for row in rows}

    def clear_track_local_path(self, video_id: str, audio_format: str) -> None:
        now = time.time()
        with self.connection() as conn:
            conn.execute(
                """
                UPDATE tracks
                SET local_path = NULL, status = 'cleaned_up', updated_at = ?
                WHERE video_id = ? AND audio_format = ?
                """,
                (now, video_id, audio_format),
            )

    # --- User pre-download track metadata overrides ---

    def get_track_metadata_override(self, video_id: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT overrides_json FROM track_metadata_overrides WHERE video_id = ?",
                (video_id,),
            ).fetchone()
            if not row:
                return None
            try:
                parsed = json.loads(row["overrides_json"])
                return parsed if isinstance(parsed, dict) and parsed else None
            except json.JSONDecodeError:
                return None

    def get_track_metadata_overrides_map(
        self, video_ids: list[str]
    ) -> dict[str, dict[str, Any]]:
        clean_ids = [v for v in dict.fromkeys(video_ids) if v]
        if not clean_ids:
            return {}
        placeholders = ",".join("?" for _ in clean_ids)
        with self.connection() as conn:
            rows = conn.execute(
                f"""
                SELECT video_id, overrides_json
                FROM track_metadata_overrides
                WHERE video_id IN ({placeholders})
                """,
                clean_ids,
            ).fetchall()
            out: dict[str, dict[str, Any]] = {}
            for row in rows:
                try:
                    parsed = json.loads(row["overrides_json"])
                    if isinstance(parsed, dict) and parsed:
                        out[row["video_id"]] = parsed
                except json.JSONDecodeError:
                    continue
            return out

    def set_track_metadata_override(
        self, video_id: str, overrides: dict[str, Any]
    ) -> dict[str, Any]:
        if not overrides:
            self.delete_track_metadata_override(video_id)
            return {}
        now = time.time()
        payload = json.dumps(overrides, ensure_ascii=False, sort_keys=True)
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO track_metadata_overrides (video_id, overrides_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(video_id) DO UPDATE SET
                    overrides_json = excluded.overrides_json,
                    updated_at = excluded.updated_at
                """,
                (video_id, payload, now),
            )
        return dict(overrides)

    def delete_track_metadata_override(self, video_id: str) -> bool:
        with self.connection() as conn:
            cur = conn.execute(
                "DELETE FROM track_metadata_overrides WHERE video_id = ?",
                (video_id,),
            )
            return cur.rowcount > 0

    # --- iPod synced tracks ---

    def record_ipod_sync(
        self,
        *,
        ipod_id: str,
        video_id: str,
        audio_format: str,
        ipod_relpath: str,
        file_size: int,
    ) -> None:
        now = time.time()
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO ipod_synced_tracks (
                    ipod_id, video_id, audio_format, ipod_relpath, file_size, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(ipod_id, video_id, audio_format) DO UPDATE SET
                    ipod_relpath = excluded.ipod_relpath,
                    file_size = excluded.file_size,
                    synced_at = excluded.synced_at
                """,
                (ipod_id, video_id, audio_format, ipod_relpath, file_size, now),
            )

    def get_ipod_synced_map(
        self,
        video_ids: list[str],
        audio_format: str,
        ipod_id: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        if not video_ids:
            return {}
        placeholders = ",".join("?" for _ in video_ids)
        with self.connection() as conn:
            if ipod_id:
                rows = conn.execute(
                    f"""
                    SELECT * FROM ipod_synced_tracks
                    WHERE ipod_id = ? AND audio_format = ? AND video_id IN ({placeholders})
                    """,
                    [ipod_id, audio_format, *video_ids],
                ).fetchall()
            else:
                rows = conn.execute(
                    f"""
                    SELECT * FROM ipod_synced_tracks
                    WHERE audio_format = ? AND video_id IN ({placeholders})
                    """,
                    [audio_format, *video_ids],
                ).fetchall()
            return {row["video_id"]: dict(row) for row in rows}

    # --- Jobs & job items ---

    def create_job(
        self,
        *,
        job_id: str,
        mode: str,
        audio_format: str,
        storage_mode: str,
        playlists: list[dict[str, Any]],
        items: list[dict[str, Any]],
    ) -> dict[str, Any]:
        now = time.time()
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO jobs (
                    job_id, mode, audio_format, storage_mode, status,
                    total_items, completed_items, failed_items, playlists_json,
                    error_message, created_at, updated_at
                ) VALUES (?, ?, ?, ?, 'running', ?, 0, 0, ?, NULL, ?, ?)
                """,
                (
                    job_id,
                    mode,
                    audio_format,
                    storage_mode,
                    len(items),
                    json.dumps(playlists),
                    now,
                    now,
                ),
            )
            for item in items:
                conn.execute(
                    """
                    INSERT INTO job_items (
                        job_id, video_id, playlist_id, playlist_title,
                        title, artist, album, cover_url, state, progress,
                        error_message, metadata_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queued', 0.0, NULL, ?, ?)
                    """,
                    (
                        job_id,
                        item["video_id"],
                        item.get("playlist_id"),
                        item.get("playlist_title"),
                        item.get("title") or "Untitled",
                        item.get("artist") or "Unknown Artist",
                        item.get("album") or "Unknown Album",
                        item.get("cover_url"),
                        json.dumps(item),
                        now,
                    ),
                )
        return self.get_job(job_id) or {}

    def update_job_item(
        self,
        item_id: int,
        *,
        state: str,
        progress: float | None = None,
        error_message: str | None = None,
    ) -> None:
        now = time.time()
        with self.connection() as conn:
            if progress is not None:
                conn.execute(
                    """
                    UPDATE job_items
                    SET state = ?, progress = ?, error_message = ?, updated_at = ?
                    WHERE item_id = ?
                    """,
                    (state, float(progress), error_message, now, item_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE job_items
                    SET state = ?, error_message = ?, updated_at = ?
                    WHERE item_id = ?
                    """,
                    (state, error_message, now, item_id),
                )

    def update_job_counts_and_status(
        self,
        job_id: str,
        *,
        status: str | None = None,
        completed_items: int | None = None,
        failed_items: int | None = None,
        error_message: str | None = None,
    ) -> None:
        now = time.time()
        fields: list[str] = ["updated_at = ?"]
        params: list[Any] = [now]
        if status is not None:
            fields.append("status = ?")
            params.append(status)
        if completed_items is not None:
            fields.append("completed_items = ?")
            params.append(completed_items)
        if failed_items is not None:
            fields.append("failed_items = ?")
            params.append(failed_items)
        if error_message is not None:
            fields.append("error_message = ?")
            params.append(error_message)
        params.append(job_id)
        with self.connection() as conn:
            conn.execute(
                f"UPDATE jobs SET {', '.join(fields)} WHERE job_id = ?",
                params,
            )

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.connection() as conn:
            job_row = conn.execute(
                "SELECT * FROM jobs WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            if not job_row:
                return None
            items_rows = conn.execute(
                "SELECT * FROM job_items WHERE job_id = ? ORDER BY item_id ASC",
                (job_id,),
            ).fetchall()
            job = dict(job_row)
            try:
                job["playlists"] = json.loads(job.pop("playlists_json", "[]"))
            except json.JSONDecodeError:
                job["playlists"] = []
            items: list[dict[str, Any]] = []
            for row in items_rows:
                d = dict(row)
                try:
                    d["metadata"] = json.loads(d.pop("metadata_json", "{}"))
                except json.JSONDecodeError:
                    d["metadata"] = {}
                items.append(d)
            job["items"] = items
            return job

    def get_latest_job(self) -> dict[str, Any] | None:
        with self.connection() as conn:
            row = conn.execute(
                "SELECT job_id FROM jobs ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
            if not row:
                return None
        return self.get_job(row["job_id"])
