"""Account-safe YouTube stream downloader (yt-dlp + bundled deno) & FFmpeg transcoder."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

import yt_dlp

from dewtube.config import AudioFormat, Mp3Quality, find_deno_binary, find_ffmpeg_binary


class DownloadCancelledError(RuntimeError):
    """Raised when an active track download or transcode is cancelled by the user."""


class TranscodeError(RuntimeError):
    """Raised when FFmpeg fails to encode audio for Rockbox."""


ProgressCallback = Callable[[float, float | None], None]


def download_youtube_audio_stream(
    video_id: str,
    staging_dir: Path,
    *,
    on_progress: ProgressCallback | None = None,
    cancel_event: threading.Event | None = None,
    enable_pacing_sleep: bool = True,
    cookiefile: Path | str | None = None,
) -> Path:
    """Download the raw best-audio stream for a YouTube Music videoId into staging_dir.

    By design, cookies are NOT attached (`cookiefile=None`) so personal Google
    accounts are never flagged during batch playlist downloads.
    """
    if not video_id or not video_id.strip():
        raise ValueError("video_id is required for downloading.")
    if cancel_event and cancel_event.is_set():
        raise DownloadCancelledError("Download cancelled before starting.")

    staging_dir.mkdir(parents=True, exist_ok=True)
    work_dir = Path(
        tempfile.mkdtemp(prefix=f"dl-{video_id.strip()}-", dir=str(staging_dir))
    )

    deno_bin = find_deno_binary()

    def _hook(status_dict: dict[str, Any]) -> None:
        if cancel_event and cancel_event.is_set():
            raise DownloadCancelledError("Download cancelled by user.")
        st = status_dict.get("status")
        if st == "downloading" and on_progress is not None:
            downloaded = float(status_dict.get("downloaded_bytes") or 0.0)
            total = float(
                status_dict.get("total_bytes")
                or status_dict.get("total_bytes_estimate")
                or 0.0
            )
            speed = status_dict.get("speed")
            speed_val = float(speed) if isinstance(speed, (int, float)) else None
            frac = min(0.99, downloaded / total) if total > 0 else 0.25
            on_progress(frac, speed_val)
        elif st == "finished" and on_progress is not None:
            on_progress(1.0, None)

    ydl_opts: dict[str, Any] = {
        "format": "bestaudio/best",
        "outtmpl": str(work_dir / "raw.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "noprogress": True,
        "cookiefile": str(cookiefile) if cookiefile else None,
        "retries": 3,
        "fragment_retries": 3,
        "progress_hooks": [_hook],
    }
    if deno_bin:
        ydl_opts["js_runtimes"] = {"deno": {"path": deno_bin}}
    if enable_pacing_sleep:
        ydl_opts["sleep_interval"] = 2
        ydl_opts["max_sleep_interval"] = 4

    url = f"https://music.youtube.com/watch?v={video_id.strip()}"
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            if info:
                expected = Path(ydl.prepare_filename(info))
                if expected.is_file() and expected.stat().st_size > 0:
                    return expected
    except DownloadCancelledError:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise
    except Exception as exc:
        if cancel_event and cancel_event.is_set():
            shutil.rmtree(work_dir, ignore_errors=True)
            raise DownloadCancelledError("Download cancelled by user.") from exc
        shutil.rmtree(work_dir, ignore_errors=True)
        raise RuntimeError(f"yt-dlp failed for {video_id}: {exc}") from exc

    # Fallback: locate non-part media file inside work_dir
    candidates = [
        p
        for p in work_dir.iterdir()
        if p.is_file()
        and not p.name.endswith((".part", ".ytdl", ".temp"))
        and p.stat().st_size > 0
    ]
    if not candidates:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise RuntimeError(f"No audio stream file produced for video {video_id}.")
    return max(candidates, key=lambda p: p.stat().st_size)


def transcode_for_rockbox(
    raw_input_path: Path,
    output_path: Path,
    *,
    audio_format: AudioFormat = "mp3",
    mp3_quality: Mp3Quality = "v0",
    ffmpeg_bin: str | None = None,
    cancel_event: threading.Event | None = None,
) -> Path:
    """Transcode raw audio into Rockbox-ready 44.1 kHz stereo MP3 (LAME) or M4A (aac_at)."""
    if cancel_event and cancel_event.is_set():
        raise DownloadCancelledError("Transcode cancelled before starting.")

    resolved_ffmpeg = ffmpeg_bin or find_ffmpeg_binary()
    if not resolved_ffmpeg:
        raise TranscodeError(
            "FFmpeg binary not found. Install Homebrew FFmpeg (/opt/homebrew/bin/ffmpeg)."
        )
    if not raw_input_path.is_file():
        raise TranscodeError(f"Raw input audio file does not exist: {raw_input_path}")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    base_cmd = [
        resolved_ffmpeg,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(raw_input_path),
        "-vn",
        "-map_metadata",
        "-1",
    ]

    if audio_format == "mp3":
        quality_args = (
            ["-b:a", "320k"] if mp3_quality == "320k" else ["-q:a", "0"]
        )
        cmd = [
            *base_cmd,
            "-c:a",
            "libmp3lame",
            *quality_args,
            "-ar",
            "44100",
            "-ac",
            "2",
            str(output_path),
        ]
        _run_ffmpeg_command(cmd, output_path=output_path, cancel_event=cancel_event)
    elif audio_format == "m4a":
        cmd_at = [
            *base_cmd,
            "-c:a",
            "aac_at",
            "-b:a",
            "256k",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            "-f",
            "ipod",
            str(output_path),
        ]
        try:
            _run_ffmpeg_command(cmd_at, output_path=output_path, cancel_event=cancel_event)
        except TranscodeError:
            # Fallback to built-in FFmpeg AAC encoder if aac_at is unavailable
            cmd_fallback = [
                *base_cmd,
                "-c:a",
                "aac",
                "-b:a",
                "256k",
                "-ar",
                "44100",
                "-ac",
                "2",
                "-movflags",
                "+faststart",
                "-f",
                "ipod",
                str(output_path),
            ]
            _run_ffmpeg_command(
                cmd_fallback, output_path=output_path, cancel_event=cancel_event
            )
    else:
        raise ValueError(f"Unsupported audio format: {audio_format!r}")

    if not output_path.is_file() or output_path.stat().st_size == 0:
        raise TranscodeError(f"FFmpeg produced an empty output file: {output_path}")

    return output_path


def _run_ffmpeg_command(
    cmd: list[str],
    *,
    output_path: Path,
    cancel_event: threading.Event | None = None,
) -> None:
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    while True:
        try:
            _, stderr = proc.communicate(timeout=0.25)
            break
        except subprocess.TimeoutExpired:
            if cancel_event and cancel_event.is_set():
                proc.kill()
                proc.communicate()
                if output_path.exists():
                    output_path.unlink(missing_ok=True)
                raise DownloadCancelledError("Transcoding cancelled by user.") from None

    if proc.returncode != 0:
        if output_path.exists():
            output_path.unlink(missing_ok=True)
        err_detail = (stderr or "").strip() or f"exit code {proc.returncode}"
        raise TranscodeError(f"FFmpeg failed: {err_detail}")
