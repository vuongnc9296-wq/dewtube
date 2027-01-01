"""Direct stock Apple iPod Video / Classic iTunesDB sync powered by pygpod."""

from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path
from typing import Any

from mutagen.id3 import ID3
from mutagen.mp4 import MP4

logger = logging.getLogger(__name__)


def _read_embedded_artwork_jpeg(audio_path: Path) -> bytes | None:
    """Extract embedded front cover JPEG from an MP3/M4A file, or sibling cover.jpg."""
    suffix = audio_path.suffix.lower()
    try:
        if suffix == ".mp3":
            tags = ID3(str(audio_path))
            for frame in tags.values():
                if getattr(frame, "FrameID", "") == "APIC" and getattr(frame, "data", None):
                    return bytes(frame.data)
        elif suffix in (".m4a", ".mp4"):
            mp4 = MP4(str(audio_path))
            covers = mp4.tags.get("covr") if mp4.tags else None
            if covers:
                return bytes(covers[0])
    except Exception:
        pass

    sibling_cover = audio_path.parent / "cover.jpg"
    if sibling_cover.is_file():
        try:
            return sibling_cover.read_bytes()
        except OSError:
            pass
    return None


def backup_itunes_db(ipod_mount: Path, backup_root: Path) -> Path | None:
    """Create a timestamped backup of iTunesDB/ArtworkDB before mutating the iPod."""
    itunes_dir = ipod_mount / "iPod_Control" / "iTunes"
    itunes_db = itunes_dir / "iTunesDB"
    if not itunes_db.is_file():
        return None

    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest_dir = backup_root / f"ipod_{stamp}"
    dest_dir.mkdir(parents=True, exist_ok=True)

    for rel in (
        Path("iPod_Control/iTunes/iTunesDB"),
        Path("iPod_Control/iTunes/iTunesCDB"),
        Path("iPod_Control/Artwork/ArtworkDB"),
        Path("iPod_Control/Device/SysInfo"),
    ):
        src = ipod_mount / rel
        if src.is_file():
            dst = dest_dir / rel.name
            shutil.copy2(src, dst)
    return dest_dir


def _track_dedupe_key(title: str | None, artist: str | None, album: str | None) -> tuple[str, str, str]:
    return (
        (title or "").strip().lower(),
        (artist or "").strip().lower(),
        (album or "").strip().lower(),
    )


def _resolve_source_audio_path(
    track: dict[str, Any],
    ipod_mount: Path,
) -> Path | None:
    mac_path = track.get("mac_file_path")
    if isinstance(mac_path, str) and mac_path:
        p = Path(mac_path)
        if p.is_file():
            return p
    rel = track.get("rockbox_relpath")
    if isinstance(rel, str) and rel:
        p = ipod_mount / rel.lstrip("/")
        if p.is_file():
            return p
    return None


def _get_or_create_playlist(db: Any, name: str) -> Any:
    existing = db.get_playlist(name)
    if existing is not None:
        return existing
    return db.create_playlist(name)


