"""FAT32 and Rockbox-safe path & filename sanitization utilities."""

from __future__ import annotations

import re
import unicodedata
from pathlib import PurePosixPath

# Characters forbidden in FAT32 filenames: \ / : * ? " < > | plus ASCII control chars
_SEPARATOR_LIKE_RE = re.compile(r"[:/\\|]+")
_FORBIDDEN_CHARS_RE = re.compile(r'[*?"<>]')
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_WHITESPACE_RE = re.compile(r"\s+")

# Reserved DOS/FAT32 device names (case-insensitive, with or without extension)
_RESERVED_FAT32_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

# Rockbox MAX_PATH is 260 UTF-8 bytes; keep individual components safely bounded
DEFAULT_MAX_COMPONENT_BYTES = 100
ARTIST_MAX_BYTES = 60
ALBUM_MAX_BYTES = 60
TITLE_MAX_BYTES = 80
PLAYLIST_MAX_BYTES = 80


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """Truncate a string so its UTF-8 encoding does not exceed max_bytes."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    truncated = encoded[:max_bytes].decode("utf-8", errors="ignore")
    return truncated


def sanitize_component(
    value: str | None,
    *,
    fallback: str = "Unknown",
    max_bytes: int = DEFAULT_MAX_COMPONENT_BYTES,
) -> str:
    """Sanitize a single path component (folder or filename stem) for FAT32 & Rockbox.

    - Normalizes Unicode to NFC so accented characters render properly in Rockbox fonts.
    - Converts separator-like illegal characters (:, /, \\, |) into ' - ' and removes
      other FAT32 illegal characters (*, ?, ", <, >) and control characters.
    - Strips leading dots (avoids hidden folders/files on macOS & Rockbox) and trailing
      dots/spaces (illegal on FAT32).
    - Guards against reserved DOS/FAT32 device names (CON, AUX, NUL, COM1, etc.).
    - Truncates cleanly on UTF-8 character boundaries within max_bytes.
    """
    if not value:
        raw = ""
    else:
        raw = unicodedata.normalize("NFC", str(value))

    cleaned = _CONTROL_CHARS_RE.sub("", raw)
    cleaned = _SEPARATOR_LIKE_RE.sub(" - ", cleaned)
    cleaned = _FORBIDDEN_CHARS_RE.sub("", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned)
    cleaned = cleaned.lstrip(". ").rstrip(". ")

    if max_bytes > 0:
        cleaned = _truncate_utf8(cleaned, max_bytes).lstrip(". ").rstrip(". ")

    if not cleaned:
        cleaned = fallback

    # Check FAT32 reserved device names (both exact name and base before '.')
    stem_upper = cleaned.split(".", 1)[0].strip().upper()
    if stem_upper in _RESERVED_FAT32_NAMES:
        cleaned = f"_{cleaned}"
        if max_bytes > 0:
            cleaned = _truncate_utf8(cleaned, max_bytes).rstrip(". ")

    return unicodedata.normalize("NFC", cleaned)


def format_track_filename(
    title: str | None,
    track_number: int | None = None,
    audio_format: str = "mp3",
    disc_number: int | None = None,
    total_discs: int | None = None,
) -> str:
    """Format a Rockbox track filename: '<NN> - <Title>.<ext>' (or '<D>-<NN> - <Title>.<ext>')."""
    ext = audio_format.lower().lstrip(".")
    if ext not in ("mp3", "m4a"):
        raise ValueError(f"Unsupported audio format: {audio_format!r}")

    safe_title = sanitize_component(title, fallback="Untitled", max_bytes=TITLE_MAX_BYTES)

    prefix = ""
    if track_number is not None and track_number > 0:
        num_str = f"{track_number:02d}" if track_number < 100 else str(track_number)
        if disc_number and total_discs and total_discs > 1:
            prefix = f"{disc_number}-{num_str} - "
        else:
            prefix = f"{num_str} - "

    return f"{prefix}{safe_title}.{ext}"


def build_rockbox_track_relpath(
    *,
    artist: str | None,
    album: str | None,
    title: str | None,
    track_number: int | None = None,
    audio_format: str = "mp3",
    disc_number: int | None = None,
    total_discs: int | None = None,
) -> str:
    """Build the canonical Rockbox root-relative POSIX path for a track.

    Example: '/Music/Daft Punk/Discovery/01 - One More Time.mp3'
    """
    safe_artist = sanitize_component(
        artist, fallback="Unknown Artist", max_bytes=ARTIST_MAX_BYTES
    )
    safe_album = sanitize_component(
        album, fallback="Unknown Album", max_bytes=ALBUM_MAX_BYTES
    )
    filename = format_track_filename(
        title=title,
        track_number=track_number,
        audio_format=audio_format,
        disc_number=disc_number,
        total_discs=total_discs,
    )
    return str(PurePosixPath("/Music") / safe_artist / safe_album / filename)


def build_rockbox_playlist_relpath(playlist_name: str | None) -> str:
    """Build the canonical Rockbox root-relative POSIX path for an .m3u8 playlist.

    Example: '/Playlists/Road Trip Mix.m3u8'
    """
    safe_name = sanitize_component(
        playlist_name, fallback="Playlist", max_bytes=PLAYLIST_MAX_BYTES
    )
    return str(PurePosixPath("/Playlists") / f"{safe_name}.m3u8")
