"""Audio preview resolution & HTTP Range-aware streaming for the DewTube mini player."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Callable
from urllib.parse import parse_qs, urlparse

import httpx
import yt_dlp
from fastapi import Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from dewtube.browser_cookies import write_temp_netscape_cookies_from_browser_json
from dewtube.config import ConfigManager, find_deno_binary
from dewtube.db import Database
from dewtube.downloader import download_youtube_audio_stream, transcode_for_rockbox
from dewtube.job_runner import JobRunner

VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{3,64}$")
DIRECT_PLAYABLE_EXTS = {".m4a", ".mp3", ".webm", ".ogg", ".oga", ".opus", ".wav", ".mp4"}
HOP_BY_HOP_REQ_HEADERS = {"host", "range", "accept-encoding", "content-length", "connection"}


class InvalidVideoIdError(ValueError):
    """Raised when a preview video_id fails format validation."""


class PreviewUnavailableError(RuntimeError):
    """Raised when an audio preview stream cannot be extracted or proxied."""


@dataclass(frozen=True)
class PreviewSource:
    """Resolved audio preview source — either a local file or an upstream HTTP stream."""

    local_path: Path | None = None
    stream_url: str | None = None
    http_headers: dict[str, str] = field(default_factory=dict)
    media_type: str = "audio/mp4"
    expires_at: float = 0.0
    origin: str = "stream"  # "local" | "ipod" | "cache" | "stream"

    def is_fresh(self, now: float | None = None) -> bool:
        ts = time.time() if now is None else now
        if self.local_path is not None:
            return self.local_path.is_file() and self.local_path.stat().st_size > 0
        return bool(self.stream_url) and self.expires_at > ts


PreviewExtractorFn = Callable[[str, Path], PreviewSource]


def validate_video_id(video_id: str) -> str:
    cleaned = (video_id or "").strip()
    if not VIDEO_ID_RE.match(cleaned):
        raise InvalidVideoIdError(f"Invalid video ID: {video_id!r}")
    return cleaned


def guess_audio_media_type(ext_or_suffix: str, acodec: str = "") -> str:
    ext = (ext_or_suffix or "").strip().lower().lstrip(".")
    codec = (acodec or "").strip().lower()
    if ext in ("m4a", "mp4") or codec.startswith("mp4a") or codec == "aac":
        return "audio/mp4"
    if ext == "mp3" or codec == "mp3":
        return "audio/mpeg"
    if ext == "webm" or codec in ("opus", "vorbis"):
        return "audio/webm"
    if ext in ("ogg", "oga", "opus"):
        return "audio/ogg"
    if ext == "wav":
        return "audio/wav"
    return "audio/mp4"


def _parse_stream_expiry(stream_url: str, default_ttl_seconds: float = 900.0) -> float:
    now = time.time()
    try:
        parsed = urlparse(stream_url)
        expire_vals = parse_qs(parsed.query).get("expire")
        if expire_vals:
            exp_ts = float(expire_vals[0]) - 60.0
            if exp_ts > now + 10.0:
                return exp_ts
    except (ValueError, TypeError):
        pass
    return now + default_ttl_seconds


def _find_cached_preview_file(preview_cache_dir: Path, video_id: str) -> Path | None:
    if not preview_cache_dir.is_dir():
        return None
    for ext in (".m4a", ".mp3", ".webm", ".ogg", ".opus", ".wav", ".mp4"):
        candidate = preview_cache_dir / f"{video_id}{ext}"
        if candidate.is_file() and candidate.stat().st_size > 0:
            try:
                os.utime(candidate, None)
            except OSError:
                pass
            return candidate
    return None


def _prune_preview_cache(preview_cache_dir: Path, max_files: int = 16) -> None:
    if not preview_cache_dir.is_dir():
        return
    files = [
        p
        for p in preview_cache_dir.iterdir()
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in DIRECT_PLAYABLE_EXTS
    ]
    if len(files) <= max_files:
        return
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for stale in files[max_files:]:
        stale.unlink(missing_ok=True)


def extract_youtube_preview_source(
    video_id: str,
    preview_cache_dir: Path,
    *,
    cookiefile: Path | str | None = None,
) -> PreviewSource:
    """Resolve a direct progressive audio URL via cookie-free yt-dlp, with file cache fallback."""
    clean_id = validate_video_id(video_id)

    cached = _find_cached_preview_file(preview_cache_dir, clean_id)
    if cached is not None:
        return PreviewSource(
            local_path=cached,
            media_type=guess_audio_media_type(cached.suffix),
            origin="cache",
        )

    deno_bin = find_deno_binary()
    ydl_opts: dict[str, Any] = {
        # Prefer direct progressive HTTP M4A (AAC) for universal Safari/Chrome/Arc/Dia/Firefox support,
        # then any direct HTTP audio stream (e.g. WebM/Opus), then fallback bestaudio.
        "format": (
            "bestaudio[ext=m4a][protocol=https]/bestaudio[ext=m4a][protocol=http]/"
            "bestaudio[protocol=https]/bestaudio[protocol=http]/"
            "bestaudio/best"
        ),
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "noprogress": True,
        "cookiefile": str(cookiefile) if cookiefile else None,
        "retries": 2,
    }
    if deno_bin:
        ydl_opts["js_runtimes"] = {"deno": {"path": deno_bin}}

    url = f"https://music.youtube.com/watch?v={clean_id}"
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as exc:
        raise PreviewUnavailableError(f"Could not extract preview for {clean_id}: {exc}") from exc

    if isinstance(info, dict) and isinstance(info.get("entries"), list) and info["entries"]:
        info = info["entries"][0]
    if not isinstance(info, dict):
        raise PreviewUnavailableError(f"No stream metadata found for {clean_id}.")

    stream_url = str(info.get("url") or "").strip()
    protocol = str(info.get("protocol") or "").strip().lower()
    parsed_path = urlparse(stream_url).path.lower() if stream_url else ""
    is_direct_http = (
        protocol in ("http", "https", "")
        and stream_url.startswith(("http://", "https://"))
        and not parsed_path.endswith((".m3u8", ".mpd"))
    )

    if is_direct_http:
        raw_headers = info.get("http_headers") if isinstance(info.get("http_headers"), dict) else {}
        clean_headers = {
            str(k): str(v)
            for k, v in raw_headers.items()
            if v is not None and str(k).strip().lower() not in HOP_BY_HOP_REQ_HEADERS
        }
        media_type = guess_audio_media_type(
            str(info.get("ext") or ""),
            str(info.get("acodec") or ""),
        )
        return PreviewSource(
            stream_url=stream_url,
            http_headers=clean_headers,
            media_type=media_type,
            expires_at=_parse_stream_expiry(stream_url),
            origin="stream",
        )

    # Fallback for HLS/DASH-only tracks: download into bounded preview_cache_dir and serve as file
    preview_cache_dir.mkdir(parents=True, exist_ok=True)
    raw_path: Path | None = None
    try:
        if cookiefile is not None:
            raw_path = download_youtube_audio_stream(
                clean_id,
                preview_cache_dir,
                enable_pacing_sleep=False,
                cookiefile=cookiefile,
            )
        else:
            raw_path = download_youtube_audio_stream(
                clean_id,
                preview_cache_dir,
                enable_pacing_sleep=False,
            )
        raw_suffix = raw_path.suffix.lower()
        if raw_suffix in DIRECT_PLAYABLE_EXTS:
            final_path = preview_cache_dir / f"{clean_id}{raw_suffix}"
            tmp_target = preview_cache_dir / f".tmp-{clean_id}-{os.getpid()}{raw_suffix}"
            shutil.move(str(raw_path), str(tmp_target))
            os.replace(tmp_target, final_path)
        else:
            final_path = preview_cache_dir / f"{clean_id}.m4a"
            tmp_target = preview_cache_dir / f".tmp-{clean_id}-{os.getpid()}.m4a"
            transcode_for_rockbox(raw_path, tmp_target, audio_format="m4a")
            os.replace(tmp_target, final_path)
        _prune_preview_cache(preview_cache_dir)
        return PreviewSource(
            local_path=final_path,
            media_type=guess_audio_media_type(final_path.suffix),
            origin="cache",
        )
    except Exception as exc:
        raise PreviewUnavailableError(f"Could not prepare audio preview for {clean_id}: {exc}") from exc
    finally:
        if raw_path is not None and raw_path.parent != preview_cache_dir:
            shutil.rmtree(raw_path.parent, ignore_errors=True)


class PreviewService:
    """Serves instant local/iPod audio files or Range-proxied YouTube Music streams."""

    def __init__(
        self,
        *,
        config: ConfigManager,
        db: Database,
        runner: JobRunner,
        stream_extractor: PreviewExtractorFn | None = None,
        http_transport: httpx.AsyncBaseTransport | None = None,
        max_cache_entries: int = 128,
    ) -> None:
        self.config = config
        self.db = db
        self.runner = runner
        self._uses_default_extractor = stream_extractor is None
        self._extractor = stream_extractor or extract_youtube_preview_source
        self._http_transport = http_transport
        self._max_cache_entries = max_cache_entries

        self._lock = threading.Lock()
        self._stream_cache: dict[str, PreviewSource] = {}
        self._inflight_locks: dict[str, threading.Lock] = {}

    @property
    def preview_cache_dir(self) -> Path:
        return self.config.staging_dir / "previews"

    def find_local_or_ipod_file(self, video_id: str) -> tuple[Path, str] | None:
        """Check Mac offline library, preview disk cache, or mounted Rockbox iPod."""
        settings = self.config.load()
        preferred = settings.audio_format
        formats = [preferred, "m4a" if preferred == "mp3" else "mp3"]

        for fmt in formats:
            row = self.db.get_track(video_id, fmt)
            if row and row.get("local_path"):
                candidate = Path(row["local_path"])
                if candidate.is_file() and candidate.stat().st_size > 0:
                    return (candidate, "local")

        cached = _find_cached_preview_file(self.preview_cache_dir, video_id)
        if cached is not None:
            return (cached, "cache")

        ipod = self.runner.detect_ipod(settings)
        if ipod.connected and ipod.mount_path:
            mount_root = Path(ipod.mount_path)
            for fmt in formats:
                synced = self.db.get_ipod_synced_map([video_id], fmt, ipod_id=ipod.ipod_id).get(
                    video_id
                )
                if synced and synced.get("ipod_relpath"):
                    ipod_file = mount_root / Path(str(synced["ipod_relpath"]).lstrip("/"))
                    if ipod_file.is_file() and ipod_file.stat().st_size > 0:
                        return (ipod_file, "ipod")

        return None

    def _evict_cached_stream(self, video_id: str) -> None:
        with self._lock:
            self._stream_cache.pop(video_id, None)

    def _resolve_remote_source(
        self,
        video_id: str,
        *,
        force_refresh: bool = False,
    ) -> tuple[PreviewSource, bool]:
        """Return (PreviewSource, from_cache). Coalesces concurrent requests per video_id."""
        now = time.time()
        with self._lock:
            if not force_refresh:
                cached = self._stream_cache.get(video_id)
                if cached is not None and cached.is_fresh(now):
                    return (cached, True)
            vid_lock = self._inflight_locks.get(video_id)
            if vid_lock is None:
                vid_lock = threading.Lock()
                self._inflight_locks[video_id] = vid_lock

        with vid_lock:
            if not force_refresh:
                with self._lock:
                    cached = self._stream_cache.get(video_id)
                    if cached is not None and cached.is_fresh():
                        return (cached, True)

            settings = self.config.load()
            if self._uses_default_extractor and getattr(
                settings, "use_browser_cookies_for_downloads", False
            ):
                cookie_file = write_temp_netscape_cookies_from_browser_json(
                    self.config.browser_auth_path
                )
                try:
                    source = extract_youtube_preview_source(
                        video_id,
                        self.preview_cache_dir,
                        cookiefile=cookie_file,
                    )
                finally:
                    if cookie_file is not None and cookie_file.exists():
                        try:
                            cookie_file.unlink()
                        except OSError:
                            pass
            else:
                source = self._extractor(video_id, self.preview_cache_dir)

            with self._lock:
                if source.stream_url:
                    self._prune_stream_cache_locked()
                    self._stream_cache[video_id] = source
                elif video_id in self._stream_cache:
                    self._stream_cache.pop(video_id, None)
                if len(self._inflight_locks) > self._max_cache_entries * 2:
                    # Prune idle locks
                    for k in list(self._inflight_locks.keys()):
                        if k != video_id and not self._inflight_locks[k].locked():
                            self._inflight_locks.pop(k, None)

            return (source, False)

    def _prune_stream_cache_locked(self) -> None:
        now = time.time()
        expired = [k for k, v in self._stream_cache.items() if not v.is_fresh(now)]
        for k in expired:
            self._stream_cache.pop(k, None)
        while len(self._stream_cache) >= self._max_cache_entries:
            oldest_key = next(iter(self._stream_cache))
            self._stream_cache.pop(oldest_key, None)

    async def stream_preview(self, video_id: str, request: Request) -> Response:
        clean_id = validate_video_id(video_id)

        local_hit = await asyncio.to_thread(self.find_local_or_ipod_file, clean_id)
        if local_hit is not None:
            file_path, origin = local_hit
            return FileResponse(
                path=str(file_path),
                media_type=guess_audio_media_type(file_path.suffix),
                headers={"X-DewTube-Preview": origin},
            )

        source, from_cache = await asyncio.to_thread(
            self._resolve_remote_source,
            clean_id,
            force_refresh=False,
        )
        if source.local_path is not None and source.local_path.is_file():
            return FileResponse(
                path=str(source.local_path),
                media_type=source.media_type,
                headers={"X-DewTube-Preview": source.origin},
            )
        if not source.stream_url:
            raise PreviewUnavailableError(f"No stream URL resolved for {clean_id}.")

        client = httpx.AsyncClient(
            transport=self._http_transport,
            follow_redirects=True,
            timeout=httpx.Timeout(20.0, read=60.0),
        )
        upstream: httpx.Response | None = None
        try:
            upstream = await self._open_upstream(client, source, request)

            # If a cached googlevideo URL expired early or was IP/signature rejected, refresh once
            if upstream.status_code in (401, 403) and from_cache:
                await upstream.aclose()
                upstream = None
                self._evict_cached_stream(clean_id)
                source, _ = await asyncio.to_thread(
                    self._resolve_remote_source,
                    clean_id,
                    force_refresh=True,
                )
                if source.local_path is not None and source.local_path.is_file():
                    await client.aclose()
                    return FileResponse(
                        path=str(source.local_path),
                        media_type=source.media_type,
                        headers={"X-DewTube-Preview": source.origin},
                    )
                if not source.stream_url:
                    await client.aclose()
                    raise PreviewUnavailableError(f"No stream URL resolved for {clean_id}.")
                upstream = await self._open_upstream(client, source, request)

            if upstream.status_code >= 400 and upstream.status_code != 416:
                status_code = upstream.status_code
                await upstream.aclose()
                await client.aclose()
                raise PreviewUnavailableError(
                    f"Upstream audio stream returned HTTP {status_code}."
                )

            upstream_ct = (upstream.headers.get("content-type") or "").split(";")[0].strip().lower()
            content_type = (
                upstream_ct
                if upstream_ct.startswith(("audio/", "video/"))
                else source.media_type
            )
            resp_headers: dict[str, str] = {
                "Content-Type": content_type,
                "Accept-Ranges": "bytes",
                "Cache-Control": "no-store",
                "X-DewTube-Preview": source.origin,
            }
            if "content-length" in upstream.headers:
                resp_headers["Content-Length"] = upstream.headers["content-length"]
            if "content-range" in upstream.headers:
                resp_headers["Content-Range"] = upstream.headers["content-range"]

            if request.method == "HEAD" or upstream.status_code == 416:
                status_code = upstream.status_code
                await upstream.aclose()
                await client.aclose()
                return Response(status_code=status_code, headers=resp_headers)

            active_upstream = upstream
            closed = False

            async def _close_resources() -> None:
                nonlocal closed
                if closed:
                    return
                closed = True
                try:
                    await active_upstream.aclose()
                finally:
                    await client.aclose()

            async def _iter_audio() -> AsyncIterator[bytes]:
                try:
                    async for chunk in active_upstream.aiter_bytes(chunk_size=65536):
                        yield chunk
                finally:
                    await _close_resources()

            return StreamingResponse(
                _iter_audio(),
                status_code=active_upstream.status_code,
                headers=resp_headers,
                media_type=content_type,
                background=BackgroundTask(_close_resources),
            )
        except PreviewUnavailableError:
            raise
        except Exception as exc:
            if upstream is not None:
                await upstream.aclose()
            await client.aclose()
            raise PreviewUnavailableError(f"Audio preview stream error: {exc}") from exc

    async def _open_upstream(
        self,
        client: httpx.AsyncClient,
        source: PreviewSource,
        request: Request,
    ) -> httpx.Response:
        assert source.stream_url is not None
        req_headers = dict(source.http_headers)
        req_headers["Accept-Encoding"] = "identity"
        range_hdr = request.headers.get("range")
        if range_hdr:
            req_headers["Range"] = range_hdr
        method = "HEAD" if request.method == "HEAD" else "GET"
        req = client.build_request(method, source.stream_url, headers=req_headers)
        return await client.send(req, stream=True)
