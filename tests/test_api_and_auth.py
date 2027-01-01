"""End-to-end tests for YouTube Music header/cURL auth, FastAPI endpoints, and job runner."""

from __future__ import annotations

import io
import stat
import subprocess
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest
from mutagen.id3 import ID3
from mutagen.mp4 import MP4
from PIL import Image
from ytmusicapi import YTMusic
from ytmusicapi.auth.types import AuthType

from dewtube.artwork_and_tags import is_baseline_jpeg
from dewtube.config import find_ffmpeg_binary
from dewtube.downloader import ProgressCallback
from dewtube.main import create_app
from dewtube.ytmusic_service import AuthValidationError, parse_browser_headers


SAMPLE_CHROME_CURL = r"""
curl 'https://music.youtube.com/youtubei/v1/browse?prettyPrint=false' \
  -H 'accept: */*' \
  -H $'user-agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36' \
  -H 'x-goog-visitor-id: CgtVekxtest123' \
  -b 'VISITOR_INFO1_LIVE=xyz; SID=abc; SAPISID=fake_sapisid_value/12345; __Secure-1PSID=def' \
  --data-raw $'{"context":{"client":{"clientName":"WEB_REMIX"}}}'
"""

SAMPLE_RAW_HEADERS = """
POST /youtubei/v1/browse?prettyPrint=false HTTP/2
:authority: music.youtube.com
:method: POST
cookie: VISITOR_INFO1_LIVE=abc; __Secure-3PAPISID=real_3papisid/998877; HSID=foo
x-goog-authuser: 1
user-agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5)
"""


def test_parse_curl_and_raw_headers_compatible_with_ytmusicapi(tmp_path: Path) -> None:
    # 1. Chrome macOS cURL with -b cookie flag, ANSI-C $'...' quotes, and only SAPISID
    parsed_curl = parse_browser_headers(SAMPLE_CHROME_CURL)
    assert "__Secure-3PAPISID=fake_sapisid_value/12345" in parsed_curl["cookie"]
    assert parsed_curl["authorization"].startswith("SAPISIDHASH ")
    assert parsed_curl["x-goog-authuser"] == "0"
    assert parsed_curl["origin"] == "https://music.youtube.com"

    # Verify genuine ytmusicapi.YTMusic accepts our generated browser.json as AuthType.BROWSER
    browser_json = tmp_path / "browser.json"
    import json

    browser_json.write_text(json.dumps(parsed_curl), encoding="utf-8")
    ytm = YTMusic(str(browser_json))
    assert ytm.auth_type == AuthType.BROWSER

    # 2. Raw HTTP/2 DevTools headers
    parsed_raw = parse_browser_headers(SAMPLE_RAW_HEADERS)
    assert "__Secure-3PAPISID=real_3papisid/998877" in parsed_raw["cookie"]
    assert parsed_raw["x-goog-authuser"] == "1"
    assert parsed_raw["authorization"].startswith("SAPISIDHASH ")

    # 3. Missing cookie / missing SAPISID rejected cleanly
    with pytest.raises(AuthValidationError):
        parse_browser_headers("user-agent: Mozilla/5.0\naccept: */*")
    with pytest.raises(AuthValidationError):
        parse_browser_headers("cookie: VISITOR_INFO1_LIVE=only_logged_out_cookie")


