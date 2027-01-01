"""FastAPI application serving the DewTube REST API, SSE stream, and local Web UI."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator, Callable
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from dewtube.artwork_and_tags import normalize_cover_art_bytes
from dewtube.browser_cookies import list_available_browsers
from dewtube.config import (
    ConfigManager,
    SettingsUpdate,
    find_deno_binary,
    find_ffmpeg_binary,
)
from dewtube.db import Database
from dewtube.job_runner import EventBroker, JobConflictError, JobRunner, StreamDownloaderFn
from dewtube.preview import (
    InvalidVideoIdError,
    PreviewExtractorFn,
    PreviewService,
    PreviewUnavailableError,
    validate_video_id,
)
from dewtube.rockbox_sync import RockboxNotConnectedError, eject_ipod
from dewtube.ytmusic_service import (
    AuthValidationError,
    NotAuthenticatedError,
    YTMusicService,
    is_session_expired_error,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


class AuthHeadersPayload(BaseModel):
    headers_raw: str = Field(..., min_length=1)
    verify_remote: bool = True


class AuthBrowserPayload(BaseModel):
    browser: str = Field(..., min_length=1)
    verify_remote: bool = True


class AuthAccountPayload(BaseModel):
    authuser: str = Field(..., min_length=1)


class StartJobPayload(BaseModel):
    mode: str = Field(default="download_mac", pattern="^(download_mac|sync_ipod)$")
    playlist_ids: list[str] = Field(..., min_length=1)
    video_ids: list[str] | None = None
    playlist_video_ids: dict[str, list[str]] | None = None


class TrackMetadataPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: StrictStr | None = None
    artist: StrictStr | None = None
    album_artist: StrictStr | None = None
    album: StrictStr | None = None
    track_number: StrictInt | StrictStr | None = None
    total_tracks: StrictInt | StrictStr | None = None
    disc_number: StrictInt | StrictStr | None = None
    total_discs: StrictInt | StrictStr | None = None
    year: StrictStr | StrictInt | None = None
    cover_url: StrictStr | None = None


class ArtworkUploadPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    data_url: StrictStr


_INLINE_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_ARTWORK_FILE_RE = re.compile(r"^[0-9a-f]{64}\.jpg$")
_LOCAL_ARTWORK_PATH_RE = re.compile(r"^/api/artwork/[0-9a-f]{64}\.jpg$")
_DATA_URL_RE = re.compile(r"^data:image/[a-zA-Z0-9.+-]+;base64,([A-Za-z0-9+/=\s]+)$")
_MAX_UPLOAD_IMAGE_BYTES = 12 * 1024 * 1024


def _clean_single_line(val: Any, *, field_label: str, required: bool) -> str | None:
    if val is None:
        if required:
            raise ValueError(f"{field_label} cannot be empty.")
        return None
    if not isinstance(val, str):
        raise ValueError(f"{field_label} must be a text string.")
    cleaned = _INLINE_CTRL_RE.sub(" ", val).strip()
    if not cleaned:
        if required:
            raise ValueError(f"{field_label} cannot be empty.")
        return None
    if len(cleaned) > 500:
        raise ValueError(f"{field_label} is too long (max 500 characters).")
    return cleaned


def _clean_optional_positive_int(
    val: Any,
    *,
    field_label: str,
    max_value: int,
) -> int | None:
    if isinstance(val, bool):
        raise ValueError(f"{field_label} must be an integer between 1 and {max_value}.")
    if val is None:
        return None
    if isinstance(val, str):
        stripped = val.strip()
        if not stripped:
            return None
        if not re.fullmatch(r"\+?\d+", stripped):
            raise ValueError(f"{field_label} must be an integer between 1 and {max_value}.")
        num = int(stripped)
    elif isinstance(val, int):
        num = val
    else:
        raise ValueError(f"{field_label} must be an integer between 1 and {max_value}.")
    if num < 1 or num > max_value:
        raise ValueError(f"{field_label} must be between 1 and {max_value}.")
    return num


def _normalize_metadata_patch(
    raw_patch: dict[str, Any],
    base_overrides: dict[str, Any] | None = None,
) -> dict[str, Any]:
    normalized: dict[str, Any] = dict(base_overrides or {})

    if "title" in raw_patch:
        normalized["title"] = _clean_single_line(
            raw_patch["title"], field_label="Track title", required=True
        )
    if "artist" in raw_patch:
        normalized["artist"] = _clean_single_line(
            raw_patch["artist"], field_label="Artist", required=True
        )
    if "album" in raw_patch:
        normalized["album"] = _clean_single_line(
            raw_patch["album"], field_label="Album", required=True
        )
    if "album_artist" in raw_patch:
        normalized["album_artist"] = _clean_single_line(
            raw_patch["album_artist"], field_label="Album artist", required=False
        )

    for key, label, max_val in (
        ("track_number", "Track number", 9999),
        ("total_tracks", "Total tracks", 9999),
        ("disc_number", "Disc number", 99),
        ("total_discs", "Total discs", 99),
    ):
        if key in raw_patch:
            normalized[key] = _clean_optional_positive_int(
                raw_patch[key], field_label=label, max_value=max_val
            )

    if "year" in raw_patch:
        raw_yr = raw_patch["year"]
        if isinstance(raw_yr, bool):
            raise ValueError("Year must be a 4-digit year (e.g. 2001).")
        if raw_yr is None or (isinstance(raw_yr, str) and not raw_yr.strip()):
            normalized["year"] = None
        else:
            yr_str = str(raw_yr).strip()
            if not re.fullmatch(r"\d{4}", yr_str) or not (1000 <= int(yr_str) <= 2999):
                raise ValueError("Year must be a 4-digit year (e.g. 2001).")
            normalized["year"] = yr_str

    if "cover_url" in raw_patch:
        raw_cov = raw_patch["cover_url"]
        if raw_cov is None or not str(raw_cov).strip():
            normalized["cover_url"] = None
        else:
            cov_str = str(raw_cov).strip()
            if len(cov_str) > 2048 or re.search(r"[\s\x00-\x1f\x7f]", cov_str):
                raise ValueError("Cover art URL contains invalid characters or is too long.")
            if _LOCAL_ARTWORK_PATH_RE.match(cov_str):
                normalized["cover_url"] = cov_str
            else:
                parsed = urlparse(cov_str)
                if parsed.scheme not in ("http", "https") or not parsed.netloc:
                    raise ValueError(
                        "Cover art URL must be a valid http:// or https:// image URL."
                    )
                normalized["cover_url"] = cov_str

    tn = normalized.get("track_number")
    tt = normalized.get("total_tracks")
    if isinstance(tn, int) and isinstance(tt, int) and tt < tn:
        raise ValueError("Total tracks cannot be less than track number.")

    dn = normalized.get("disc_number")
    td = normalized.get("total_discs")
    if isinstance(dn, int) and isinstance(td, int) and td < dn:
        raise ValueError("Total discs cannot be less than disc number.")

    return normalized


@dataclass
class AppContainer:
    config: ConfigManager
    db: Database
    ytmusic: YTMusicService
    broker: EventBroker
    runner: JobRunner
    preview: PreviewService


def create_app(
    *,
    data_dir: Path | None = None,
    yt_factory: Callable[[str], Any] | None = None,
    volumes_root: Path = Path("/Volumes"),
    stream_downloader: StreamDownloaderFn | None = None,
    artwork_http_get: Callable[[str], bytes] | None = None,
    preview_extractor: PreviewExtractorFn | None = None,
    preview_http_transport: httpx.AsyncBaseTransport | None = None,
    safety_margin_bytes: int = 4 * 1024 * 1024,
) -> FastAPI:
    """Create and wire a FastAPI instance (supports full dependency injection for tests)."""
    config = ConfigManager(data_dir=data_dir)
    db = Database(config.db_path)
    ytmusic = YTMusicService(config=config, db=db, yt_factory=yt_factory)
    broker = EventBroker()
    runner = JobRunner(
        config=config,
        db=db,
        ytmusic=ytmusic,
        broker=broker,
        volumes_root=volumes_root,
        stream_downloader=stream_downloader,
        artwork_http_get=artwork_http_get,
        safety_margin_bytes=safety_margin_bytes,
    )
    preview = PreviewService(
        config=config,
        db=db,
        runner=runner,
        stream_extractor=preview_extractor,
        http_transport=preview_http_transport,
    )
    container = AppContainer(
        config=config,
        db=db,
        ytmusic=ytmusic,
        broker=broker,
        runner=runner,
        preview=preview,
    )

    app = FastAPI(
        title="DewTube",
        description="YouTube Music to Rockbox iPod Downloader & Sync",
        version="0.1.0",
    )
    app.state.container = container

    @app.get("/api/status")
    async def get_status() -> dict[str, Any]:
        settings = container.config.load()
        ipod = await asyncio.to_thread(container.runner.detect_ipod, settings)
        ffmpeg_path = find_ffmpeg_binary()
        deno_path = find_deno_binary()
        latest_job = await asyncio.to_thread(container.db.get_latest_job)
        is_auth = container.ytmusic.is_authenticated()
        account = (
            await asyncio.to_thread(container.ytmusic.get_connected_account)
            if is_auth
            else None
        )
        return {
            "authenticated": is_auth,
            "account": account,
            "ffmpeg_ready": bool(ffmpeg_path),
            "ffmpeg_path": ffmpeg_path,
            "deno_ready": bool(deno_path),
            "deno_path": deno_path,
            "ipod": ipod.to_dict(),
            "settings": settings.model_dump(),
            "active_job_id": container.runner.active_job_id,
            "latest_job": latest_job,
        }

    @app.get("/api/auth/browsers")
    async def get_auth_browsers() -> dict[str, Any]:
        browsers = await asyncio.to_thread(list_available_browsers)
        return {"browsers": browsers}

    @app.post("/api/auth/browser")
    async def connect_ytmusic_browser(payload: AuthBrowserPayload) -> dict[str, Any]:
        try:
            res = await asyncio.to_thread(
                container.ytmusic.connect_from_browser,
                payload.browser,
                verify_remote=payload.verify_remote,
            )
            return res
        except AuthValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/auth/accounts")
    async def get_auth_accounts() -> dict[str, Any]:
        if not container.ytmusic.is_authenticated():
            return {"accounts": []}
        accounts = await asyncio.to_thread(container.ytmusic.list_auth_accounts)
        return {"accounts": accounts}

    @app.post("/api/auth/account")
    async def switch_auth_account(payload: AuthAccountPayload) -> dict[str, Any]:
        try:
            return await asyncio.to_thread(
                container.ytmusic.switch_auth_account, payload.authuser
            )
        except NotAuthenticatedError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except AuthValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/auth/headers")
    async def connect_ytmusic(payload: AuthHeadersPayload) -> dict[str, Any]:
        try:
            res = await asyncio.to_thread(
                container.ytmusic.save_and_verify_headers,
                payload.headers_raw,
                verify_remote=payload.verify_remote,
            )
            return res
        except AuthValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/auth")
    async def disconnect_ytmusic() -> dict[str, Any]:
        await asyncio.to_thread(container.ytmusic.disconnect)
        return {"authenticated": False}

    @app.get("/api/playlists")
    async def list_playlists() -> dict[str, Any]:
        try:
            playlists = await asyncio.to_thread(container.ytmusic.list_playlists)
            return {"playlists": playlists}
        except NotAuthenticatedError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except Exception as exc:
            if is_session_expired_error(exc):
                raise HTTPException(
                    status_code=401,
                    detail="YouTube Music session expired. Click 'Connect YT Music' → 'Refresh from Browser' to reconnect.",
                ) from exc
            raise HTTPException(
                status_code=502,
                detail=f"Failed to load playlists from YouTube Music: {exc}",
            ) from exc

    @app.get("/api/playlists/{playlist_id}")
    async def get_playlist(
        playlist_id: str,
        enrich_albums: bool = Query(default=False),
    ) -> dict[str, Any]:
        settings = container.config.load()
        ipod = await asyncio.to_thread(container.runner.detect_ipod, settings)
        try:
            detail = await asyncio.to_thread(
                container.ytmusic.get_playlist_detail,
                playlist_id,
                enrich_albums=enrich_albums,
                audio_format=settings.audio_format,
                ipod_id=ipod.ipod_id if ipod.connected else None,
            )
            return detail
        except NotAuthenticatedError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except Exception as exc:
            if is_session_expired_error(exc):
                raise HTTPException(
                    status_code=401,
                    detail="YouTube Music session expired. Click 'Connect YT Music' → 'Refresh from Browser' to reconnect.",
                ) from exc
            raise HTTPException(
                status_code=502,
                detail=f"Failed to load playlist '{playlist_id}': {exc}",
            ) from exc

    @app.get("/api/tracks/{video_id}/metadata")
    async def get_track_metadata_override(video_id: str) -> dict[str, Any]:
        try:
            clean_id = validate_video_id(video_id)
        except InvalidVideoIdError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        overrides = await asyncio.to_thread(
            container.db.get_track_metadata_override, clean_id
        )
        return {
            "video_id": clean_id,
            "has_custom_metadata": bool(overrides),
            "overrides": overrides or {},
        }

    @app.put("/api/tracks/{video_id}/metadata")
    async def put_track_metadata_override(
        video_id: str,
        payload: TrackMetadataPatch,
    ) -> dict[str, Any]:
        try:
            clean_id = validate_video_id(video_id)
            raw_patch = payload.model_dump(exclude_unset=True)
            normalized = _normalize_metadata_patch(raw_patch, base_overrides=None)
        except (InvalidVideoIdError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        saved = await asyncio.to_thread(
            container.db.set_track_metadata_override, clean_id, normalized
        )
        return {
            "video_id": clean_id,
            "has_custom_metadata": bool(saved),
            "overrides": saved,
        }

    @app.patch("/api/tracks/{video_id}/metadata")
    async def patch_track_metadata_override(
        video_id: str,
        payload: TrackMetadataPatch,
    ) -> dict[str, Any]:
        try:
            clean_id = validate_video_id(video_id)
            existing = await asyncio.to_thread(
                container.db.get_track_metadata_override, clean_id
            )
            raw_patch = payload.model_dump(exclude_unset=True)
            normalized = _normalize_metadata_patch(
                raw_patch, base_overrides=existing or {}
            )
        except (InvalidVideoIdError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        saved = await asyncio.to_thread(
            container.db.set_track_metadata_override, clean_id, normalized
        )
        return {
            "video_id": clean_id,
            "has_custom_metadata": bool(saved),
            "overrides": saved,
        }

    @app.delete("/api/tracks/{video_id}/metadata")
    async def reset_track_metadata_override(video_id: str) -> dict[str, Any]:
        try:
            clean_id = validate_video_id(video_id)
        except InvalidVideoIdError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        await asyncio.to_thread(container.db.delete_track_metadata_override, clean_id)
        return {
            "video_id": clean_id,
            "has_custom_metadata": False,
            "overrides": {},
        }

    @app.post("/api/artwork/upload")
    async def upload_custom_artwork(payload: ArtworkUploadPayload) -> dict[str, Any]:
        m = _DATA_URL_RE.match(payload.data_url.strip())
        if not m:
            raise HTTPException(
                status_code=400,
                detail="Expected a base64 image data URL (PNG, JPEG, WebP, or GIF).",
            )
        b64_body = m.group(1)
        if len(b64_body) > (_MAX_UPLOAD_IMAGE_BYTES * 4 // 3) + 256:
            raise HTTPException(
                status_code=400,
                detail="Image file is too large (maximum 12 MB).",
            )
        try:
            raw_bytes = base64.b64decode(b64_body, validate=False)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Invalid base64 image: {exc}") from exc
        if not raw_bytes or len(raw_bytes) > _MAX_UPLOAD_IMAGE_BYTES:
            raise HTTPException(
                status_code=400,
                detail="Image file is empty or exceeds the 12 MB limit.",
            )

        settings = container.config.load()

        def _normalize_and_store() -> str:
            normalized_jpeg = normalize_cover_art_bytes(
                raw_bytes,
                crop_mode=settings.thumbnail_crop_mode,
            )
            art_sha = hashlib.sha256(normalized_jpeg).hexdigest()
            cache_dir = container.config.artwork_cache_dir
            cache_dir.mkdir(parents=True, exist_ok=True)
            dest = cache_dir / f"{art_sha}.jpg"
            if not dest.is_file():
                fd, tmp_path = tempfile.mkstemp(
                    prefix=".art-", suffix=".jpg", dir=str(cache_dir)
                )
                try:
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(normalized_jpeg)
                    os.replace(tmp_path, dest)
                except Exception:
                    if os.path.exists(tmp_path):
                        os.unlink(tmp_path)
                    raise
            return art_sha

        try:
            sha256 = await asyncio.to_thread(_normalize_and_store)
        except Exception as exc:
            raise HTTPException(
                status_code=400,
                detail=f"Could not decode or normalize image: {exc}",
            ) from exc

        return {
            "cover_url": f"/api/artwork/{sha256}.jpg",
            "sha256": sha256,
        }

    @app.get("/api/artwork/{filename}")
    async def serve_cached_artwork(filename: str) -> FileResponse:
        if not _ARTWORK_FILE_RE.match(filename):
            raise HTTPException(status_code=400, detail="Invalid artwork identifier.")
        art_path = container.config.artwork_cache_dir / filename
        if not art_path.is_file():
            raise HTTPException(status_code=404, detail="Artwork not found.")
        return FileResponse(
            str(art_path),
            media_type="image/jpeg",
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    @app.post("/api/settings")
    async def update_settings(patch: SettingsUpdate) -> dict[str, Any]:
        updated = await asyncio.to_thread(container.config.update, patch)
        ipod = await asyncio.to_thread(container.runner.detect_ipod, updated)
        return {
            "settings": updated.model_dump(),
            "ipod": ipod.to_dict(),
        }

    @app.post("/api/jobs/start")
    async def start_job(payload: StartJobPayload) -> dict[str, Any]:
        try:
            job = await asyncio.to_thread(
                container.runner.start_job,
                mode=payload.mode,
                playlist_ids=payload.playlist_ids,
                video_ids=payload.video_ids,
                playlist_video_ids=payload.playlist_video_ids,
            )
            return {"job": job}
        except NotAuthenticatedError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except JobConflictError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (RockboxNotConnectedError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/jobs/cancel")
    async def cancel_job() -> dict[str, Any]:
        return await asyncio.to_thread(container.runner.cancel_active_job)

    @app.get("/api/jobs/latest")
    async def get_latest_job() -> dict[str, Any]:
        job = await asyncio.to_thread(container.db.get_latest_job)
        return {
            "active_job_id": container.runner.active_job_id,
            "job": job,
        }

    @app.get("/api/jobs/{job_id}")
    async def get_job(job_id: str) -> dict[str, Any]:
        job = await asyncio.to_thread(container.db.get_job, job_id)
        if not job:
            raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
        return {"job": job}

    @app.api_route("/api/preview/{video_id}", methods=["GET", "HEAD"])
    async def preview_track_audio(video_id: str, request: Request) -> Response:
        # Allow optional audio extension suffix (e.g. .m4a / .mp3) so macOS AVPlayer recognizes container type
        clean_param = video_id
        for ext in (".m4a", ".mp3", ".mp4", ".wav", ".ogg"):
            if clean_param.lower().endswith(ext):
                clean_param = clean_param[: -len(ext)]
                break
        try:
            return await container.preview.stream_preview(clean_param, request)
        except InvalidVideoIdError as exc:
            raise HTTPException(
                status_code=400,
                detail=str(exc),
                headers={"X-DewTube-Preview": "error"},
            ) from exc
        except PreviewUnavailableError as exc:
            raise HTTPException(
                status_code=502,
                detail=str(exc),
                headers={"X-DewTube-Preview": "error"},
            ) from exc

    @app.get("/api/ipod/inspect")
    async def inspect_ipod_storage() -> dict[str, Any]:
        settings = container.config.load()
        ipod = await asyncio.to_thread(container.runner.detect_ipod, settings)
        active_job = (
            await asyncio.to_thread(container.db.get_job, container.runner.active_job_id)
            if container.runner.active_job_id
            else None
        )

        def _scan() -> dict[str, Any]:
            if not ipod.connected or not ipod.mount_path or ipod.permission_error:
                return {
                    "connected": False,
                    "ipod": ipod.to_dict(),
                    "active_job_id": container.runner.active_job_id,
                }
            mount = Path(ipod.mount_path)
            music_files = 0
            music_dir = mount / "iPod_Control" / "Music"
            if music_dir.is_dir():
                for p in music_dir.rglob("*"):
                    if p.is_file() and not p.name.startswith("."):
                        music_files += 1
            rb_music_files = 0
            rb_dir = mount / "Music"
            if rb_dir.is_dir():
                for p in rb_dir.rglob("*"):
                    if p.is_file() and p.suffix.lower() in (".mp3", ".m4a", ".flac"):
                        rb_music_files += 1
            itunes_db = mount / "iPod_Control" / "iTunes" / "iTunesDB"
            artwork_db = mount / "iPod_Control" / "Artwork" / "ArtworkDB"
            sysinfo_path = mount / "iPod_Control" / "Device" / "SysInfo"
            ithmb_files = []
            art_dir = mount / "iPod_Control" / "Artwork"
            if art_dir.is_dir():
                for f in sorted(art_dir.glob("F*.ithmb")):
                    try:
                        ithmb_files.append({"name": f.name, "size_bytes": f.stat().st_size})
                    except OSError:
                        pass
            db_tracks = None
            db_playlists: list[dict[str, Any]] = []
            device_label = None
            if itunes_db.is_file():
                try:
                    import pygpod

                    db = pygpod.Database(str(mount))
                    device_label = str(db.device)
                    db_tracks = len(db.tracks)
                    db_playlists = [
                        {"name": pl.name, "tracks": len(pl.tracks)}
                        for pl in db.playlists
                    ]
                except Exception as exc:
                    device_label = f"Parse error: {exc}"
            return {
                "connected": True,
                "ipod": ipod.to_dict(),
                "active_job_id": container.runner.active_job_id,
                "active_job_status": active_job.get("status") if active_job else None,
                "active_job_completed": active_job.get("completed_items") if active_job else None,
                "active_job_total": active_job.get("total_items") if active_job else None,
                "sync_target": settings.sync_target,
                "device_label": device_label,
                "sysinfo_present": sysinfo_path.is_file() and sysinfo_path.stat().st_size > 0,
                "sysinfo_text": sysinfo_path.read_text(encoding="utf-8", errors="ignore").strip() if sysinfo_path.is_file() else "",
                "ipod_control_music_files": music_files,
                "rockbox_music_files": rb_music_files,
                "itunes_db_size_bytes": itunes_db.stat().st_size if itunes_db.is_file() else 0,
                "itunes_db_mtime": itunes_db.stat().st_mtime if itunes_db.is_file() else None,
                "itunes_db_tracks": db_tracks,
                "itunes_db_playlists": db_playlists,
                "artwork_db_size_bytes": artwork_db.stat().st_size if artwork_db.is_file() else 0,
                "ithmb_files": ithmb_files,
            }

        return await asyncio.to_thread(_scan)

    @app.post("/api/ipod/eject")
    async def eject_rockbox_ipod() -> dict[str, Any]:
        if container.runner.active_job_id is not None:
            raise HTTPException(
                status_code=409,
                detail="Wait for the active transfer job to finish (or cancel it) before ejecting your iPod.",
            )
        settings = container.config.load()
        ipod = await asyncio.to_thread(container.runner.detect_ipod, settings)
        if not ipod.connected or not ipod.mount_path:
            raise HTTPException(
                status_code=400, detail="No mounted Rockbox iPod detected to eject."
            )
        try:
            return await asyncio.to_thread(eject_ipod, Path(ipod.mount_path))
        except RockboxNotConnectedError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    @app.get("/api/events")
    async def sse_events(request: Request) -> StreamingResponse:
        sub = container.broker.subscribe()
        _, queue = sub

        async def _event_generator() -> AsyncIterator[str]:
            try:
                latest = await asyncio.to_thread(container.db.get_latest_job)
                hello = json.dumps(
                    {
                        "active_job_id": container.runner.active_job_id,
                        "latest_job": latest,
                    }
                )
                yield f"event: connected\ndata: {hello}\n\n"

                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                        ev_name = msg.get("event", "message")
                        payload = json.dumps(msg.get("data", {}))
                        yield f"event: {ev_name}\ndata: {payload}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                container.broker.unsubscribe(sub)

        return StreamingResponse(
            _event_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    async def serve_index() -> FileResponse:
        return FileResponse(str(STATIC_DIR / "index.html"))

    return app


_default_app: FastAPI | None = None


def get_default_app() -> FastAPI:
    """Return the process-wide app, creating it (and ~/.dewtube) on first use only."""
    global _default_app
    if _default_app is None:
        _default_app = create_app()
    return _default_app


def __getattr__(name: str) -> Any:
    # Lazily build `dewtube.main:app` so importing this module (e.g. in tests) has no
    # filesystem side effects; `uvicorn dewtube.main:app` still resolves it via getattr.
    if name == "app":
        return get_default_app()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
