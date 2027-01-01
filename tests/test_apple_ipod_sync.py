"""Tests for stock Apple iPod iTunesDB detection and pygpod sync."""

from __future__ import annotations

import io
import subprocess
from pathlib import Path

from PIL import Image
import pygpod

from dewtube.apple_ipod_sync import sync_tracks_to_apple_ipod
from dewtube.artwork_and_tags import tag_mp3_file
from dewtube.config import find_ffmpeg_binary
from dewtube.rockbox_sync import detect_rockbox_ipod


def _create_sample_mp3(dest: Path, *, title: str, artist: str, album: str) -> None:
    ffmpeg = find_ffmpeg_binary()
    assert ffmpeg is not None
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.6",
            "-c:a",
            "libmp3lame",
            "-q:a",
            "2",
            "-ar",
            "44100",
            "-ac",
            "2",
            str(dest),
        ],
        check=True,
        capture_output=True,
    )
    img = Image.new("RGB", (500, 500), (240, 60, 80))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90, progressive=False, subsampling=0)
    jpeg = buf.getvalue()
    tag_mp3_file(
        dest,
        {
            "title": title,
            "artist": artist,
            "album_artist": artist,
            "album": album,
            "track_number": 1,
            "total_tracks": 1,
            "year": "2005",
            "video_id": "vid_apple_1",
        },
        jpeg,
    )


def test_detects_stock_apple_ipod_and_syncs_itunes_db_with_backup(tmp_path: Path) -> None:
    ipod_mount = tmp_path / "MY_IPOD"
    itunes_dir = ipod_mount / "iPod_Control" / "iTunes"
    music_dir = ipod_mount / "iPod_Control" / "Music"
    itunes_dir.mkdir(parents=True)
    music_dir.mkdir(parents=True)

    # Create a valid empty iPod filesystem & iTunesDB with pygpod
    pygpod.init_ipod(str(ipod_mount))

    status = detect_rockbox_ipod(volumes_root=tmp_path)
    assert status.connected is True
    assert status.has_itunes_db is True
    assert status.has_rockbox_dir is False

    src_mp3 = tmp_path / "mac_song.mp3"
    _create_sample_mp3(src_mp3, title="Last Night on Earth", artist="Green Day", album="21st Century Breakdown")

    backup_root = tmp_path / "backups"
    playlists_plan = [
        {"id": "PL1", "title": "karaa", "tracks": [{"video_id": "vid_apple_1"}]}
    ]
    resolved = {
        "vid_apple_1": {
            "video_id": "vid_apple_1",
            "title": "Last Night on Earth",
            "artist": "Green Day",
            "album": "21st Century Breakdown",
            "album_artist": "Green Day",
            "track_number": 1,
            "total_tracks": 1,
            "year": "2009",
            "mac_file_path": str(src_mp3),
        }
    }

    res1 = sync_tracks_to_apple_ipod(
        ipod_mount=ipod_mount,
        playlists_plan=playlists_plan,
        resolved_tracks_by_vid=resolved,
        backup_root=backup_root,
    )
    assert res1["skipped"] is False
    assert res1["tracks_added"] == 1
    assert res1["playlists_updated"] == ["karaa"]
    assert res1["backup_dir"] is not None
    assert (Path(res1["backup_dir"]) / "iTunesDB").is_file()

    # Verify DB contents & idempotency on second sync
    check_db = pygpod.Database(str(ipod_mount))
    assert any(t.title == "Last Night on Earth" for t in check_db.tracks)
    pl = check_db.get_playlist("karaa")
    assert pl is not None
    assert len(pl.tracks) == 1

    res2 = sync_tracks_to_apple_ipod(
        ipod_mount=ipod_mount,
        playlists_plan=playlists_plan,
        resolved_tracks_by_vid=resolved,
        backup_root=backup_root,
    )
    assert res2["tracks_added"] == 0