class FakeYTMusicClient:
    """Deterministic fake YTMusic client tracking album cache hits."""

    def __init__(self, should_fail_auth: bool = False) -> None:
        self.should_fail_auth = should_fail_auth
        self.album_calls = 0

    def get_library_playlists(self, limit: int | None = None) -> list[dict[str, Any]]:
        if self.should_fail_auth:
            raise RuntimeError("401 Unauthorized")
        return [
            {
                "playlistId": "PL_FRENCH",
                "title": "French Touch: Essentials",
                "count": "2",
                "thumbnails": [
                    {
                        "url": "https://lh3.googleusercontent.com/pl_french=w120-h120-l90-rj",
                        "width": 120,
                        "height": 120,
                    }
                ],
            },
            {
                "playlistId": "PL_CHILL",
                "title": "Night Drive?",
                "count": 2,
                "thumbnails": [],
            },
        ]

    def get_liked_songs(self, limit: int | None = None) -> dict[str, Any]:
        return {
            "id": "LM",
            "title": "Liked Music",
            "trackCount": 1,
            "tracks": [
                {
                    "videoId": "vid_omt",
                    "title": "One More Time",
                    "artists": [{"name": "Daft Punk"}],
                    "album": {"name": "Discovery", "id": "MPREb_discovery"},
                    "duration_seconds": 320,
                    "thumbnails": [
                        {"url": "https://lh3.googleusercontent.com/omt=w120-h120", "width": 120, "height": 120}
                    ],
                }
            ],
        }

    def get_playlist(self, playlist_id: str, limit: int | None = None) -> dict[str, Any]:
        if playlist_id == "PL_FRENCH":
            return {
                "id": "PL_FRENCH",
                "title": "French Touch: Essentials",
                "tracks": [
                    {
                        "videoId": "vid_omt",
                        "title": "One More Time",
                        "artists": [{"name": "Daft Punk"}, {"name": "Romanthony"}],
                        "album": {"name": "Discovery", "id": "MPREb_discovery"},
                        "duration": "5:20",
                        "thumbnails": [
                            {"url": "https://lh3.googleusercontent.com/omt=w120-h120", "width": 120, "height": 120}
                        ],
                    },
                    {
                        "videoId": "",
                        "isAvailable": False,
                        "title": "Deleted Region-Locked Song",
                        "artists": [{"name": "Ghost"}],
                    },
                ],
            }
        if playlist_id == "PL_CHILL":
            return {
                "id": "PL_CHILL",
                "title": "Night Drive?",
                "tracks": [
                    # Overlaps with PL_FRENCH!
                    {
                        "videoId": "vid_omt",
                        "title": "One More Time",
                        "artists": [{"name": "Daft Punk"}, {"name": "Romanthony"}],
                        "album": {"name": "Discovery", "id": "MPREb_discovery"},
                        "duration_seconds": 320,
                    },
                    # Non-album YouTube single
                    {
                        "videoId": "vid_single",
                        "title": "Midnight Synthesis (Live)",
                        "artists": [{"name": "Kavinsky"}],
                        "album": None,
                        "duration_seconds": 215,
                    },
                ],
            }
        raise KeyError(playlist_id)

    def get_album(self, browse_id: str) -> dict[str, Any]:
        self.album_calls += 1
        assert browse_id == "MPREb_discovery"
        return {
            "title": "Discovery",
            "artists": [{"name": "Daft Punk"}],
            "year": "2001",
            "trackCount": 14,
            "thumbnails": [
                {
                    "url": "https://lh3.googleusercontent.com/discovery_art=w120-h120-l90-rj",
                    "width": 544,
                    "height": 544,
                }
            ],
            "tracks": [
                {"videoId": "vid_omt", "title": "One More Time", "trackNumber": 1},
                {"videoId": "vid_aero", "title": "Aerodynamic", "trackNumber": 2},
            ],
        }


