"""Tests for Rockbox iPod volume detection, deduplicated sync, .m3u8 generation, and Mac cleanup."""

from __future__ import annotations

from pathlib import Path

import pytest

from dewtube.artwork_and_tags import generate_placeholder_cover, is_baseline_jpeg
from dewtube.rockbox_sync import (
    InsufficientStorageError,
    cleanup_mac_copy_after_verified_transfer,
    detect_rockbox_ipod,
    ensure_ipod_free_space,
    store_track_in_mac_library,
    sync_track_to_ipod,
    write_rockbox_playlist,
)
from dewtube.sanitize import build_rockbox_track_relpath


def test_detects_rockbox_ipod_among_mounted_volumes(tmp_path: Path) -> None:
    volumes = tmp_path / "Volumes"
    usb_drive = volumes / "CAMERA_SD"
    usb_drive.mkdir(parents=True)

    # Without .rockbox, should report offline Mac mode
    offline = detect_rockbox_ipod(volumes_root=volumes)
    assert offline.connected is False

    # Mount a Rockbox iPod volume
    ipod = volumes / "ROCKBOX_IPOD"
    (ipod / ".rockbox").mkdir(parents=True)

    detected = detect_rockbox_ipod(volumes_root=volumes)
    assert detected.connected is True
    assert detected.has_rockbox_dir is True
    assert detected.volume_name == "ROCKBOX_IPOD"
    assert detected.mount_path == str(ipod)
    assert detected.ipod_id is not None
    assert (ipod / ".rockbox" / ".dewtube_id").is_file()
    assert detected.free_bytes is not None and detected.free_bytes > 0


def test_deduplicated_multi_playlist_sync_preserves_existing_ipod_music(
    tmp_path: Path,
) -> None:
    ipod = tmp_path / "IPOD"
    (ipod / ".rockbox").mkdir(parents=True)

    # Pre-existing unrelated music & playlist already on the user's iPod
    existing_song = ipod / "Music" / "Pink Floyd" / "The Wall" / "01 - In The Flesh.mp3"
    existing_song.parent.mkdir(parents=True)
    existing_song.write_bytes(b"ORIGINAL_PINK_FLOYD_BYTES")

    existing_pl = ipod / "Playlists" / "My Old Rockbox Mix.m3u8"
    existing_pl.parent.mkdir(parents=True)
    existing_pl.write_text("#EXTM3U\n/Music/Pink Floyd/The Wall/01 - In The Flesh.mp3\n", encoding="utf-8")

    # Staging tagged tracks
    staging = tmp_path / "staging"
    staging.mkdir()
    cover = generate_placeholder_cover()

    track_a_src = staging / "a.mp3"
    track_b_src = staging / "b.mp3"  # Shared across Playlist 1 and Playlist 2
    track_c_src = staging / "c.mp3"
    track_a_src.write_bytes(b"MP3_DATA_TRACK_A_" * 200)
    track_b_src.write_bytes(b"MP3_DATA_TRACK_B_" * 250)
    track_c_src.write_bytes(b"MP3_DATA_TRACK_C_" * 180)

    rel_a = build_rockbox_track_relpath(
        artist="Daft Punk", album="Discovery", title="One More Time", track_number=1, audio_format="mp3"
    )
    rel_b = build_rockbox_track_relpath(
        artist="Daft Punk", album="Discovery", title="Digital Love", track_number=3, audio_format="mp3"
    )
    rel_c = build_rockbox_track_relpath(
        artist="Nujabes", album="Modal Soul", title="Feather", track_number=1, audio_format="mp3"
    )

    # Sync Track A & Track B for Playlist 1
    res_a = sync_track_to_ipod(
        track_a_src, ipod, rockbox_relpath=rel_a, cover_jpeg=cover, safety_margin_bytes=0
    )
    res_b1 = sync_track_to_ipod(
        track_b_src, ipod, rockbox_relpath=rel_b, cover_jpeg=cover, safety_margin_bytes=0
    )
    assert res_a["copied"] is True
    assert res_b1["copied"] is True

    # Sync Track B (overlapping!) & Track C for Playlist 2
    res_b2 = sync_track_to_ipod(
        track_b_src, ipod, rockbox_relpath=rel_b, cover_jpeg=cover, safety_margin_bytes=0
    )
    res_c = sync_track_to_ipod(
        track_c_src, ipod, rockbox_relpath=rel_c, cover_jpeg=cover, safety_margin_bytes=0
    )
    assert res_b2["copied"] is False
    assert res_b2["skipped_existing"] is True
    assert res_c["copied"] is True

    # Write both .m3u8 playlists
    pl1_file = write_rockbox_playlist(
        ipod,
        "French House Favorites",
        [
            {"title": "One More Time", "artist": "Daft Punk", "duration_seconds": 320, "rockbox_relpath": rel_a},
            {"title": "Digital Love", "artist": "Daft Punk", "duration_seconds": 301, "rockbox_relpath": rel_b},
        ],
    )
    pl2_file = write_rockbox_playlist(
        ipod,
        "Late Night Study",
        [
            {"title": "Digital Love", "artist": "Daft Punk", "duration_seconds": 301, "rockbox_relpath": rel_b},
            {"title": "Feather", "artist": "Nujabes", "duration_seconds": 175, "rockbox_relpath": rel_c},
        ],
    )

    # Verify .m3u8 contents & no UTF-8 BOM
    raw_pl1 = pl1_file.read_bytes()
    assert not raw_pl1.startswith(b"\xef\xbb\xbf")
    pl1_text = raw_pl1.decode("utf-8")
    assert pl1_text.startswith("#EXTM3U\n")
    assert "#EXTINF:320,Daft Punk - One More Time" in pl1_text
    assert "/Music/Daft Punk/Discovery/01 - One More Time.mp3" in pl1_text
    assert "/Music/Daft Punk/Discovery/03 - Digital Love.mp3" in pl1_text

    pl2_text = pl2_file.read_text(encoding="utf-8")
    assert "/Music/Daft Punk/Discovery/03 - Digital Love.mp3" in pl2_text
    assert "/Music/Nujabes/Modal Soul/01 - Feather.mp3" in pl2_text

    # Every path referenced in both playlists exists on the iPod
    for m3u_text in (pl1_text, pl2_text):
        for line in m3u_text.splitlines():
            if line.startswith("/Music/"):
                assert (ipod / line.lstrip("/")).is_file()

    # Album cover.jpg exists in both album folders and is Baseline JPEG
    for album_dir in (
        ipod / "Music" / "Daft Punk" / "Discovery",
        ipod / "Music" / "Nujabes" / "Modal Soul",
    ):
        cover_file = album_dir / "cover.jpg"
        assert cover_file.is_file()
        assert is_baseline_jpeg(cover_file.read_bytes())

    # Pre-existing unrelated music & playlist remain completely untouched
    assert existing_song.read_bytes() == b"ORIGINAL_PINK_FLOYD_BYTES"
    assert "In The Flesh" in existing_pl.read_text(encoding="utf-8")


