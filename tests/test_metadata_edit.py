"""End-to-end tests for pre-download track metadata editing (API, DB, tagging, sync, and UI)."""

from __future__ import annotations

import base64
import io
import subprocess
import threading
from pathlib import Path
from typing import Any

import httpx
import pytest
from mutagen.id3 import ID3
from mutagen.mp4 import MP4
from PIL import Image

from dewtube.artwork_and_tags import is_baseline_jpeg
from dewtube.config import find_deno_binary, find_ffmpeg_binary
from dewtube.downloader import ProgressCallback
from dewtube.main import create_app
from tests.test_api_and_auth import FakeYTMusicClient, SAMPLE_CHROME_CURL


def _make_wide_png_data_url(color: tuple[int, int, int] = (230, 80, 120)) -> str:
    img = Image.new("RGBA", (960, 540), (*color, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


@pytest.mark.asyncio
async def test_metadata_override_validation_and_security_edge_cases(tmp_path: Path) -> None:
    app = create_app(
        data_dir=tmp_path / "data",
        yt_factory=lambda _p: FakeYTMusicClient(),
        volumes_root=tmp_path / "Volumes",
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Invalid video_id rejected across GET, PUT, PATCH, DELETE
        for bad_id in ("ab", "bad$id", "vid with space", "x" * 65):
            assert (await client.get(f"/api/tracks/{bad_id}/metadata")).status_code == 400
            assert (
                await client.put(f"/api/tracks/{bad_id}/metadata", json={"title": "Ok"})
            ).status_code == 400
            assert (
                await client.patch(f"/api/tracks/{bad_id}/metadata", json={"title": "Ok"})
            ).status_code == 400
            assert (await client.delete(f"/api/tracks/{bad_id}/metadata")).status_code == 400

        # 2. Empty / whitespace-only / null required fields rejected with 400
        for bad_payload in (
            {"title": ""},
            {"title": "   \t\n  "},
            {"title": None},
            {"artist": ""},
            {"artist": "   "},
            {"artist": None},
            {"album": ""},
            {"album": "   "},
            {"album": None},
        ):
            resp = await client.put("/api/tracks/vid_omt/metadata", json=bad_payload)
            assert resp.status_code == 400, f"Expected 400 for {bad_payload}, got {resp.status_code}"

        # 3. Unknown extra fields and boolean coercions rejected with 422
        assert (
            await client.put("/api/tracks/vid_omt/metadata", json={"typo_field": "val"})
        ).status_code == 422
        assert (
            await client.put("/api/tracks/vid_omt/metadata", json={"track_number": True})
        ).status_code == 422
        assert (
            await client.put("/api/tracks/vid_omt/metadata", json={"year": False})
        ).status_code == 422

        # 4. Out-of-range / non-numeric integers and cross-field inversions rejected with 400
        for bad_nums in (
            {"track_number": 0},
            {"track_number": -3},
            {"track_number": 10000},
            {"track_number": "abc"},
            {"total_tracks": 0},
            {"disc_number": 0},
            {"disc_number": 100},
            {"total_discs": -1},
            {"track_number": 8, "total_tracks": 5},
            {"disc_number": 3, "total_discs": 2},
        ):
            resp = await client.put("/api/tracks/vid_omt/metadata", json=bad_nums)
            assert resp.status_code == 400, f"Expected 400 for {bad_nums}"

        # 5. Invalid years and unsafe cover_url schemes (XSS / local file) rejected with 400
        for bad_meta in (
            {"year": "99"},
            {"year": "abcd"},
            {"year": "0850"},
            {"year": "3050"},
            {"cover_url": "javascript:alert(1)"},
            {"cover_url": "file:///etc/passwd"},
            {"cover_url": "ftp://example.com/art.jpg"},
            {"cover_url": "https://example.com/has space.jpg"},
            {"cover_url": "/api/artwork/../../browser.json"},
        ):
            resp = await client.put("/api/tracks/vid_omt/metadata", json=bad_meta)
            assert resp.status_code == 400, f"Expected 400 for {bad_meta}"

        # 6. Incremental PATCH cross-field validation & control-character stripping
        r1 = await client.put(
            "/api/tracks/vid_omt/metadata",
            json={"title": "  Clean\nTitle\tHere  ", "track_number": "6"},
        )
        assert r1.status_code == 200
        assert r1.json()["overrides"] == {"title": "Clean Title Here", "track_number": 6}

        # Patching total_tracks=4 when existing track_number=6 must fail!
        bad_patch = await client.patch(
            "/api/tracks/vid_omt/metadata",
            json={"total_tracks": 4},
        )
        assert bad_patch.status_code == 400

        # Patching total_tracks=10 merges cleanly with existing overrides
        ok_patch = await client.patch(
            "/api/tracks/vid_omt/metadata",
            json={"total_tracks": 10, "year": 1895},
        )
        assert ok_patch.status_code == 200
        assert ok_patch.json()["overrides"] == {
            "title": "Clean Title Here",
            "track_number": 6,
            "total_tracks": 10,
            "year": "1895",
        }

        # 7. Artwork upload normalizes 16:9 PNG to 500x500 Baseline JPEG & blocks path traversal
        bad_upload = await client.post("/api/artwork/upload", json={"data_url": "not_a_data_url"})
        assert bad_upload.status_code == 400

        bad_img = await client.post(
            "/api/artwork/upload",
            json={"data_url": "data:image/png;base64," + base64.b64encode(b"not_png_bytes").decode()},
        )
        assert bad_img.status_code == 400

        up = await client.post(
            "/api/artwork/upload",
            json={"data_url": _make_wide_png_data_url()},
        )
        assert up.status_code == 200
        cover_url = up.json()["cover_url"]
        assert cover_url.startswith("/api/artwork/") and cover_url.endswith(".jpg")

        served = await client.get(cover_url)
        assert served.status_code == 200
        assert served.headers["content-type"].startswith("image/jpeg")
        assert is_baseline_jpeg(served.content, expected_size=500)

        assert (await client.get("/api/artwork/invalid_name.jpg")).status_code == 400
        assert (await client.get(f"/api/artwork/{'a' * 64}.jpg")).status_code == 404


@pytest.mark.asyncio
async def test_predownload_and_postdownload_metadata_edit_end_to_end(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "dewtube_data"
    mac_lib_dir = tmp_path / "MacLibrary"
    volumes_root = tmp_path / "Volumes"
    ipod_mount = volumes_root / "MY_ROCKBOX"
    (ipod_mount / ".rockbox").mkdir(parents=True)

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
            "sine=frequency=440:duration=0.35",
            str(seed_wav),
        ],
        check=True,
    )
    seed_wav_bytes = seed_wav.read_bytes()

    default_art = Image.new("RGB", (640, 640), (30, 90, 190))
    default_buf = io.BytesIO()
    default_art.save(default_buf, format="JPEG", progressive=True)
    default_art_bytes = default_buf.getvalue()

    downloaded_videos: list[str] = []

    def _fake_downloader(
        video_id: str,
        staging_dir: Path,
        on_progress: ProgressCallback | None,
        cancel_event: threading.Event | None,
    ) -> Path:
        if cancel_event and cancel_event.is_set():
            raise RuntimeError("Cancelled")
        downloaded_videos.append(video_id)
        if on_progress:
            on_progress(1.0, 512000.0)
        out = staging_dir / f"{video_id}.wav"
        out.write_bytes(seed_wav_bytes)
        return out

    fake_ytm = FakeYTMusicClient()
    app = create_app(
        data_dir=data_dir,
        yt_factory=lambda _p: fake_ytm,
        volumes_root=volumes_root,
        stream_downloader=_fake_downloader,
        artwork_http_get=lambda _url: default_art_bytes,
        safety_margin_bytes=0,
    )
    app.state.container.config.update({"mac_library_dir": str(mac_lib_dir)})

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        auth = await client.post(
            "/api/auth/headers",
            json={"headers_raw": SAMPLE_CHROME_CURL, "verify_remote": True},
        )
        assert auth.status_code == 200

        # Upload custom cover art for vid_omt BEFORE downloading
        art_resp = await client.post(
            "/api/artwork/upload",
            json={"data_url": _make_wide_png_data_url((240, 65, 45))},
        )
        assert art_resp.status_code == 200
        uploaded_cover_url = art_resp.json()["cover_url"]
        uploaded_cover_bytes = (await client.get(uploaded_cover_url)).content

        # 1. Edit metadata BEFORE downloading:
        # - vid_omt (an album track with album_id="MPREb_discovery"): override title, album,
        #   track_number=7, disc_number=2 (auto-bumps total_discs=2), year="1999", and custom cover,
        #   while leaving total_tracks & album_artist UNEDITED so album enrichment still fills them!
        put_omt = await client.put(
            "/api/tracks/vid_omt/metadata",
            json={
                "title": "One More Time: Café Club?",
                "artist": "Daft Punk feat. Romanthony",
                "album": "Daft Club / Remixes",
                "track_number": 7,
                "disc_number": 2,
                "year": "1999",
                "cover_url": uploaded_cover_url,
            },
        )
        assert put_omt.status_code == 200

        # - vid_single (non-album single): override title, artist (verifying album_artist folder aligns!),
        #   album, and EXPLICITLY clear track_number=None and year=None!
        put_single = await client.put(
            "/api/tracks/vid_single/metadata",
            json={
                "title": "Midnight Synthesis",
                "artist": "Kavinsky (Official)",
                "album": "OutRun Singles",
                "track_number": None,
                "year": None,
            },
        )
        assert put_single.status_code == 200

        # 2. Verify playlist API reflects overrides across playlists AND survives enrich_albums=true!
        french_detail = (await client.get("/api/playlists/PL_FRENCH?enrich_albums=true")).json()
        omt_ui = french_detail["tracks"][0]
        assert omt_ui["has_custom_metadata"] is True
        assert omt_ui["title"] == "One More Time: Café Club?"
        assert omt_ui["artist"] == "Daft Punk feat. Romanthony"
        assert omt_ui["album_artist"] == "Daft Punk"  # Preserved from Discovery album enrichment!
        assert omt_ui["album"] == "Daft Club / Remixes"
        assert omt_ui["track_number"] == 7
        assert omt_ui["total_tracks"] == 14  # Enriched from Discovery album!
        assert omt_ui["disc_number"] == 2
        assert omt_ui["total_discs"] == 2
        assert omt_ui["year"] == "1999"
        assert omt_ui["cover_url"] == uploaded_cover_url
        assert omt_ui["original_metadata"]["title"] == "One More Time"
        assert omt_ui["original_metadata"]["album"] == "Discovery"
        assert omt_ui["original_metadata"]["year"] == "2001"

        chill_detail = (await client.get("/api/playlists/PL_CHILL")).json()
        # Shared vid_omt in PL_CHILL also reflects the saved override!
        assert chill_detail["tracks"][0]["title"] == "One More Time: Café Club?"
        single_ui = chill_detail["tracks"][1]
        assert single_ui["has_custom_metadata"] is True
        assert single_ui["title"] == "Midnight Synthesis"
        assert single_ui["artist"] == "Kavinsky (Official)"
        assert single_ui["album_artist"] == "Kavinsky (Official)"
        assert single_ui["album"] == "OutRun Singles"
        assert single_ui["track_number"] is None
        assert single_ui["year"] is None

        # 3. Download PL_CHILL to Mac in MP3 mode -> verify paths, ID3v2.3 tags, and uploaded cover art
        dl_resp = await client.post(
            "/api/jobs/start",
            json={"mode": "download_mac", "playlist_ids": ["PL_CHILL"]},
        )
        assert dl_resp.status_code == 200
        dl_job_id = dl_resp.json()["job"]["job_id"]
        app.state.container.runner.wait_for_active_job(timeout=15.0)
        assert (await client.get(f"/api/jobs/{dl_job_id}")).json()["job"]["status"] == "completed"

        mac_omt_mp3 = (
            mac_lib_dir
            / "Daft Punk"
            / "Daft Club - Remixes"
            / "2-07 - One More Time - Café Club.mp3"
        )
        mac_single_mp3 = (
            mac_lib_dir
            / "Kavinsky (Official)"
            / "OutRun Singles"
            / "Midnight Synthesis.mp3"  # track_number=None -> NO "02 - " prefix!
        )
        assert mac_omt_mp3.is_file()
        assert mac_single_mp3.is_file()

        id3_omt = ID3(str(mac_omt_mp3), translate=False)
        assert str(id3_omt["TIT2"]) == "One More Time: Café Club?"
        assert str(id3_omt["TPE1"]) == "Daft Punk feat. Romanthony"
        assert str(id3_omt["TPE2"]) == "Daft Punk"
        assert str(id3_omt["TALB"]) == "Daft Club / Remixes"
        assert str(id3_omt["TRCK"]) == "7/14"
        assert str(id3_omt["TPOS"]) == "2/2"
        assert str(id3_omt["TYER"]) == "1999"
        assert id3_omt.getall("APIC")[0].data == uploaded_cover_bytes

        id3_single = ID3(str(mac_single_mp3), translate=False)
        assert str(id3_single["TIT2"]) == "Midnight Synthesis"
        assert str(id3_single["TPE1"]) == "Kavinsky (Official)"
        assert str(id3_single["TPE2"]) == "Kavinsky (Official)"
        assert str(id3_single["TALB"]) == "OutRun Singles"
        assert "TRCK" not in id3_single
        assert "TYER" not in id3_single

        # 4. Switch to M4A and sync PL_CHILL to Rockbox iPod -> verify MP4 atoms, paths, and .m3u8
        await client.post("/api/settings", json={"audio_format": "m4a"})
        downloaded_videos.clear()

        sync1 = await client.post(
            "/api/jobs/start",
            json={"mode": "sync_ipod", "playlist_ids": ["PL_CHILL"]},
        )
        assert sync1.status_code == 200
        app.state.container.runner.wait_for_active_job(timeout=20.0)
        assert (
            await client.get(f"/api/jobs/{sync1.json()['job']['job_id']}")
        ).json()["job"]["status"] == "completed"

        ipod_omt_m4a = (
            ipod_mount
            / "Music"
            / "Daft Punk"
            / "Daft Club - Remixes"
            / "2-07 - One More Time - Café Club.m4a"
        )
        ipod_single_m4a = (
            ipod_mount
            / "Music"
            / "Kavinsky (Official)"
            / "OutRun Singles"
            / "Midnight Synthesis.m4a"
        )
        assert ipod_omt_m4a.is_file()
        assert ipod_single_m4a.is_file()
        assert (ipod_omt_m4a.parent / "cover.jpg").read_bytes() == uploaded_cover_bytes

        mp4_omt = MP4(str(ipod_omt_m4a)).tags
        assert mp4_omt is not None
        assert mp4_omt["\xa9nam"] == ["One More Time: Café Club?"]
        assert mp4_omt["\xa9ART"] == ["Daft Punk feat. Romanthony"]
        assert mp4_omt["aART"] == ["Daft Punk"]
        assert mp4_omt["\xa9alb"] == ["Daft Club / Remixes"]
        assert mp4_omt["trkn"] == [(7, 14)]
        assert mp4_omt["disk"] == [(2, 2)]
        assert mp4_omt["\xa9day"] == ["1999"]
        assert bytes(mp4_omt["covr"][0]) == uploaded_cover_bytes

        mp4_single = MP4(str(ipod_single_m4a)).tags
        assert mp4_single is not None
        assert mp4_single["\xa9nam"] == ["Midnight Synthesis"]
        assert "trkn" not in mp4_single
        assert "\xa9day" not in mp4_single

        m3u_path = ipod_mount / "Playlists" / "Night Drive.m3u8"
        m3u_text = m3u_path.read_text(encoding="utf-8")
        assert "#EXTINF:320,Daft Punk feat. Romanthony - One More Time: Café Club?" in m3u_text
        assert (
            "/Music/Daft Punk/Daft Club - Remixes/2-07 - One More Time - Café Club.m4a"
            in m3u_text
        )
        assert "#EXTINF:215,Kavinsky (Official) - Midnight Synthesis" in m3u_text
        assert "/Music/Kavinsky (Official)/OutRun Singles/Midnight Synthesis.m4a" in m3u_text

        # 5. Post-download edit & re-sync:
        #    (a) Change ONLY year "1999" -> "2004" on vid_omt (same path & same byte size!)
        #    (b) Rename vid_single artist/title/track_number -> moves path & cleans up stale files!
        downloaded_videos.clear()
        await client.patch("/api/tracks/vid_omt/metadata", json={"year": "2004"})
        await client.put(
            "/api/tracks/vid_single/metadata",
            json={
                "title": "Nightcall (Intro)",
                "artist": "Kavinsky",
                "album": "OutRun",
                "track_number": 1,
                "year": "2013",
            },
        )

        sync2 = await client.post(
            "/api/jobs/start",
            json={"mode": "sync_ipod", "playlist_ids": ["PL_CHILL"]},
        )
        assert sync2.status_code == 200
        app.state.container.runner.wait_for_active_job(timeout=20.0)
        assert (
            await client.get(f"/api/jobs/{sync2.json()['job']['job_id']}")
        ).json()["job"]["status"] == "completed"

        # Re-tagging reused cached local audio — zero new YouTube downloads!
        assert downloaded_videos == []

        # vid_omt on iPod AND sibling cached MP3 on Mac updated to year "2004"!
        assert MP4(str(ipod_omt_m4a)).tags["\xa9day"] == ["2004"]
        assert str(ID3(str(mac_omt_mp3), translate=False)["TYER"]) == "2004"

        # vid_single moved to new path (including sibling MP3 on Mac) and stale folders tidied up!
        new_ipod_single = ipod_mount / "Music" / "Kavinsky" / "OutRun" / "01 - Nightcall (Intro).m4a"
        new_mac_single_mp3 = mac_lib_dir / "Kavinsky" / "OutRun" / "01 - Nightcall (Intro).mp3"
        assert new_ipod_single.is_file()
        assert new_mac_single_mp3.is_file()
        assert not ipod_single_m4a.exists()
        assert not (mac_lib_dir / "Kavinsky (Official)").exists()
        new_mp4_single = MP4(str(new_ipod_single)).tags
        assert new_mp4_single["\xa9nam"] == ["Nightcall (Intro)"]
        assert new_mp4_single["trkn"] == [(1, 0)]
        assert new_mp4_single["\xa9day"] == ["2013"]
        new_id3_single = ID3(str(new_mac_single_mp3), translate=False)
        assert str(new_id3_single["TIT2"]) == "Nightcall (Intro)"
        assert str(new_id3_single["TYER"]) == "2013"

        m3u_text_after = m3u_path.read_text(encoding="utf-8")
        assert "/Music/Kavinsky/OutRun/01 - Nightcall (Intro).m4a" in m3u_text_after
        assert "OutRun Singles" not in m3u_text_after

        # 6. Resetting metadata restores original YouTube Music values in playlist detail
        del_resp = await client.delete("/api/tracks/vid_omt/metadata")
        assert del_resp.status_code == 200
        assert del_resp.json()["has_custom_metadata"] is False
        reset_detail = (await client.get("/api/playlists/PL_FRENCH")).json()
        reset_omt = reset_detail["tracks"][0]
        assert reset_omt["has_custom_metadata"] is False
        assert reset_omt["title"] == "One More Time"
        assert reset_omt["album"] == "Discovery"
        assert reset_omt["year"] == "2001"

        del_single = await client.delete("/api/tracks/vid_single/metadata")
        assert del_single.status_code == 200
        reset_chill = (await client.get("/api/playlists/PL_CHILL")).json()
        reset_single = reset_chill["tracks"][1]
        assert reset_single["has_custom_metadata"] is False
        assert reset_single["year"] is None
        assert reset_single["original_metadata"]["year"] is None


@pytest.mark.asyncio
async def test_case_only_rename_offline_mac_edit_then_ipod_sync_and_disc_clear(
    tmp_path: Path,
) -> None:
    """Verify case-only renames on case-insensitive APFS/FAT32, offline Mac edit -> later iPod sync,
    explicit disc_number=None tag omission, and mid-job/snapshot reset durability.
    """
    data_dir = tmp_path / "dewtube_data"
    mac_lib_dir = tmp_path / "MacLibrary"
    volumes_root = tmp_path / "Volumes"
    ipod_mount = volumes_root / "MY_ROCKBOX"
    (ipod_mount / ".rockbox").mkdir(parents=True)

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

    base_art = Image.new("RGB", (600, 600), (20, 120, 180))
    base_buf = io.BytesIO()
    base_art.save(base_buf, format="JPEG")
    base_art_bytes = base_buf.getvalue()

    def _fake_downloader(
        video_id: str,
        staging_dir: Path,
        on_progress: ProgressCallback | None,
        cancel_event: threading.Event | None,
    ) -> Path:
        out = staging_dir / f"{video_id}.wav"
        out.write_bytes(seed_wav_bytes)
        return out

    app = create_app(
        data_dir=data_dir,
        yt_factory=lambda _p: FakeYTMusicClient(),
        volumes_root=volumes_root,
        stream_downloader=_fake_downloader,
        artwork_http_get=lambda _url: base_art_bytes,
        safety_margin_bytes=0,
    )
    app.state.container.config.update(
        {"mac_library_dir": str(mac_lib_dir), "audio_format": "mp3"}
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        await client.post(
            "/api/auth/headers",
            json={"headers_raw": SAMPLE_CHROME_CURL, "verify_remote": True},
        )

        # 1. Start with lowercase artist/album/title and sync to both Mac + iPod
        r_init = await client.put(
            "/api/tracks/vid_single/metadata",
            json={
                "title": "nightcall (intro)",
                "artist": "kavinsky",
                "album": "outrun",
                "track_number": 1,
                "year": "2013",
            },
        )
        assert r_init.status_code == 200

        s1 = await client.post(
            "/api/jobs/start",
            json={"mode": "sync_ipod", "playlist_ids": ["PL_CHILL"], "video_ids": ["vid_single"]},
        )
        assert s1.status_code == 200
        app.state.container.runner.wait_for_active_job(timeout=15.0)
        assert (await client.get(f"/api/jobs/{s1.json()['job']['job_id']}")).json()["job"]["status"] == "completed"

        # Snapshot pre-reset track dict (with custom artist & metadata_overrides) for reset durability check
        snap_before_reset = (await client.get("/api/playlists/PL_CHILL")).json()["tracks"][1]
        assert snap_before_reset["primary_artist"] == "kavinsky"

        # 2. Case-only rename + disc_number=None + year="2015" + new uploaded cover via OFFLINE download_mac FIRST!
        up2 = await client.post(
            "/api/artwork/upload",
            json={"data_url": _make_wide_png_data_url((40, 210, 95))},
        )
        assert up2.status_code == 200
        new_cover_url = up2.json()["cover_url"]
        new_cover_bytes = (await client.get(new_cover_url)).content

        r_case = await client.put(
            "/api/tracks/vid_single/metadata",
            json={
                "title": "Nightcall (Intro)",
                "artist": "Kavinsky",
                "album": "OutRun",
                "track_number": 1,
                "disc_number": None,
                "total_discs": None,
                "year": "2015",
                "cover_url": new_cover_url,
            },
        )
        assert r_case.status_code == 200

        dl_mac = await client.post(
            "/api/jobs/start",
            json={"mode": "download_mac", "playlist_ids": ["PL_CHILL"], "video_ids": ["vid_single"]},
        )
        assert dl_mac.status_code == 200
        app.state.container.runner.wait_for_active_job(timeout=15.0)
        dl_job = (await client.get(f"/api/jobs/{dl_mac.json()['job']['job_id']}")).json()["job"]
        assert dl_job["status"] == "completed", f"Case-only download_mac failed: {dl_job}"

        mac_track = mac_lib_dir / "Kavinsky" / "OutRun" / "01 - Nightcall (Intro).mp3"
        assert mac_track.is_file()
        assert "Kavinsky" in [p.name for p in mac_lib_dir.iterdir()]
        assert "OutRun" in [p.name for p in (mac_lib_dir / "Kavinsky").iterdir()]
        assert "01 - Nightcall (Intro).mp3" in [
            p.name for p in (mac_lib_dir / "Kavinsky" / "OutRun").iterdir()
        ]
        mac_id3 = ID3(str(mac_track), translate=False)
        assert str(mac_id3["TIT2"]) == "Nightcall (Intro)"
        assert str(mac_id3["TYER"]) == "2015"
        assert "TPOS" not in mac_id3  # Explicitly cleared disc_number omits TPOS!

        # 3. Now run sync_ipod AFTER offline download_mac -> iPod copy (even if same size / case-only path)
        #    MUST be recognized as DewTube-owned, overwritten with year="2015", no TPOS, new cover.jpg, and exact casing!
        s2 = await client.post(
            "/api/jobs/start",
            json={"mode": "sync_ipod", "playlist_ids": ["PL_CHILL"], "video_ids": ["vid_single"]},
        )
        assert s2.status_code == 200
        app.state.container.runner.wait_for_active_job(timeout=15.0)
        s2_job = (await client.get(f"/api/jobs/{s2.json()['job']['job_id']}")).json()["job"]
        assert s2_job["status"] == "completed"

        ipod_track = ipod_mount / "Music" / "Kavinsky" / "OutRun" / "01 - Nightcall (Intro).mp3"
        assert ipod_track.is_file()
        assert "01 - Nightcall (Intro).mp3" in [
            p.name for p in (ipod_mount / "Music" / "Kavinsky" / "OutRun").iterdir()
        ]
        ipod_id3 = ID3(str(ipod_track), translate=False)
        assert str(ipod_id3["TIT2"]) == "Nightcall (Intro)"
        assert str(ipod_id3["TYER"]) == "2015"
        assert "TPOS" not in ipod_id3
        assert ipod_id3.getall("APIC")[0].data == new_cover_bytes
        assert (ipod_track.parent / "cover.jpg").read_bytes() == new_cover_bytes

        # 4. API-only total_tracks override smaller than playlist_index clears synthetic track_number
        await client.put("/api/tracks/vid_single/metadata", json={"total_tracks": 1})
        single_after_tt = (await client.get("/api/playlists/PL_CHILL")).json()["tracks"][1]
        assert single_after_tt["total_tracks"] == 1
        assert single_after_tt["track_number"] is None

        # 5. Delete override -> enrich_track_metadata on pre-reset snapshot MUST NOT resurrect deleted override,
        #    and re-syncing relocates Mac & iPod files back to canonical YouTube Music metadata!
        await client.delete("/api/tracks/vid_single/metadata")
        re_enriched = app.state.container.ytmusic.enrich_track_metadata(snap_before_reset)
        assert re_enriched["has_custom_metadata"] is False
        assert re_enriched["artist"] == "Kavinsky"
        assert re_enriched["primary_artist"] == "Kavinsky"
        assert re_enriched["title"] == "Midnight Synthesis (Live)"

        s3 = await client.post(
            "/api/jobs/start",
            json={"mode": "sync_ipod", "playlist_ids": ["PL_CHILL"], "video_ids": ["vid_single"]},
        )
        assert s3.status_code == 200
        app.state.container.runner.wait_for_active_job(timeout=15.0)
        assert (await client.get(f"/api/jobs/{s3.json()['job']['job_id']}")).json()["job"]["status"] == "completed"

        restored_ipod = ipod_mount / "Music" / "Kavinsky" / "Night Drive" / "02 - Midnight Synthesis (Live).mp3"
        restored_mac = mac_lib_dir / "Kavinsky" / "Night Drive" / "02 - Midnight Synthesis (Live).mp3"
        assert restored_ipod.is_file()
        assert restored_mac.is_file()
        assert not ipod_track.exists()
        assert not mac_track.exists()
        restored_id3 = ID3(str(restored_ipod), translate=False)
        assert str(restored_id3["TIT2"]) == "Midnight Synthesis (Live)"
        assert str(restored_id3["TPOS"]) == "1/1"


def test_frontend_metadata_editor_dom_workflow_in_deno_v8(tmp_path: Path) -> None:
    project_root = Path(__file__).resolve().parent.parent
    deno_bin = find_deno_binary()
    assert deno_bin is not None, "Bundled Deno binary expected in .venv"

    harness_path = tmp_path / "verify_metadata_editor.mjs"
    harness_code = r"""
import fs from "node:fs";

const htmlText = fs.readFileSync(Deno.args[0], "utf8");
const appJsText = fs.readFileSync(Deno.args[1], "utf8");

class ClassList {
  constructor(el) { this.el = el; this.set = new Set(); }
  _syncFromAttr(str) { this.set = new Set((str || "").split(/\s+/).filter(Boolean)); }
  add(...names) { for (const n of names) if (n) this.set.add(n); }
  remove(...names) { for (const n of names) this.set.delete(n); }
  contains(n) { return this.set.has(n); }
  toggle(n, force) {
    const should = force === undefined ? !this.set.has(n) : Boolean(force);
    if (should) this.set.add(n); else this.set.delete(n);
    return should;
  }
  toString() { return Array.from(this.set).join(" "); }
}

class FakeElement {
  constructor(tagName, id = "") {
    this.tagName = tagName.toUpperCase();
    this.id = id;
    this.type = "";
    this.classList = new ClassList(this);
    this.dataset = {};
    this.style = {
      props: {},
      setProperty(k, v) { this.props[k] = String(v); },
      getPropertyValue(k) { return this.props[k] || ""; },
    };
    this.attributes = new Map();
    if (id) this.attributes.set("id", id);
    this.children = [];
    this.parentElement = null;
    this.listeners = new Map();
    this._textContent = "";
    this.value = "";
    this.checked = false;
    this.indeterminate = false;
    this.disabled = false;
    this.title = "";
    this.paused = true;
    this.currentTime = 0;
    this.duration = NaN;
    this.readyState = 0;
    this.volume = 1;
    this.muted = false;
  }
  get className() { return this.classList.toString(); }
  set className(v) { this.classList._syncFromAttr(v); }
  get textContent() {
    if (this.children.length === 0) return this._textContent;
    return this._textContent + this.children.map((c) => c.textContent).join("");
  }
  set textContent(v) {
    this._textContent = String(v ?? "");
    this.children = [];
  }
  get src() { return this.attributes.get("src") || ""; }
  set src(v) { this.attributes.set("src", String(v)); }
  setAttribute(k, v) {
    this.attributes.set(k, String(v));
    if (k === "id") { this.id = String(v); idRegistry.set(this.id, this); }
    if (k === "class") this.className = String(v);
  }
  getAttribute(k) { return this.attributes.has(k) ? this.attributes.get(k) : null; }
  removeAttribute(k) { this.attributes.delete(k); }
  appendChild(child) {
    child.parentElement = this;
    this.children.push(child);
    if (child.id) idRegistry.set(child.id, child);
    return child;
  }
  remove() {
    if (!this.parentElement) return;
    this.parentElement.children = this.parentElement.children.filter((c) => c !== this);
    this.parentElement = null;
  }
  focus() { globalThis.document.activeElement = this; }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  dispatchEvent(ev) {
    ev.target = ev.target || this;
    ev.currentTarget = this;
    let stopped = false;
    ev.stopPropagation = () => { stopped = true; };
    ev.preventDefault = () => { ev.defaultPrevented = true; };
    const fns = this.listeners.get(ev.type) || [];
    for (const fn of fns) fn(ev);
    if (!stopped && ev.bubbles !== false && this.parentElement) {
      this.parentElement.dispatchEvent(ev);
    }
  }
  click() {
    if (this.disabled) return;
    if (this.tagName === "INPUT" && this.type === "checkbox") {
      this.checked = !this.checked;
      this.dispatchEvent({ type: "click", bubbles: true });
      this.dispatchEvent({ type: "change", bubbles: true });
      return;
    }
    this.dispatchEvent({ type: "click", bubbles: true });
  }
  closest(selector) {
    const parts = selector.split(",").map((s) => s.trim());
    let cur = this;
    while (cur) {
      for (const p of parts) if (matchesSimple(cur, p)) return cur;
      cur = cur.parentElement;
    }
    return null;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  querySelectorAll(selector) {
    const results = [];
    const walk = (node) => {
      for (const ch of node.children) {
        if (matchesChain(ch, selector)) results.push(ch);
        walk(ch);
      }
    };
    walk(this);
    return results;
  }
  getBoundingClientRect() { return { left: 0, top: 0, width: 100, height: 40 }; }
  load() { this.paused = true; }
  play() { this.paused = false; return Promise.resolve(); }
  pause() { this.paused = true; }
}

function matchesSimple(el, sel) {
  if (!el || !sel) return false;
  if (sel.startsWith("#")) return el.id === sel.slice(1);
  if (sel.startsWith(".")) return el.classList.contains(sel.slice(1));
  if (sel === "input[type='checkbox']") return el.tagName === "INPUT" && el.type === "checkbox";
  return el.tagName === sel.toUpperCase();
}

function matchesChain(el, selector) {
  const tokens = selector.trim().split(/\s+/);
  if (!matchesSimple(el, tokens[tokens.length - 1])) return false;
  let cur = el.parentElement;
  for (let i = tokens.length - 2; i >= 0; i--) {
    while (cur && !matchesSimple(cur, tokens[i])) cur = cur.parentElement;
    if (!cur) return false;
    cur = cur.parentElement;
  }
  return true;
}

const idRegistry = new Map();
const docRoot = new FakeElement("html");
const headEl = docRoot.appendChild(new FakeElement("head"));
const bodyEl = docRoot.appendChild(new FakeElement("body"));

const tagRe = /<([a-zA-Z0-9]+)\b([^>]*)>/g;
let m;
while ((m = tagRe.exec(htmlText)) !== null) {
  const tag = m[1];
  const attrs = m[2] || "";
  const idMatch = attrs.match(/\bid="([^"]+)"/);
  const clsMatch = attrs.match(/\bclass="([^"]+)"/);
  if (idMatch) {
    const elem = new FakeElement(tag, idMatch[1]);
    if (clsMatch) elem.className = clsMatch[1];
    const typeMatch = attrs.match(/\btype="([^"]+)"/);
    if (typeMatch) elem.type = typeMatch[1];
    const dataFmt = attrs.match(/\bdata-format="([^"]+)"/);
    if (dataFmt) elem.dataset.format = dataFmt[1];
    const dataSt = attrs.match(/\bdata-storage="([^"]+)"/);
    if (dataSt) elem.dataset.storage = dataSt[1];
    if (elem.id === "miniPlayPauseBtn") {
      const p = new FakeElement("svg"); p.className = "mini-icon-play"; elem.appendChild(p);
      const pa = new FakeElement("svg"); pa.className = "mini-icon-pause hidden"; elem.appendChild(pa);
      const sp = new FakeElement("span"); sp.className = "mini-spinner hidden"; elem.appendChild(sp);
    }
    if (elem.id === "miniMuteBtn") {
      const v = new FakeElement("svg"); v.className = "mini-icon-vol"; elem.appendChild(v);
      const mu = new FakeElement("svg"); mu.className = "mini-icon-muted hidden"; elem.appendChild(mu);
    }
    bodyEl.appendChild(elem);
    idRegistry.set(elem.id, elem);
  }
}

const savedOverridesByVid = new Map();
const apiCalls = [];

const playlistTracks = [
  {
    video_id: "vid_dirty",
    is_available: true,
    playlist_index: 1,
    title: "Sơn Tùng M-TP - Chạy Ngay Đi (Official Music Video) [4K]",
    artist: "M-TP Official",
    primary_artist: "M-TP Official",
    album_artist: "M-TP Official",
    album: "V-Pop Hits",
    track_number: 1,
    total_tracks: null,
    disc_number: 1,
    total_discs: 1,
    year: null,
    duration_seconds: 248,
    cover_url: "https://img.test/raw_yt.jpg",
    has_custom_metadata: false,
    metadata_overrides: {},
    original_metadata: {
      title: "Sơn Tùng M-TP - Chạy Ngay Đi (Official Music Video) [4K]",
      artist: "M-TP Official",
      album_artist: "M-TP Official",
      album: "V-Pop Hits",
      track_number: 1,
      total_tracks: 2,
      disc_number: 1,
      total_discs: 1,
      year: null,
      cover_url: "https://img.test/raw_yt.jpg",
    },
  },
  {
    video_id: "",
    is_available: false,
    playlist_index: 2,
    title: "Unavailable Song",
    artist: "Ghost",
    album: "None",
    duration_seconds: 0,
  },
];

globalThis.Element = FakeElement;
globalThis.EventSource = class { addEventListener() {} close() {} };
globalThis.requestAnimationFrame = (fn) => setTimeout(fn, 0);
globalThis.setInterval = () => 1;
globalThis.clearInterval = () => {};

const docListeners = new Map();
globalThis.document = {
  head: headEl,
  body: bodyEl,
  activeElement: bodyEl,
  getElementById: (id) => idRegistry.get(id) || null,
  createElement: (tag) => new FakeElement(tag),
  createElementNS: (_ns, tag) => new FakeElement(tag),
  querySelector: (sel) => bodyEl.querySelector(sel),
  querySelectorAll: (sel) => bodyEl.querySelectorAll(sel),
  addEventListener: (t, fn) => {
    if (!docListeners.has(t)) docListeners.set(t, []);
    docListeners.get(t).push(fn);
  },
  dispatchEvent: (ev) => {
    for (const fn of docListeners.get(ev.type) || []) fn(ev);
  },
};

globalThis.window = {
  location: { origin: "http://127.0.0.1:8765" },
  localStorage: { getItem: () => null, setItem: () => {} },
  addEventListener: () => {},
};

globalThis.fetch = async (url, opts = {}) => {
  const path = String(url).split("?")[0];
  const method = (opts.method || "GET").toUpperCase();
  apiCalls.push({ method, path, body: opts.body ? JSON.parse(opts.body) : null });

  if (path === "/api/status") {
    return {
      ok: true,
      status: 200,
      headers: { get: () => null },
      json: async () => ({
        authenticated: true,
        account: { name: "Dew User" },
        ffmpeg_ready: true,
        deno_ready: true,
        ipod: { connected: false, message: "Offline" },
        settings: { audio_format: "mp3", mp3_quality: "v0", storage_mode: "keep_mac_copy", thumbnail_crop_mode: "center_crop", mac_library_dir: "/tmp" },
        active_job_id: null,
        latest_job: null,
      }),
    };
  }
  if (path === "/api/playlists") {
    return {
      ok: true,
      status: 200,
      headers: { get: () => null },
      json: async () => ({
        playlists: [{ id: "PL_VPOP", title: "V-Pop Hits", count: 2, is_liked_music: false }],
      }),
    };
  }
  if (path === "/api/playlists/PL_VPOP") {
    return {
      ok: true,
      status: 200,
      headers: { get: () => null },
      json: async () => ({
        id: "PL_VPOP",
        title: "V-Pop Hits",
        track_count: 2,
        thumbnail: "https://img.test/pl.jpg",
        tracks: playlistTracks,
      }),
    };
  }
  if (path === "/api/artwork/upload" && method === "POST") {
    const body = JSON.parse(opts.body);
    if (!body.data_url || !body.data_url.startsWith("data:image/")) {
      return { ok: false, status: 400, headers: { get: () => null }, json: async () => ({ detail: "Bad image" }) };
    }
    return {
      ok: true,
      status: 200,
      headers: { get: () => null },
      json: async () => ({
        cover_url: "/api/artwork/" + "b".repeat(64) + ".jpg",
        sha256: "b".repeat(64),
      }),
    };
  }
  if (path === "/api/tracks/vid_dirty/metadata") {
    if (method === "PUT") {
      const payload = JSON.parse(opts.body);
      savedOverridesByVid.set("vid_dirty", payload);
      return {
        ok: true,
        status: 200,
        headers: { get: () => null },
        json: async () => ({
          video_id: "vid_dirty",
          has_custom_metadata: Object.keys(payload).length > 0,
          overrides: payload,
        }),
      };
    }
    if (method === "DELETE") {
      savedOverridesByVid.delete("vid_dirty");
      return {
        ok: true,
        status: 200,
        headers: { get: () => null },
        json: async () => ({
          video_id: "vid_dirty",
          has_custom_metadata: false,
          overrides: {},
        }),
      };
    }
  }
  throw new Error("Unhandled fetch: " + method + " " + url);
};

(0, eval)(appJsText);
for (const fn of docListeners.get("DOMContentLoaded") || []) {
  await fn();
}

const assert = (cond, msg) => {
  if (!cond) throw new Error("ASSERTION FAILED: " + msg);
};

// Open playlist
idRegistry.get("playlistList").children[0].click();
await new Promise((r) => setTimeout(r, 20));

let rows = idRegistry.get("trackTableBody").children;
assert(rows.length === 2, "Expected 2 rows rendered");
const editBtnRow0 = rows[0].querySelector(".track-edit-btn");
const editBtnRow1 = rows[1].querySelector(".track-edit-btn");
assert(editBtnRow0 !== null, "Available track has .track-edit-btn");
assert(editBtnRow1 === null, "Unavailable track has NO .track-edit-btn");

// Start Mini Player via thumbnail hover play button first so we verify simultaneous Mini Player + Edit Modal!
const playBtn0 = rows[0].querySelector(".track-art-play-btn");
playBtn0.click();
await new Promise((r) => setTimeout(r, 10));
assert(!idRegistry.get("miniPlayer").classList.contains("hidden"), "Mini player is open");

// 1. Click row Edit Metadata button -> opens modal WITHOUT selecting row or closing mini player
editBtnRow0.click();
assert(!rows[0].classList.contains("selected-row"), "Clicking Edit button must NOT select row");
assert(!idRegistry.get("metadataModal").classList.contains("hidden"), "Metadata modal opened");
assert(!idRegistry.get("metaSplitArtistTitleBtn").classList.contains("hidden"), "Split Artist - Title helper visible when title contains ' - '");

// 2. Click "Split Artist - Title" -> splits artist & strips (Official Music Video) [4K], auto-syncs Album Artist, updates live Path preview!
idRegistry.get("metaSplitArtistTitleBtn").click();
assert(idRegistry.get("metaArtistInput").value === "Sơn Tùng M-TP", "Artist extracted cleanly");
assert(idRegistry.get("metaAlbumArtistInput").value === "Sơn Tùng M-TP", "Album Artist auto-synced with Artist");
assert(idRegistry.get("metaTitleInput").value === "Chạy Ngay Đi", "Title stripped of MV/4K tags");
assert(
  idRegistry.get("metaPathPreview").textContent === "/Music/Sơn Tùng M-TP/V-Pop Hits/01 - Chạy Ngay Đi.mp3",
  "Live path preview updated: " + idRegistry.get("metaPathPreview").textContent
);

// 3. Test multi-disc & year inputs updating live path preview
const setInput = (id, val) => {
  const inp = idRegistry.get(id);
  inp.value = val;
  inp.dispatchEvent({ type: "input", bubbles: true });
};
setInput("metaAlbumInput", "Chạy Ngay Đi: Single?");
setInput("metaDiscNumberInput", "2");
setInput("metaTrackNumberInput", "5");
setInput("metaYearInput", "2018");
assert(
  idRegistry.get("metaPathPreview").textContent === "/Music/Sơn Tùng M-TP/Chạy Ngay Đi - Single/2-05 - Chạy Ngay Đi.mp3",
  "Multi-disc + sanitized FAT32 live path preview accurate: " + idRegistry.get("metaPathPreview").textContent
);

// 4. Test client-side validation blocks unsafe cover_url before hitting network
setInput("metaCoverUrlInput", "javascript:alert(1)");
idRegistry.get("metadataForm").dispatchEvent({ type: "submit", bubbles: true });
assert(!idRegistry.get("metaErrorBox").classList.contains("hidden"), "Error box displayed for unsafe cover URL");
assert(savedOverridesByVid.size === 0, "Unsafe payload blocked before API PUT");

// Fix cover_url and submit valid metadata
setInput("metaCoverUrlInput", "https://img.test/chay_ngay_di_500.jpg");
idRegistry.get("metadataForm").dispatchEvent({ type: "submit", bubbles: true });
await new Promise((r) => setTimeout(r, 25));

assert(idRegistry.get("metadataModal").classList.contains("hidden"), "Modal closed after successful save");
assert(savedOverridesByVid.has("vid_dirty"), "PUT /api/tracks/vid_dirty/metadata called");

// 5. Verify BOTH playlist table row AND open Mini Player updated immediately!
rows = idRegistry.get("trackTableBody").children;
assert(rows[0].querySelector(".track-title-primary").textContent === "Chạy Ngay Đi", "Table row title updated");
assert(rows[0].querySelector(".track-artist-sub").textContent === "Sơn Tùng M-TP", "Table row artist updated");
assert(rows[0].querySelector(".col-album").textContent === "Chạy Ngay Đi: Single?", "Table row album updated");
assert(rows[0].querySelector(".col-year").textContent === "2018", "Table row year updated");
assert(rows[0].querySelector(".col-num").textContent === "5", "Table row track # updated");
assert(rows[0].querySelector(".pill-edited") !== null, "Table row displays Edited pill");
assert(rows[0].querySelector(".track-edit-btn").classList.contains("is-edited"), "Row edit button highlighted .is-edited");

assert(idRegistry.get("miniPlayerTitle").textContent === "Chạy Ngay Đi", "Mini player title updated live");
assert(idRegistry.get("miniPlayerSub").textContent.includes("Sơn Tùng M-TP"), "Mini player artist/album updated live");
assert(idRegistry.get("miniEditMetaBtn").classList.contains("is-edited"), "Mini player edit button highlighted .is-edited");

// 6. Open modal from Mini Player edit button -> test re-editing Disc # (2 -> 3 auto-bumps Total Discs to 3!) + FileReader cover upload + Escape key!
idRegistry.get("miniEditMetaBtn").click();
assert(!idRegistry.get("metadataModal").classList.contains("hidden"), "Modal opened from Mini Player edit button");
setInput("metaDiscNumberInput", "3");
assert(
  idRegistry.get("metaPathPreview").textContent === "/Music/Sơn Tùng M-TP/Chạy Ngay Đi - Single/3-05 - Chạy Ngay Đi.mp3",
  "Re-opened modal auto-bumped multi-disc path preview to disc 3: " + idRegistry.get("metaPathPreview").textContent
);

// Simulate FileReader cover art upload via #metaCoverFileInput
const coverInput = idRegistry.get("metaCoverFileInput");
coverInput.files = [new Blob([new Uint8Array([137, 80, 78, 71])], { type: "image/png" })];
coverInput.dispatchEvent({ type: "change", bubbles: true });
await new Promise((r) => setTimeout(r, 35));
assert(
  idRegistry.get("metaCoverUrlInput").value === "/api/artwork/" + "b".repeat(64) + ".jpg",
  "FileReader upload populated local /api/artwork/<sha256>.jpg URL: " + idRegistry.get("metaCoverUrlInput").value
);
assert(
  idRegistry.get("metaCoverPreview").src === "/api/artwork/" + "b".repeat(64) + ".jpg",
  "Live cover preview updated to uploaded artwork"
);

idRegistry.get("metadataForm").dispatchEvent({ type: "submit", bubbles: true });
await new Promise((r) => setTimeout(r, 25));
assert(idRegistry.get("metadataModal").classList.contains("hidden"), "Re-edited multi-disc + uploaded cover saved cleanly");
assert(savedOverridesByVid.get("vid_dirty").disc_number === 3, "Saved disc_number=3");
assert(savedOverridesByVid.get("vid_dirty").total_discs === 3, "Auto-bumped total_discs=3 on re-edit");

idRegistry.get("miniEditMetaBtn").click();
document.dispatchEvent({ type: "keydown", key: "Escape", code: "Escape", preventDefault() {} });
assert(idRegistry.get("metadataModal").classList.contains("hidden"), "Escape closed metadata modal");
assert(!idRegistry.get("miniPlayer").classList.contains("hidden"), "Escape did NOT close Mini Player while modal was open");

// 7. Re-open modal and click "Reset to Original" -> calls DELETE and restores YouTube Music defaults!
idRegistry.get("miniEditMetaBtn").click();
assert(!idRegistry.get("resetMetadataBtn").classList.contains("hidden"), "Reset button visible for edited track");
idRegistry.get("resetMetadataBtn").click();
await new Promise((r) => setTimeout(r, 25));

assert(!savedOverridesByVid.has("vid_dirty"), "DELETE /api/tracks/vid_dirty/metadata cleared override");
rows = idRegistry.get("trackTableBody").children;
assert(rows[0].querySelector(".pill-edited") === null, "Edited pill removed after reset");
assert(rows[0].querySelector(".track-artist-sub").textContent === "M-TP Official", "Original artist restored in table");
assert(idRegistry.get("miniPlayerTitle").textContent.includes("Official Music Video"), "Original title restored in Mini Player");

console.log("ALL_DENO_METADATA_EDITOR_CHECKS_PASSED");
"""
    harness_path.write_text(harness_code, encoding="utf-8")
    proc = subprocess.run(
        [
            deno_bin,
            "run",
            "--allow-read",
            str(harness_path),
            str(project_root / "dewtube" / "static" / "index.html"),
            str(project_root / "dewtube" / "static" / "app.js"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (
        proc.returncode == 0
    ), f"Deno metadata editor test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "ALL_DENO_METADATA_EDITOR_CHECKS_PASSED" in proc.stdout