@pytest.mark.asyncio
async def test_full_api_auth_settings_and_end_to_end_job_pipelines(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "dewtube_data"
    mac_lib_dir = tmp_path / "MacLibrary"
    volumes_root = tmp_path / "Volumes"
    ipod_mount = volumes_root / "MY_ROCKBOX"
    (ipod_mount / ".rockbox").mkdir(parents=True)

    # Pre-generate a short valid WAV file via Homebrew FFmpeg so fake stream downloader is fast & offline
    ffmpeg_bin = find_ffmpeg_binary()
    assert ffmpeg_bin is not None
    seed_wav = tmp_path / "seed.wav"
    subprocess.run(
        [
            ffmpeg_bin,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=523.25:duration=0.35",
            str(seed_wav),
        ],
        check=True,
    )
    seed_wav_bytes = seed_wav.read_bytes()

    # Create a progressive 16:9 test thumbnail to prove artwork pipeline normalizes to 500x500 Baseline JPEG
    art_img = Image.new("RGB", (1280, 720), (35, 110, 210))
    art_buf = io.BytesIO()
    art_img.save(art_buf, format="JPEG", progressive=True)
    progressive_thumb_bytes = art_buf.getvalue()

    downloaded_videos: list[str] = []

    def _fake_stream_downloader(
        video_id: str,
        staging_dir: Path,
        on_progress: ProgressCallback | None,
        cancel_event: threading.Event | None,
    ) -> Path:
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("Cancelled")
        downloaded_videos.append(video_id)
        if on_progress:
            on_progress(0.5, 512000.0)
            on_progress(1.0, 512000.0)
        out = staging_dir / f"{video_id}.wav"
        out.write_bytes(seed_wav_bytes)
        return out

    fake_ytm = FakeYTMusicClient()

    app = create_app(
        data_dir=data_dir,
        yt_factory=lambda _auth_path: fake_ytm,
        volumes_root=volumes_root,
        stream_downloader=_fake_stream_downloader,
        artwork_http_get=lambda _url: progressive_thumb_bytes,
        safety_margin_bytes=0,
    )
    # Point Mac library inside tmp_path
    app.state.container.config.update({"mac_library_dir": str(mac_lib_dir)})

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Initial unauthenticated status
        st = (await client.get("/api/status")).json()
        assert st["authenticated"] is False
        assert st["ffmpeg_ready"] is True
        assert st["ipod"]["connected"] is True
        assert st["ipod"]["volume_name"] == "MY_ROCKBOX"

        # Playlists require auth
        unauth_resp = await client.get("/api/playlists")
        assert unauth_resp.status_code == 401

        # 2. Failed remote auth rolls back browser.json cleanly
        fake_ytm.should_fail_auth = True
        bad_auth = await client.post(
            "/api/auth/headers",
            json={"headers_raw": SAMPLE_CHROME_CURL, "verify_remote": True},
        )
        assert bad_auth.status_code == 400
        assert not (data_dir / "browser.json").exists()

        # 3. Valid auth writes 0600 browser.json
        fake_ytm.should_fail_auth = False
        ok_auth = await client.post(
            "/api/auth/headers",
            json={"headers_raw": SAMPLE_CHROME_CURL, "verify_remote": True},
        )
        assert ok_auth.status_code == 200
        assert ok_auth.json()["authenticated"] is True
        mode_bits = stat.S_IMODE((data_dir / "browser.json").stat().st_mode)
        assert mode_bits == 0o600

        # 4. List playlists (includes synthesized Liked Music LM)
        pls = (await client.get("/api/playlists")).json()["playlists"]
        pl_ids = [p["id"] for p in pls]
        assert "LM" in pl_ids
        assert "PL_FRENCH" in pl_ids
        # Verify thumbnail upgraded to =w600-h600-l90-rj
        french_pl = next(p for p in pls if p["id"] == "PL_FRENCH")
        assert french_pl["thumbnail"].endswith("=w600-h600-l90-rj")

        # 5. Playlist detail with album enrichment caches get_album in SQLite
        detail1 = (await client.get("/api/playlists/PL_FRENCH?enrich_albums=true")).json()
        detail2 = (await client.get("/api/playlists/LM?enrich_albums=true")).json()
        assert fake_ytm.album_calls == 1  # Cached across playlists!
        assert detail2["tracks"][0]["year"] == "2001"  # LM enriched from the SQLite cache
        omt_track = detail1["tracks"][0]
        assert omt_track["year"] == "2001"
        assert omt_track["track_number"] == 1
        assert omt_track["total_tracks"] == 14
        assert omt_track["album_artist"] == "Daft Punk"
        assert detail1["tracks"][1]["is_available"] is False

        # 6. Run 'download_mac' job in default MP3 mode
        start_mp3 = await client.post(
            "/api/jobs/start",
            json={"mode": "download_mac", "playlist_ids": ["PL_FRENCH"]},
        )
        assert start_mp3.status_code == 200
        mp3_job_id = start_mp3.json()["job"]["job_id"]
        app.state.container.runner.wait_for_active_job(timeout=15.0)

        finished_mp3 = (await client.get(f"/api/jobs/{mp3_job_id}")).json()["job"]
        assert finished_mp3["status"] == "completed"
        assert finished_mp3["completed_items"] == 1

        expected_mac_mp3 = mac_lib_dir / "Daft Punk" / "Discovery" / "01 - One More Time.mp3"
        assert expected_mac_mp3.is_file()
        id3 = ID3(str(expected_mac_mp3), translate=False)
        assert str(id3["TIT2"]) == "One More Time"
        assert str(id3["TPE1"]) == "Daft Punk, Romanthony"
        assert str(id3["TPE2"]) == "Daft Punk"
        assert str(id3["TYER"]) == "2001"
        assert is_baseline_jpeg(id3.getall("APIC")[0].data)

        # Check on_mac badge
        refreshed = (await client.get("/api/playlists/PL_FRENCH")).json()
        assert refreshed["tracks"][0]["on_mac"] is True

        # 7. Toggle settings to M4A + cleanup_after_transfer and sync TWO overlapping playlists to Rockbox iPod!
        downloaded_videos.clear()
        upd = await client.post(
            "/api/settings",
            json={
                "audio_format": "m4a",
                "storage_mode": "cleanup_after_transfer",
            },
        )
        assert upd.status_code == 200
        assert upd.json()["settings"]["audio_format"] == "m4a"
        assert upd.json()["settings"]["storage_mode"] == "cleanup_after_transfer"

        start_sync = await client.post(
            "/api/jobs/start",
            json={
                "mode": "sync_ipod",
                "playlist_ids": ["PL_FRENCH", "PL_CHILL"],
            },
        )
        assert start_sync.status_code == 200
        sync_job_id = start_sync.json()["job"]["job_id"]
        app.state.container.runner.wait_for_active_job(timeout=20.0)

        finished_sync = (await client.get(f"/api/jobs/{sync_job_id}")).json()["job"]
        assert finished_sync["status"] == "completed"
        assert finished_sync["completed_items"] == 2  # Deduplicated: vid_omt + vid_single

        # Overlapping vid_omt was only downloaded ONCE across the two playlists!
        assert downloaded_videos.count("vid_omt") == 1
        assert downloaded_videos.count("vid_single") == 1

        # Verify M4A files + cover.jpg + both .m3u8 playlists on simulated Rockbox iPod
        ipod_omt = ipod_mount / "Music" / "Daft Punk" / "Discovery" / "01 - One More Time.m4a"
        ipod_single = (
            ipod_mount
            / "Music"
            / "Kavinsky"
            / "Night Drive"
            / "02 - Midnight Synthesis (Live).m4a"
        )
        assert ipod_omt.is_file()
        assert ipod_single.is_file()
        assert is_baseline_jpeg((ipod_omt.parent / "cover.jpg").read_bytes())

        mp4_tags = MP4(str(ipod_omt)).tags
        assert mp4_tags is not None
        assert mp4_tags["\xa9nam"] == ["One More Time"]
        assert mp4_tags["\xa9day"] == ["2001"]
        assert is_baseline_jpeg(bytes(mp4_tags["covr"][0]))

        pl_french_m3u = ipod_mount / "Playlists" / "French Touch - Essentials.m3u8"
        pl_chill_m3u = ipod_mount / "Playlists" / "Night Drive.m3u8"
        assert pl_french_m3u.is_file()
        assert pl_chill_m3u.is_file()
        assert "/Music/Daft Punk/Discovery/01 - One More Time.m4a" in pl_french_m3u.read_text(encoding="utf-8")
        chill_text = pl_chill_m3u.read_text(encoding="utf-8")
        assert "/Music/Daft Punk/Discovery/01 - One More Time.m4a" in chill_text
        assert "/Music/Kavinsky/Night Drive/02 - Midnight Synthesis (Live).m4a" in chill_text

        # Verify Mac M4A copies were cleaned up after verified iPod transfer (while earlier MP3 stays untouched!)
        assert not (mac_lib_dir / "Daft Punk" / "Discovery" / "01 - One More Time.m4a").exists()
        assert not (mac_lib_dir / "Kavinsky").exists()
        assert expected_mac_mp3.is_file()

        # Check on_ipod badge in M4A mode
        chill_detail = (await client.get("/api/playlists/PL_CHILL")).json()
        assert chill_detail["tracks"][0]["on_ipod"] is True
        assert chill_detail["tracks"][0]["on_mac"] is False

        # 8. Disconnect auth
        del_resp = await client.delete("/api/auth")
        assert del_resp.status_code == 200
        assert (await client.get("/api/status")).json()["authenticated"] is False


def test_importing_main_has_no_side_effects_and_app_is_lazy(tmp_path: Path) -> None:
    import os
    import sys

    data_dir = tmp_path / "lazy_data"
    env = {**os.environ, "DEWTUBE_DATA_DIR": str(data_dir)}
    project_root = str(Path(__file__).resolve().parent.parent)

    subprocess.run(
        [sys.executable, "-c", "import dewtube.main"],
        check=True,
        env=env,
        cwd=project_root,
    )
    assert not data_dir.exists()

    # `uvicorn dewtube.main:app` resolves the attribute via getattr -> app is built on demand
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import dewtube.main as m; from fastapi import FastAPI; "
            "assert isinstance(m.app, FastAPI); assert m.app is m.app",
        ],
        check=True,
        env=env,
        cwd=project_root,
    )
    assert (data_dir / "dewtube.db").is_file()