def test_keep_mac_copy_vs_cleanup_after_transfer(tmp_path: Path) -> None:
    mac_lib = tmp_path / "MacMusic"
    ipod = tmp_path / "IPOD"
    (ipod / ".rockbox").mkdir(parents=True)

    staging_file = tmp_path / "encoded.mp3"
    payload = b"TAGGED_MP3_CONTENT_" * 300
    staging_file.write_bytes(payload)
    cover = generate_placeholder_cover()

    rel = "/Music/Air/Moon Safari/01 - La Femme d'Argent.mp3"
    mac_track = store_track_in_mac_library(staging_file, mac_lib, rel, cover_jpeg=cover)
    assert mac_track.is_file()
    assert (mac_track.parent / "cover.jpg").is_file()

    # Transfer to iPod
    sync_res = sync_track_to_ipod(
        mac_track, ipod, rockbox_relpath=rel, cover_jpeg=cover, safety_margin_bytes=0
    )
    ipod_dest = Path(sync_res["dest_path"])
    assert ipod_dest.is_file()

    # If iPod file were corrupted/truncated, cleanup MUST refuse to delete Mac copy
    corrupted = tmp_path / "corrupt.mp3"
    corrupted.write_bytes(b"short")
    with pytest.raises(IOError):
        cleanup_mac_copy_after_verified_transfer(mac_track, corrupted, mac_library_root=mac_lib)
    assert mac_track.is_file()

    # With verified iPod destination, cleanup removes Mac audio file and empty album/artist folders
    cleaned = cleanup_mac_copy_after_verified_transfer(
        mac_track, ipod_dest, mac_library_root=mac_lib
    )
    assert cleaned is True
    assert not mac_track.exists()
    assert not (mac_lib / "Air").exists()
    # iPod copy remains intact
    assert ipod_dest.read_bytes() == payload


def test_insufficient_storage_precheck(tmp_path: Path) -> None:
    with pytest.raises(InsufficientStorageError):
        ensure_ipod_free_space(tmp_path, required_bytes=10**18)


