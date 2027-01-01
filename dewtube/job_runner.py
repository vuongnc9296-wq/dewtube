"""Background download/transcode/tag/Rockbox-sync job orchestrator & SSE event broker."""

from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from dewtube.apple_ipod_sync import sync_tracks_to_apple_ipod
from dewtube.browser_cookies import write_temp_netscape_cookies_from_browser_json
from dewtube.artwork_and_tags import (
    extract_clean_year,
    fetch_and_cache_cover_art,
    tag_audio_file,
)
from dewtube.config import AppSettings, ConfigManager
from dewtube.db import Database
from dewtube.downloader import (
    DownloadCancelledError,
    ProgressCallback,
    download_youtube_audio_stream,
    transcode_for_rockbox,
)
from dewtube.rockbox_sync import (
    AUDIO_TRACK_EXTENSIONS,
    RockboxDeviceStatus,
    RockboxNotConnectedError,
    atomic_write_bytes,
    cleanup_mac_copy_after_verified_transfer,
    detect_rockbox_ipod,
    mac_library_track_path,
    run_dot_clean,
    store_track_in_mac_library,
    sync_track_to_ipod,
    write_rockbox_playlist,
)
from dewtube.sanitize import build_rockbox_track_relpath
from dewtube.ytmusic_service import YTMusicService


class JobConflictError(RuntimeError):
    """Raised when attempting to start a new job while another job is active."""


StreamDownloaderFn = Callable[
    [str, Path, ProgressCallback | None, threading.Event | None],
    Path,
]


def _default_stream_downloader(
    video_id: str,
    staging_dir: Path,
    on_progress: ProgressCallback | None,
    cancel_event: threading.Event | None,
) -> Path:
    return download_youtube_audio_stream(
        video_id,
        staging_dir,
        on_progress=on_progress,
        cancel_event=cancel_event,
        enable_pacing_sleep=True,
    )


def _track_metadata_matches_db(
    enriched: dict[str, Any],
    db_row: dict[str, Any] | None,
    rockbox_relpath: str,
) -> bool:
    """Return True iff db_row matches the current target path, tags, and cover URL."""
    if not db_row:
        return False
    exp_title = str(enriched.get("title") or "Untitled").strip()
    exp_artist = str(enriched.get("artist") or "Unknown Artist").strip()
    exp_album_artist = str(
        enriched.get("album_artist") or enriched.get("artist") or "Unknown Artist"
    ).strip()
    exp_album = str(enriched.get("album") or "Unknown Album").strip()
    exp_year = extract_clean_year(enriched.get("year"))
    db_year = extract_clean_year(db_row.get("year"))
    exp_cover = str(enriched.get("cover_url") or "").strip() or None
    db_cover = str(db_row.get("cover_url") or "").strip() or None

    return (
        (db_row.get("rockbox_relpath") or "") == rockbox_relpath
        and str(db_row.get("title") or "").strip() == exp_title
        and str(db_row.get("artist") or "").strip() == exp_artist
        and str(db_row.get("album_artist") or "").strip() == exp_album_artist
        and str(db_row.get("album") or "").strip() == exp_album
        and db_row.get("track_number") == enriched.get("track_number")
        and db_row.get("total_tracks") == enriched.get("total_tracks")
        and db_row.get("disc_number") == enriched.get("disc_number")
        and db_row.get("total_discs") == enriched.get("total_discs")
        and db_year == exp_year
        and db_cover == exp_cover
    )


def _paths_refer_to_same_file(a: Path, b: Path) -> bool:
    """Return True if a and b refer to the same inode (handles case-insensitive APFS/FAT32)."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _remove_stale_managed_track_file(stale_file: Path, library_root: Path) -> None:
    """Delete a renamed DewTube-managed audio file and tidy empty album/artist dirs."""
    try:
        if not stale_file.is_file():
            return
        album_dir = stale_file.parent
        stale_file.unlink(missing_ok=True)
        root_resolved = library_root.resolve()
        album_resolved = album_dir.resolve()
        if root_resolved not in album_resolved.parents:
            return
        remaining_audio = [
            p
            for p in album_resolved.iterdir()
            if p.is_file() and p.suffix.lower() in AUDIO_TRACK_EXTENSIONS
        ]
        if not remaining_audio:
            (album_resolved / "cover.jpg").unlink(missing_ok=True)
            (album_resolved / ".DS_Store").unlink(missing_ok=True)
            if not any(album_resolved.iterdir()):
                artist_dir = album_resolved.parent
                album_resolved.rmdir()
                if artist_dir != root_resolved:
                    ds_artist = artist_dir / ".DS_Store"
                    if ds_artist.is_file() and len(list(artist_dir.iterdir())) == 1:
                        ds_artist.unlink(missing_ok=True)
                    if not any(artist_dir.iterdir()):
                        artist_dir.rmdir()
    except OSError:
        pass


class EventBroker:
    """Thread-safe pub/sub broker delivering job progress updates to FastAPI SSE clients."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = set()

    def subscribe(self) -> tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]:
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        sub = (loop, queue)
        with self._lock:
            self._subscribers.add(sub)
        return sub

    def unsubscribe(
        self, sub: tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]
    ) -> None:
        with self._lock:
            self._subscribers.discard(sub)

    def publish(self, event_type: str, data: dict[str, Any]) -> None:
        message = {
            "event": event_type,
            "timestamp": time.time(),
            "data": data,
        }
        with self._lock:
            subs = list(self._subscribers)

        for loop, queue in subs:
            if loop.is_closed():
                continue

            def _deliver(
                q: asyncio.Queue[dict[str, Any]] = queue,
                msg: dict[str, Any] = message,
            ) -> None:
                if q.full():
                    try:
                        q.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                try:
                    q.put_nowait(msg)
                except asyncio.QueueFull:
                    pass

            try:
                loop.call_soon_threadsafe(_deliver)
            except RuntimeError:
                pass