def sync_tracks_to_apple_ipod(
    *,
    ipod_mount: Path,
    playlists_plan: list[dict[str, Any]],
    resolved_tracks_by_vid: dict[str, dict[str, Any]],
    backup_root: Path,
    on_progress: Any | None = None,
) -> dict[str, Any]:
    """Backup iTunesDB and non-destructively add synced tracks, artwork, and playlists.

    Safe for stock Apple iPod Video 5G/5.5G (no hash58/72/AB required) and preserves
    all pre-existing songs and playlists already stored in iTunesDB.
    """
    itunes_db_path = ipod_mount / "iPod_Control" / "iTunes" / "iTunesDB"
    if not itunes_db_path.is_file():
        return {
            "skipped": True,
            "reason": "No iPod_Control/iTunes/iTunesDB found on mounted volume.",
            "tracks_added": 0,
            "playlists_updated": [],
            "backup_dir": None,
        }

    backup_dir = backup_itunes_db(ipod_mount, backup_root)

    import pygpod  # Lazy import so app startup stays light

    db = pygpod.Database(str(ipod_mount))

    existing_by_key: dict[tuple[str, str, str], Any] = {}
    for tr in db.tracks:
        key = _track_dedupe_key(
            getattr(tr, "title", None),
            getattr(tr, "artist", None),
            getattr(tr, "album", None),
        )
        existing_by_key[key] = tr

    ipod_track_by_vid: dict[str, Any] = {}
    tracks_added = 0
    total_to_process = len(resolved_tracks_by_vid)

    for idx, (vid, meta) in enumerate(resolved_tracks_by_vid.items(), start=1):
        title = str(meta.get("title") or "Untitled").strip()
        artist = str(meta.get("artist") or "Unknown Artist").strip()
        album = str(meta.get("album") or "Unknown Album").strip()
        if on_progress is not None:
            try:
                on_progress(idx, total_to_process, f"Writing to Apple DB: {title}")
            except Exception:
                pass
        key = _track_dedupe_key(title, artist, album)

        if key in existing_by_key:
            ipod_track_by_vid[vid] = existing_by_key[key]
            continue

        src_path = _resolve_source_audio_path(meta, ipod_mount)
        if src_path is None:
            logger.warning("Skipping Apple DB sync for %s: source audio file not found", vid)
            continue

        add_kwargs: dict[str, Any] = {
            "title": title,
            "artist": artist,
            "album": album,
        }
        album_artist = meta.get("album_artist")
        if album_artist:
            add_kwargs["album_artist"] = str(album_artist)
        year = meta.get("year")
        if year and str(year).strip().isdigit():
            add_kwargs["year"] = int(str(year).strip())
        track_num = meta.get("track_number")
        if isinstance(track_num, int) and track_num > 0:
            add_kwargs["track_number"] = track_num
        total_tracks = meta.get("total_tracks")
        if isinstance(total_tracks, int) and total_tracks > 0:
            add_kwargs["total_tracks"] = total_tracks
        disc_num = meta.get("disc_number")
        if isinstance(disc_num, int) and disc_num > 0:
            add_kwargs["disc_number"] = disc_num
        total_discs = meta.get("total_discs")
        if isinstance(total_discs, int) and total_discs > 0:
            add_kwargs["total_discs"] = total_discs

        ipod_track = db.add_track(str(src_path), copy=True, **add_kwargs)

        art_bytes = _read_embedded_artwork_jpeg(src_path)
        if art_bytes:
            try:
                db.set_artwork(ipod_track, art_bytes)
            except Exception as exc:
                logger.warning("Could not embed iPod ArtworkDB cover for %s: %s", vid, exc)

        existing_by_key[key] = ipod_track
        ipod_track_by_vid[vid] = ipod_track
        tracks_added += 1

    playlists_updated: list[str] = []
    for pl in playlists_plan:
        pl_title = str(pl.get("title") or "").strip()
        if not pl_title:
            continue
        pl_tracks = [
            ipod_track_by_vid[t["video_id"]]
            for t in (pl.get("tracks") or [])
            if t.get("video_id") in ipod_track_by_vid
        ]
        if not pl_tracks:
            continue
        target_pl = _get_or_create_playlist(db, pl_title)
        existing_ids = {
            getattr(t, "db_id", None) or getattr(t, "id", None) or id(t)
            for t in getattr(target_pl, "tracks", [])
        }
        for tr in pl_tracks:
            tid = getattr(tr, "db_id", None) or getattr(tr, "id", None) or id(tr)
            if tid not in existing_ids:
                db.add_track_to_playlist(target_pl, tr)
                existing_ids.add(tid)
        playlists_updated.append(pl_title)

    if on_progress is not None:
        try:
            on_progress(total_to_process, total_to_process, "Saving iTunesDB & ArtworkDB…")
        except Exception:
            pass
    db.save()
    return {
        "skipped": False,
        "tracks_added": tracks_added,
        "playlists_updated": playlists_updated,
        "backup_dir": str(backup_dir) if backup_dir else None,
    }