def test_sync_never_overwrites_foreign_file_at_same_path_unless_allowed(
    tmp_path: Path,
) -> None:
    ipod = tmp_path / "IPOD"
    (ipod / ".rockbox").mkdir(parents=True)
    rel = build_rockbox_track_relpath(
        artist="Daft Punk", album="Discovery", title="One More Time", track_number=1, audio_format="mp3"
    )
    user_file = ipod / rel.lstrip("/")
    user_file.parent.mkdir(parents=True)
    user_file.write_bytes(b"USER_CD_RIP_BYTES")

    src = tmp_path / "new.mp3"
    src.write_bytes(b"DEWTUBE_ENCODED_" * 100)

    preserved = sync_track_to_ipod(
        src, ipod, rockbox_relpath=rel, safety_margin_bytes=0, allow_overwrite=False
    )
    assert preserved["preserved_foreign_file"] is True
    assert preserved["copied"] is False
    assert user_file.read_bytes() == b"USER_CD_RIP_BYTES"

    overwritten = sync_track_to_ipod(
        src, ipod, rockbox_relpath=rel, safety_margin_bytes=0, allow_overwrite=True
    )
    assert overwritten["copied"] is True
    assert overwritten["preserved_foreign_file"] is False
    assert user_file.read_bytes() == src.read_bytes()


def test_detect_rockbox_ipod_handles_permission_error_on_volumes_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocked_root = tmp_path / "BlockedVolumes"
    blocked_root.mkdir()
    orig_is_dir = Path.is_dir

    def _deny_is_dir(self: Path, *args, **kwargs) -> bool:
        if self == blocked_root:
            raise PermissionError(1, "Operation not permitted", str(self))
        return orig_is_dir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_dir", _deny_is_dir)
    status = detect_rockbox_ipod(volumes_root=blocked_root)
    assert status.connected is False
    assert status.permission_error is True
    assert "blocked access" in status.message.lower()

    monkeypatch.setattr(Path, "is_dir", orig_is_dir)
    orig_iterdir = Path.iterdir

    def _deny_iterdir(self: Path):
        if self == blocked_root:
            raise PermissionError(1, "Operation not permitted", str(self))
        return orig_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", _deny_iterdir)
    status2 = detect_rockbox_ipod(volumes_root=blocked_root)
    assert status2.connected is False
    assert status2.permission_error is True
    assert "blocked access" in status2.message.lower()


def test_job_runner_does_not_claim_or_overwrite_foreign_ipod_file(
    tmp_path: Path,
) -> None:
    from dewtube.config import ConfigManager
    from dewtube.db import Database
    from dewtube.job_runner import JobRunner
    from dewtube.ytmusic_service import YTMusicService

    data_dir = tmp_path / "data"
    mac_lib = tmp_path / "mac_lib"
    volumes = tmp_path / "Volumes"
    ipod = volumes / "IPOD"
    (ipod / ".rockbox").mkdir(parents=True)

    foreign_bytes = b"USER_ORIGINAL_FLAC_RIP_DATA" * 100
    foreign = ipod / "Music" / "Daft Punk" / "Discovery" / "01 - One More Time.mp3"
    foreign.parent.mkdir(parents=True)
    foreign.write_bytes(foreign_bytes)

    cfg = ConfigManager(data_dir=data_dir)
    cfg.save(cfg.load().model_copy(update={"mac_library_dir": str(mac_lib), "audio_format": "mp3"}))
    db = Database(cfg.db_path)

    class FakeYT:
        def get_playlist(self, pid, limit=None):
            return {
                "id": pid,
                "title": "Test PL",
                "tracks": [
                    {
                        "videoId": "vid12345678",
                        "title": "One More Time",
                        "artists": [{"name": "Daft Punk"}],
                        "album": {"name": "Discovery", "id": None},
                        "duration_seconds": 320,
                        "isAvailable": True,
                    }
                ],
            }

    yt = YTMusicService(config=cfg, db=db, yt_factory=lambda _: FakeYT())
    yt.save_and_verify_headers(
        "cookie: SAPISID=abc/def; __Secure-3PAPISID=abc/def\norigin: https://music.youtube.com",
        verify_remote=False,
    )
    runner = JobRunner(config=cfg, db=db, ytmusic=yt, volumes_root=volumes)
    job = runner.start_job(mode="sync_ipod", playlist_ids=["PL1"])
    runner.wait_for_active_job(10)

    ipod_status = runner.detect_ipod()
    synced = db.get_ipod_synced_map(["vid12345678"], "mp3", ipod_id=ipod_status.ipod_id)
    assert synced == {}
    assert foreign.read_bytes() == foreign_bytes
    assert db.get_job(job["job_id"])["status"] == "completed"