class JobRunner:
    """Executes offline download and Rockbox sync batches on a background worker thread."""

    def __init__(
        self,
        *,
        config: ConfigManager,
        db: Database,
        ytmusic: YTMusicService,
        broker: EventBroker | None = None,
        volumes_root: Path = Path("/Volumes"),
        stream_downloader: StreamDownloaderFn | None = None,
        artwork_http_get: Callable[[str], bytes] | None = None,
        safety_margin_bytes: int = 4 * 1024 * 1024,
    ) -> None:
        self.config = config
        self.db = db
        self.ytmusic = ytmusic
        self.broker = broker or EventBroker()
        self.volumes_root = volumes_root
        self._uses_default_downloader = stream_downloader is None
        self._stream_downloader = stream_downloader or _default_stream_downloader
        self._artwork_http_get = artwork_http_get
        self._safety_margin_bytes = safety_margin_bytes

        self._lock = threading.RLock()
        self._active_job_id: str | None = None
        self._active_thread: threading.Thread | None = None
        self._cancel_event = threading.Event()

    @property
    def active_job_id(self) -> str | None:
        with self._lock:
            if self._active_thread and not self._active_thread.is_alive():
                self._active_job_id = None
                self._active_thread = None
            return self._active_job_id

    def detect_ipod(self, settings: AppSettings | None = None) -> RockboxDeviceStatus:
        cfg = settings or self.config.load()
        return detect_rockbox_ipod(
            mount_override=cfg.ipod_mount_override,
            volumes_root=self.volumes_root,
        )

    def start_job(
        self,
        *,
        mode: str,
        playlist_ids: list[str],
        video_ids: list[str] | None = None,
        playlist_video_ids: dict[str, list[str]] | None = None,
    ) -> dict[str, Any]:
        """Validate inputs, snapshot playlist tracks, persist job, and launch worker thread."""
        if mode not in ("download_mac", "sync_ipod"):
            raise ValueError(f"Unsupported job mode: {mode!r}")

        clean_playlist_ids = [p.strip() for p in playlist_ids if p and p.strip()]
        if not clean_playlist_ids:
            raise ValueError("Select at least one playlist to start.")

        with self._lock:
            if self.active_job_id is not None:
                raise JobConflictError(
                    "Another download/sync job is already running. Cancel or wait for it first."
                )

            settings = self.config.load()
            ipod_status: RockboxDeviceStatus | None = None
            if mode == "sync_ipod":
                ipod_status = self.detect_ipod(settings)
                if ipod_status.permission_error:
                    raise RockboxNotConnectedError(ipod_status.message)
                if not ipod_status.connected or not ipod_status.mount_path:
                    raise RockboxNotConnectedError(
                        "No Rockbox iPod detected. Plug in your Rockbox iPod or use 'Download Offline to Mac'."
                    )

            filter_set = (
                {v.strip() for v in video_ids if v and v.strip()}
                if video_ids
                else None
            )
            per_playlist_filter: dict[str, set[str]] = {}
            if playlist_video_ids:
                for raw_pid, raw_vids in playlist_video_ids.items():
                    pid_clean = str(raw_pid).strip()
                    if not pid_clean:
                        continue
                    per_playlist_filter[pid_clean] = {
                        str(v).strip() for v in (raw_vids or []) if v and str(v).strip()
                    }

            playlists_plan: list[dict[str, Any]] = []
            unique_tracks: list[dict[str, Any]] = []
            seen_videos: set[str] = set()
            skipped_unavailable = 0

            for pl_id in clean_playlist_ids:
                detail = self.ytmusic.get_playlist_detail(
                    pl_id,
                    enrich_albums=False,
                    audio_format=settings.audio_format,
                    ipod_id=ipod_status.ipod_id if ipod_status else None,
                )
                pl_title = detail["title"]
                active_pl_filter = (
                    per_playlist_filter[pl_id]
                    if pl_id in per_playlist_filter
                    else (
                        per_playlist_filter[detail["id"]]
                        if detail["id"] in per_playlist_filter
                        else filter_set
                    )
                )
                ordered_playlist_tracks: list[dict[str, Any]] = []

                for tr in detail.get("tracks") or []:
                    vid = str(tr.get("video_id") or "").strip()
                    if active_pl_filter is not None and vid not in active_pl_filter:
                        continue
                    if not vid or not tr.get("is_available", True):
                        skipped_unavailable += 1
                        continue
                    ordered_playlist_tracks.append(tr)
                    if vid not in seen_videos:
                        seen_videos.add(vid)
                        unique_tracks.append(tr)

                playlists_plan.append(
                    {
                        "id": detail["id"],
                        "title": pl_title,
                        "tracks": ordered_playlist_tracks,
                    }
                )

            if not unique_tracks:
                raise ValueError(
                    "No downloadable tracks found in the selection (tracks may be unavailable on YouTube Music)."
                )

            job_id = uuid.uuid4().hex[:12]
            job_record = self.db.create_job(
                job_id=job_id,
                mode=mode,
                audio_format=settings.audio_format,
                storage_mode=settings.storage_mode,
                playlists=[
                    {"id": p["id"], "title": p["title"], "track_count": len(p["tracks"])}
                    for p in playlists_plan
                ],
                items=unique_tracks,
            )

            self._cancel_event = threading.Event()
            self._active_job_id = job_id
            worker = threading.Thread(
                target=self._run_job_worker,
                kwargs={
                    "job_id": job_id,
                    "mode": mode,
                    "settings": settings,
                    "playlists_plan": playlists_plan,
                    "ipod_status": ipod_status,
                    "skipped_unavailable": skipped_unavailable,
                    "cancel_event": self._cancel_event,
                },
                name=f"dewtube-job-{job_id}",
                daemon=True,
            )
            self._active_thread = worker
            worker.start()

            self.broker.publish(
                "job_started",
                {
                    "job_id": job_id,
                    "mode": mode,
                    "audio_format": settings.audio_format,
                    "storage_mode": settings.storage_mode,
                    "total_items": len(unique_tracks),
                    "skipped_unavailable": skipped_unavailable,
                },
            )
            return job_record

    def cancel_active_job(self) -> dict[str, Any]:
        with self._lock:
            job_id = self.active_job_id
            if not job_id:
                return {"cancelled": False, "message": "No active job is running."}
            self._cancel_event.set()
            self.broker.publish("job_cancelling", {"job_id": job_id})
            return {"cancelled": True, "job_id": job_id}

    def wait_for_active_job(self, timeout: float = 30.0) -> None:
        """Wait for the active background job thread (primarily used by tests)."""
        thread = self._active_thread
        if thread is not None:
            thread.join(timeout=timeout)

    def _run_job_worker(
        self,
        *,
        job_id: str,
        mode: str,
        settings: AppSettings,
        playlists_plan: list[dict[str, Any]],
        ipod_status: RockboxDeviceStatus | None,
        skipped_unavailable: int,
        cancel_event: threading.Event,
    ) -> None:
        completed = 0
        failed = 0
        resolved_tracks_by_vid: dict[str, dict[str, Any]] = {}
        playlists_written: list[str] = []

        job_snapshot = self.db.get_job(job_id) or {}
        items = job_snapshot.get("items") or []
        mac_library_dir = Path(settings.mac_library_dir).expanduser().resolve()
        ipod_mount = (
            Path(ipod_status.mount_path)
            if (ipod_status and ipod_status.mount_path)
            else None
        )
        ipod_id = ipod_status.ipod_id if ipod_status else None

        try:
            for idx, item in enumerate(items, start=1):
                item_id = int(item["item_id"])
                video_id = str(item["video_id"])
                raw_meta = dict(item.get("metadata") or item)

                if cancel_event.is_set():
                    self.db.update_job_item(
                        item_id, state="cancelled", error_message="Cancelled by user"
                    )
                    continue

                try:
                    enriched = self._process_single_track(
                        job_id=job_id,
                        item_id=item_id,
                        item_index=idx,
                        total_items=len(items),
                        video_id=video_id,
                        track_meta=raw_meta,
                        mode=mode,
                        settings=settings,
                        mac_library_dir=mac_library_dir,
                        ipod_mount=ipod_mount,
                        ipod_id=ipod_id,
                        cancel_event=cancel_event,
                    )
                    resolved_tracks_by_vid[video_id] = enriched
                    completed += 1
                    self.db.update_job_counts_and_status(
                        job_id, completed_items=completed, failed_items=failed
                    )
                except DownloadCancelledError:
                    self.db.update_job_item(
                        item_id, state="cancelled", error_message="Cancelled by user"
                    )
                except Exception as exc:
                    failed += 1
                    err_str = str(exc)
                    self.db.update_job_item(
                        item_id, state="failed", error_message=err_str
                    )
                    self.db.update_job_counts_and_status(
                        job_id, completed_items=completed, failed_items=failed
                    )
                    self.broker.publish(
                        "track_failed",
                        {
                            "job_id": job_id,
                            "item_id": item_id,
                            "video_id": video_id,
                            "title": raw_meta.get("title"),
                            "artist": raw_meta.get("artist"),
                            "error": err_str,
                            "completed_items": completed,
                            "failed_items": failed,
                            "total_items": len(items),
                        },
                    )

            # Finalize Rockbox .m3u8 playlists and/or Stock Apple iTunesDB (pygpod)
            apple_db_result: dict[str, Any] | None = None
            if mode == "sync_ipod" and ipod_mount and not cancel_event.is_set():
                sync_target = getattr(settings, "sync_target", "rockbox")
                has_rockbox = bool(ipod_status and ipod_status.has_rockbox_dir)
                has_itunes_db = bool(ipod_status and ipod_status.has_itunes_db)

                # Auto-route to Apple DB if the connected iPod has NO .rockbox folder (pure stock Apple OS)
                if has_itunes_db and not has_rockbox:
                    sync_target = "apple_db"

                if sync_target in ("rockbox", "both") and has_rockbox:
                    for pl in playlists_plan:
                        ready_for_m3u8: list[dict[str, Any]] = []
                        for pl_track in pl["tracks"]:
                            vid = pl_track["video_id"]
                            if vid in resolved_tracks_by_vid:
                                ready_for_m3u8.append(resolved_tracks_by_vid[vid])
                        if ready_for_m3u8:
                            m3u8_path = write_rockbox_playlist(
                                ipod_mount, pl["title"], ready_for_m3u8
                            )
                            playlists_written.append(m3u8_path.name)

                if sync_target in ("apple_db", "both") and has_itunes_db:
                    def _on_apple_progress(current: int, total: int, message: str) -> None:
                        self.broker.publish(
                            "job_finalizing",
                            {
                                "job_id": job_id,
                                "phase": "apple_db",
                                "current": current,
                                "total": total,
                                "message": message,
                            },
                        )

                    apple_db_result = sync_tracks_to_apple_ipod(
                        ipod_mount=ipod_mount,
                        playlists_plan=playlists_plan,
                        resolved_tracks_by_vid=resolved_tracks_by_vid,
                        backup_root=self.config.data_dir / "backups",
                        on_progress=_on_apple_progress,
                    )
                    for pl_name in apple_db_result.get("playlists_updated") or []:
                        label = f"{pl_name} (Apple DB)"
                        if label not in playlists_written:
                            playlists_written.append(label)

                run_dot_clean(ipod_mount)

            if cancel_event.is_set():
                final_status = "cancelled"
            elif failed > 0 and completed == 0:
                final_status = "failed"
            elif failed > 0:
                final_status = "completed_with_errors"
            else:
                final_status = "completed"

            self.db.update_job_counts_and_status(
                job_id,
                status=final_status,
                completed_items=completed,
                failed_items=failed,
            )
            self.broker.publish(
                "job_finished",
                {
                    "job_id": job_id,
                    "mode": mode,
                    "status": final_status,
                    "completed_items": completed,
                    "failed_items": failed,
                    "total_items": len(items),
                    "skipped_unavailable": skipped_unavailable,
                    "playlists_written": playlists_written,
                    "apple_db": apple_db_result,
                },
            )
        except Exception as exc:
            self.db.update_job_counts_and_status(
                job_id,
                status="failed",
                completed_items=completed,
                failed_items=failed,
                error_message=str(exc),
            )
            self.broker.publish(
                "job_finished",
                {
                    "job_id": job_id,
                    "mode": mode,
                    "status": "failed",
                    "error": str(exc),
                    "completed_items": completed,
                    "failed_items": failed,
                    "total_items": len(items),
                },
            )
        finally:
            with self._lock:
                if self._active_job_id == job_id:
                    self._active_job_id = None
                    self._active_thread = None

    def _emit_item_state(
        self,
        *,
        job_id: str,
        item_id: int,
        item_index: int,
        total_items: int,
        track: dict[str, Any],
        state: str,
        progress: float,
        speed_bps: float | None = None,
    ) -> None:
        self.db.update_job_item(item_id, state=state, progress=progress)
        self.broker.publish(
            "track_progress",
            {
                "job_id": job_id,
                "item_id": item_id,
                "item_index": item_index,
                "total_items": total_items,
                "video_id": track.get("video_id"),
                "title": track.get("title"),
                "artist": track.get("artist"),
                "album": track.get("album"),
                "cover_url": track.get("cover_url"),
                "state": state,
                "progress": round(progress, 3),
                "speed_bps": speed_bps,
            },
        )

    def _process_single_track(
        self,
        *,
        job_id: str,
        item_id: int,
        item_index: int,
        total_items: int,
        video_id: str,
        track_meta: dict[str, Any],
        mode: str,
        settings: AppSettings,
        mac_library_dir: Path,
        ipod_mount: Path | None,
        ipod_id: str | None,
        cancel_event: threading.Event,
    ) -> dict[str, Any]:
        enriched = self.ytmusic.enrich_track_metadata(track_meta)
        enriched["audio_format"] = settings.audio_format

        folder_artist = (
            enriched.get("album_artist")
            or enriched.get("primary_artist")
            or enriched.get("artist")
        )
        rockbox_relpath = build_rockbox_track_relpath(
            artist=folder_artist,
            album=enriched.get("album"),
            title=enriched.get("title"),
            track_number=enriched.get("track_number"),
            audio_format=settings.audio_format,
            disc_number=enriched.get("disc_number"),
            total_discs=enriched.get("total_discs"),
        )
        enriched["rockbox_relpath"] = rockbox_relpath

        existing_db = self.db.get_track(video_id, settings.audio_format)
        meta_matches_db = _track_metadata_matches_db(
            enriched, existing_db, rockbox_relpath
        )
        cover_changed_from_db = bool(
            existing_db
            and (str(existing_db.get("cover_url") or "").strip() or None)
            != (str(enriched.get("cover_url") or "").strip() or None)
        )

        # Look up whether DewTube itself previously wrote this exact track to this iPod
        prior_sync = (
            self.db.get_ipod_synced_map(
                [video_id], settings.audio_format, ipod_id=ipod_id
            ).get(video_id)
            if (mode == "sync_ipod" and ipod_id)
            else None
        )
        prior_ipod_path = (
            ipod_mount / Path(str(prior_sync["ipod_relpath"]).lstrip("/"))
            if (mode == "sync_ipod" and ipod_mount is not None and prior_sync and prior_sync.get("ipod_relpath"))
            else None
        )
        ipod_target_path = (
            ipod_mount / Path(rockbox_relpath.lstrip("/"))
            if (mode == "sync_ipod" and ipod_mount is not None)
            else None
        )
        prior_owns_path = bool(
            prior_sync
            and (
                prior_sync.get("ipod_relpath") == rockbox_relpath
                or (
                    prior_ipod_path is not None
                    and ipod_target_path is not None
                    and _paths_refer_to_same_file(prior_ipod_path, ipod_target_path)
                )
            )
        )
        ipod_copy_stale = bool(
            prior_sync
            and (
                prior_sync.get("ipod_relpath") != rockbox_relpath
                or (existing_db is not None and not meta_matches_db)
                or (
                    existing_db is not None
                    and float(existing_db.get("updated_at") or 0.0)
                    > float(prior_sync.get("synced_at") or 0.0)
                )
            )
        )

        # Fast-path 1: If syncing to iPod and a file already exists at the exact target path
        if mode == "sync_ipod" and ipod_mount is not None and ipod_target_path is not None:
            has_local_copy = bool(
                existing_db
                and existing_db.get("local_path")
                and Path(existing_db["local_path"]).is_file()
            )
            if ipod_target_path.is_file() and ipod_target_path.stat().st_size > 0:
                if (
                    prior_owns_path
                    and not has_local_copy
                    and not ipod_copy_stale
                ):
                    # DewTube already synced this exact track with matching metadata.
                    self._sync_sibling_mac_formats(
                        video_id=video_id,
                        active_format=settings.audio_format,
                        enriched=enriched,
                        settings=settings,
                        mac_library_dir=mac_library_dir,
                        cover_jpeg=None,
                        artwork_sha256=None,
                        cancel_event=cancel_event,
                    )
                    self._emit_item_state(
                        job_id=job_id,
                        item_id=item_id,
                        item_index=item_index,
                        total_items=total_items,
                        track=enriched,
                        state="done",
                        progress=1.0,
                    )
                    return enriched
                if not prior_owns_path:
                    # A pre-existing foreign file owns this path; preserve it untouched and
                    # do NOT record it in ipod_synced_tracks as DewTube-managed.
                    self._emit_item_state(
                        job_id=job_id,
                        item_id=item_id,
                        item_index=item_index,
                        total_items=total_items,
                        track=enriched,
                        state="done",
                        progress=1.0,
                    )
                    return enriched

        # Check if tagged file is already cached in Mac library (or needs offline re-tagging)
        mac_file_path: Path | None = None
        retag_source_path: Path | None = None
        if existing_db and existing_db.get("local_path"):
            candidate = Path(existing_db["local_path"])
            if candidate.is_file() and candidate.stat().st_size > 0:
                if meta_matches_db:
                    mac_file_path = candidate
                else:
                    retag_source_path = candidate

        if (
            retag_source_path is None
            and mac_file_path is None
            and existing_db is not None
            and not meta_matches_db
            and mode == "sync_ipod"
            and ipod_mount is not None
            and prior_sync
            and prior_sync.get("ipod_relpath")
        ):
            prior_ipod_file = ipod_mount / Path(str(prior_sync["ipod_relpath"]).lstrip("/"))
            if prior_ipod_file.is_file() and prior_ipod_file.stat().st_size > 0:
                retag_source_path = prior_ipod_file

        if mac_file_path is None and retag_source_path is None and existing_db is None:
            expected_mac = mac_library_track_path(mac_library_dir, rockbox_relpath)
            if expected_mac.is_file() and expected_mac.stat().st_size > 0:
                mac_file_path = expected_mac

        cover_jpeg: bytes | None = None
        artwork_sha256: str | None = None

        if retag_source_path is not None:
            staging_work_dir = Path(
                tempfile.mkdtemp(
                    prefix=f"retag-{video_id}-", dir=str(self.config.staging_dir)
                )
            )
            try:
                if cancel_event.is_set():
                    raise DownloadCancelledError("Cancelled by user.")
                self._emit_item_state(
                    job_id=job_id,
                    item_id=item_id,
                    item_index=item_index,
                    total_items=total_items,
                    track=enriched,
                    state="tagging",
                    progress=0.78,
                )
                staged_audio = staging_work_dir / f"retagged.{settings.audio_format}"
                shutil.copy2(retag_source_path, staged_audio)
                cover_jpeg, artwork_sha256 = fetch_and_cache_cover_art(
                    enriched.get("cover_url"),
                    self.config.artwork_cache_dir,
                    crop_mode=settings.thumbnail_crop_mode,
                    allow_placeholder=True,
                    http_get=self._artwork_http_get,
                )
                tag_audio_file(staged_audio, enriched, cover_jpeg)
                mac_file_path = store_track_in_mac_library(
                    staged_audio,
                    mac_library_dir,
                    rockbox_relpath,
                    cover_jpeg=cover_jpeg,
                )
                if cover_jpeg and cover_changed_from_db:
                    atomic_write_bytes(mac_file_path.parent / "cover.jpg", cover_jpeg)
                if existing_db and existing_db.get("local_path"):
                    old_local = Path(existing_db["local_path"])
                    if (
                        old_local.is_file()
                        and not _paths_refer_to_same_file(old_local, mac_file_path)
                    ):
                        _remove_stale_managed_track_file(old_local, mac_library_dir)
                self.db.upsert_track(
                    {
                        **enriched,
                        "artwork_sha256": artwork_sha256,
                        "local_path": str(mac_file_path),
                        "file_size": mac_file_path.stat().st_size,
                        "rockbox_relpath": rockbox_relpath,
                        "status": "ready",
                    }
                )
            finally:
                shutil.rmtree(staging_work_dir, ignore_errors=True)
        elif mac_file_path is None:
            # Download -> Transcode -> Artwork & Tag -> Save to Mac library
            raw_audio_path: Path | None = None
            staging_work_dir = Path(
                tempfile.mkdtemp(
                    prefix=f"work-{video_id}-", dir=str(self.config.staging_dir)
                )
            )
            try:
                self._emit_item_state(
                    job_id=job_id,
                    item_id=item_id,
                    item_index=item_index,
                    total_items=total_items,
                    track=enriched,
                    state="downloading",
                    progress=0.05,
                )

                def _on_dl_progress(frac: float, speed: float | None) -> None:
                    scaled = 0.05 + (0.50 * max(0.0, min(1.0, frac)))
                    self._emit_item_state(
                        job_id=job_id,
                        item_id=item_id,
                        item_index=item_index,
                        total_items=total_items,
                        track=enriched,
                        state="downloading",
                        progress=scaled,
                        speed_bps=speed,
                    )

                if self._uses_default_downloader and getattr(
                    settings, "use_browser_cookies_for_downloads", False
                ):
                    cookie_file = write_temp_netscape_cookies_from_browser_json(
                        self.config.browser_auth_path
                    )
                    try:
                        raw_audio_path = download_youtube_audio_stream(
                            video_id,
                            staging_work_dir,
                            on_progress=_on_dl_progress,
                            cancel_event=cancel_event,
                            enable_pacing_sleep=True,
                            cookiefile=cookie_file,
                        )
                    finally:
                        if cookie_file is not None and cookie_file.exists():
                            try:
                                cookie_file.unlink()
                            except OSError:
                                pass
                else:
                    raw_audio_path = self._stream_downloader(
                        video_id,
                        staging_work_dir,
                        _on_dl_progress,
                        cancel_event,
                    )

                self._emit_item_state(
                    job_id=job_id,
                    item_id=item_id,
                    item_index=item_index,
                    total_items=total_items,
                    track=enriched,
                    state="transcoding",
                    progress=0.62,
                )
                transcoded_path = staging_work_dir / f"encoded.{settings.audio_format}"
                transcode_for_rockbox(
                    raw_audio_path,
                    transcoded_path,
                    audio_format=settings.audio_format,
                    mp3_quality=settings.mp3_quality,
                    cancel_event=cancel_event,
                )

                self._emit_item_state(
                    job_id=job_id,
                    item_id=item_id,
                    item_index=item_index,
                    total_items=total_items,
                    track=enriched,
                    state="tagging",
                    progress=0.78,
                )
                cover_jpeg, artwork_sha256 = fetch_and_cache_cover_art(
                    enriched.get("cover_url"),
                    self.config.artwork_cache_dir,
                    crop_mode=settings.thumbnail_crop_mode,
                    allow_placeholder=True,
                    http_get=self._artwork_http_get,
                )
                tag_audio_file(transcoded_path, enriched, cover_jpeg)

                mac_file_path = store_track_in_mac_library(
                    transcoded_path,
                    mac_library_dir,
                    rockbox_relpath,
                    cover_jpeg=cover_jpeg,
                )
                self.db.upsert_track(
                    {
                        **enriched,
                        "artwork_sha256": artwork_sha256,
                        "local_path": str(mac_file_path),
                        "file_size": mac_file_path.stat().st_size,
                        "rockbox_relpath": rockbox_relpath,
                        "status": "ready",
                    }
                )
            finally:
                if raw_audio_path is not None and raw_audio_path.parent != staging_work_dir:
                    shutil.rmtree(raw_audio_path.parent, ignore_errors=True)
                shutil.rmtree(staging_work_dir, ignore_errors=True)
        else:
            # Ensure we have cover.jpg bytes ready if syncing cached Mac file to iPod
            if mode == "sync_ipod":
                mac_cover = mac_file_path.parent / "cover.jpg"
                if mac_cover.is_file() and mac_cover.stat().st_size > 0:
                    cover_jpeg = mac_cover.read_bytes()
                else:
                    cover_jpeg, artwork_sha256 = fetch_and_cache_cover_art(
                        enriched.get("cover_url"),
                        self.config.artwork_cache_dir,
                        crop_mode=settings.thumbnail_crop_mode,
                        allow_placeholder=True,
                        http_get=self._artwork_http_get,
                    )

        self._sync_sibling_mac_formats(
            video_id=video_id,
            active_format=settings.audio_format,
            enriched=enriched,
            settings=settings,
            mac_library_dir=mac_library_dir,
            cover_jpeg=cover_jpeg,
            artwork_sha256=artwork_sha256,
            cancel_event=cancel_event,
        )

        # Transfer to Rockbox iPod if requested
        if mode == "sync_ipod":
            if cancel_event.is_set():
                raise DownloadCancelledError("Transfer cancelled by user.")
            if ipod_mount is None:
                raise RockboxNotConnectedError("iPod mount path unavailable.")

            self._emit_item_state(
                job_id=job_id,
                item_id=item_id,
                item_index=item_index,
                total_items=total_items,
                track=enriched,
                state="transferring",
                progress=0.90,
            )
            # Only overwrite an existing, differently-sized iPod file if DewTube itself
            # previously wrote this exact track there; never clobber the user's own music.
            allow_overwrite = prior_owns_path
            sync_res = sync_track_to_ipod(
                mac_file_path,
                ipod_mount,
                rockbox_relpath=rockbox_relpath,
                cover_jpeg=cover_jpeg,
                safety_margin_bytes=self._safety_margin_bytes,
                allow_overwrite=allow_overwrite,
                force_copy=bool(allow_overwrite and ipod_copy_stale),
            )
            if sync_res.get("preserved_foreign_file"):
                # A pre-existing file owns this path; leave it (and the Mac copy) alone.
                self._emit_item_state(
                    job_id=job_id,
                    item_id=item_id,
                    item_index=item_index,
                    total_items=total_items,
                    track=enriched,
                    state="done",
                    progress=1.0,
                )
                return enriched
            if ipod_id:
                self.db.record_ipod_sync(
                    ipod_id=ipod_id,
                    video_id=video_id,
                    audio_format=settings.audio_format,
                    ipod_relpath=rockbox_relpath,
                    file_size=int(sync_res["file_size"]),
                )
            dest_ipod_path = Path(sync_res["dest_path"])
            if cover_jpeg and (cover_changed_from_db or ipod_copy_stale):
                atomic_write_bytes(dest_ipod_path.parent / "cover.jpg", cover_jpeg)
            if (
                prior_ipod_path is not None
                and prior_ipod_path.is_file()
                and not _paths_refer_to_same_file(prior_ipod_path, dest_ipod_path)
            ):
                _remove_stale_managed_track_file(prior_ipod_path, ipod_mount / "Music")

            if settings.storage_mode == "cleanup_after_transfer":
                cleaned = cleanup_mac_copy_after_verified_transfer(
                    mac_file_path,
                    Path(sync_res["dest_path"]),
                    mac_library_root=mac_library_dir,
                )
                if cleaned:
                    self.db.clear_track_local_path(video_id, settings.audio_format)

        self._emit_item_state(
            job_id=job_id,
            item_id=item_id,
            item_index=item_index,
            total_items=total_items,
            track=enriched,
            state="done",
            progress=1.0,
        )
        return enriched

    def _sync_sibling_mac_formats(
        self,
        *,
        video_id: str,
        active_format: str,
        enriched: dict[str, Any],
        settings: AppSettings,
        mac_library_dir: Path,
        cover_jpeg: bytes | None,
        artwork_sha256: str | None,
        cancel_event: threading.Event,
    ) -> None:
        """Retag and relocate any other cached Mac formats (e.g. mp3 vs m4a) for video_id."""
        sibling_rows = [
            row
            for row in self.db.get_tracks_for_video(video_id)
            if row.get("audio_format") in ("mp3", "m4a")
            and row.get("audio_format") != active_format
        ]
        if not sibling_rows:
            return

        folder_artist = (
            enriched.get("album_artist")
            or enriched.get("primary_artist")
            or enriched.get("artist")
        )
        for sib_row in sibling_rows:
            if cancel_event.is_set():
                return
            sib_fmt = str(sib_row["audio_format"])
            old_local_str = sib_row.get("local_path")
            if not old_local_str:
                continue
            old_local = Path(old_local_str)
            if not old_local.is_file() or old_local.stat().st_size <= 0:
                continue

            sib_enriched = {**enriched, "audio_format": sib_fmt}
            sib_relpath = build_rockbox_track_relpath(
                artist=folder_artist,
                album=sib_enriched.get("album"),
                title=sib_enriched.get("title"),
                track_number=sib_enriched.get("track_number"),
                audio_format=sib_fmt,
                disc_number=sib_enriched.get("disc_number"),
                total_discs=sib_enriched.get("total_discs"),
            )
            sib_enriched["rockbox_relpath"] = sib_relpath
            if _track_metadata_matches_db(sib_enriched, sib_row, sib_relpath):
                continue

            sib_cover_changed = (
                (str(sib_row.get("cover_url") or "").strip() or None)
                != (str(sib_enriched.get("cover_url") or "").strip() or None)
            )
            if cover_jpeg is None:
                cover_jpeg, artwork_sha256 = fetch_and_cache_cover_art(
                    sib_enriched.get("cover_url"),
                    self.config.artwork_cache_dir,
                    crop_mode=settings.thumbnail_crop_mode,
                    allow_placeholder=True,
                    http_get=self._artwork_http_get,
                )

            staging_work_dir = Path(
                tempfile.mkdtemp(
                    prefix=f"retag-sib-{video_id}-", dir=str(self.config.staging_dir)
                )
            )
            try:
                staged_audio = staging_work_dir / f"retagged.{sib_fmt}"
                shutil.copy2(old_local, staged_audio)
                tag_audio_file(staged_audio, sib_enriched, cover_jpeg)
                new_mac_path = store_track_in_mac_library(
                    staged_audio,
                    mac_library_dir,
                    sib_relpath,
                    cover_jpeg=cover_jpeg,
                )
                if cover_jpeg and sib_cover_changed:
                    atomic_write_bytes(new_mac_path.parent / "cover.jpg", cover_jpeg)
                if not _paths_refer_to_same_file(old_local, new_mac_path):
                    _remove_stale_managed_track_file(old_local, mac_library_dir)
                self.db.upsert_track(
                    {
                        **sib_enriched,
                        "artwork_sha256": artwork_sha256,
                        "local_path": str(new_mac_path),
                        "file_size": new_mac_path.stat().st_size,
                        "rockbox_relpath": sib_relpath,
                        "status": "ready",
                    }
                )
            except Exception:
                # Non-fatal for secondary cached format
                pass
            finally:
                shutil.rmtree(staging_work_dir, ignore_errors=True)
