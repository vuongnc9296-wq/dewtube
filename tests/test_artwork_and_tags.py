"""Tests for 500x500 Baseline JPEG cover art normalization, FFmpeg transcoding, and tagging."""

from __future__ import annotations

import io
import subprocess
from pathlib import Path

import pytest
from mutagen.id3 import ID3
from mutagen.mp4 import MP4, MP4Cover
from PIL import Image

from dewtube.artwork_and_tags import (
    TARGET_COVER_SIZE,
    fetch_and_cache_cover_art,
    generate_placeholder_cover,
    inspect_jpeg_sof_markers,
    is_baseline_jpeg,
    normalize_cover_art_bytes,
    tag_audio_file,
)
from dewtube.config import find_ffmpeg_binary
from dewtube.downloader import transcode_for_rockbox


def _make_progressive_jpeg_bytes(width: int = 800, height: int = 800) -> bytes:
    img = Image.new("RGB", (width, height), (180, 45, 90))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", progressive=True, quality=85)
    raw = buf.getvalue()
    info = inspect_jpeg_sof_markers(raw)
    assert info["has_sof2_progressive"] is True
    return raw


def _make_rgba_png_bytes(width: int = 640, height: int = 640) -> bytes:
    img = Image.new("RGBA", (width, height), (40, 190, 240, 128))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_16x9_webp_bytes(width: int = 1280, height: int = 720) -> bytes:
    img = Image.new("RGB", (width, height), (20, 150, 90))
    # Paint bright center square so crop/pad can be verified visually & structurally
    for x in range(440, 840):
        for y in range(160, 560):
            img.putpixel((x, y), (240, 200, 40))
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=85)
    return buf.getvalue()


@pytest.mark.parametrize("crop_mode", ["center_crop", "pad_square"])
def test_normalizes_progressive_rgba_and_16x9_webp_to_500x500_baseline_jpeg(
    crop_mode: str,
) -> None:
    fixtures = [
        _make_progressive_jpeg_bytes(900, 900),
        _make_rgba_png_bytes(640, 640),
        _make_16x9_webp_bytes(1280, 720),
    ]
    for raw in fixtures:
        out = normalize_cover_art_bytes(raw, crop_mode=crop_mode)  # type: ignore[arg-type]
        markers = inspect_jpeg_sof_markers(out)
        assert markers["has_sof0_baseline"] is True
        assert markers["has_sof2_progressive"] is False
        assert markers["width"] == TARGET_COVER_SIZE
        assert markers["height"] == TARGET_COVER_SIZE
        assert markers["components"] == 3
        assert is_baseline_jpeg(out)

        with Image.open(io.BytesIO(out)) as verify_img:
            assert verify_img.format == "JPEG"
            assert verify_img.mode == "RGB"
            assert verify_img.size == (500, 500)
            assert not verify_img.info.get("progressive")


def test_cover_art_caching_and_placeholder_fallback(tmp_path: Path) -> None:
    calls = 0
    sample_png = _make_rgba_png_bytes(300, 300)

    def _fake_http(url: str) -> bytes:
        nonlocal calls
        calls += 1
        if "broken" in url:
            raise RuntimeError("HTTP 404")
        return sample_png

    art1, sha1 = fetch_and_cache_cover_art(
        "https://lh3.googleusercontent.com/cover1=w600-h600",
        tmp_path,
        http_get=_fake_http,
    )
    art2, sha2 = fetch_and_cache_cover_art(
        "https://lh3.googleusercontent.com/cover1=w600-h600",
        tmp_path,
        http_get=_fake_http,
    )
    assert calls == 1  # Second call served from disk cache
    assert art1 is not None and art1 == art2
    assert sha1 == sha2
    assert is_baseline_jpeg(art1)

    # Broken URL falls back cleanly to 500x500 Baseline JPEG placeholder
    fallback_art, fallback_sha = fetch_and_cache_cover_art(
        "https://example.com/broken.jpg",
        tmp_path,
        http_get=_fake_http,
    )
    assert fallback_art is not None and fallback_sha is not None
    assert is_baseline_jpeg(fallback_art)
    assert is_baseline_jpeg(generate_placeholder_cover())


@pytest.fixture()
def raw_wav_fixture(tmp_path: Path) -> Path:
    ffmpeg = find_ffmpeg_binary()
    assert ffmpeg is not None, "Homebrew FFmpeg must be installed for audio tests"
    wav_path = tmp_path / "source.wav"
    subprocess.run(
        [
            ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.5",
            str(wav_path),
        ],
        check=True,
    )
    return wav_path


def test_mp3_transcode_and_id3v23_tagging_for_rockbox(
    raw_wav_fixture: Path, tmp_path: Path
) -> None:
    mp3_path = tmp_path / "01 - One More Time.mp3"
    transcode_for_rockbox(
        raw_wav_fixture, mp3_path, audio_format="mp3", mp3_quality="v0"
    )
    assert mp3_path.is_file() and mp3_path.stat().st_size > 1000

    cover_bytes = normalize_cover_art_bytes(_make_progressive_jpeg_bytes(1000, 1000))
    metadata = {
        "video_id": "FGBhQbmPwH8",
        "title": "One More Time (Café Edit)",
        "artist": "Daft Punk, Romanthony",
        "album_artist": "Daft Punk",
        "album": "Discovery",
        "track_number": 1,
        "total_tracks": 14,
        "disc_number": 1,
        "total_discs": 1,
        "year": "Released in 2001",
    }
    tag_audio_file(mp3_path, metadata, cover_bytes)

    # Verify strict on-disk ID3v2.3 frames (translate=False checks genuine TYER frame!)
    raw_id3 = ID3(str(mp3_path), translate=False)
    assert raw_id3.version == (2, 3, 0)
    assert str(raw_id3["TIT2"]) == "One More Time (Café Edit)"
    assert str(raw_id3["TPE1"]) == "Daft Punk, Romanthony"
    assert str(raw_id3["TPE2"]) == "Daft Punk"
    assert str(raw_id3["TALB"]) == "Discovery"
    assert str(raw_id3["TRCK"]) == "1/14"
    assert str(raw_id3["TPOS"]) == "1/1"
    assert str(raw_id3["TYER"]) == "2001"
    assert "TDRC" not in raw_id3  # Must be genuine v2.3 TYER on disk for Rockbox!

    comm_frames = raw_id3.getall("COMM")
    assert any("ytm_video_id:FGBhQbmPwH8" in str(c) for c in comm_frames)

    apic_frames = raw_id3.getall("APIC")
    assert len(apic_frames) == 1
    assert apic_frames[0].type == 3
    assert apic_frames[0].mime == "image/jpeg"
    assert is_baseline_jpeg(apic_frames[0].data)


def test_m4a_transcode_and_mp4_tagging_for_rockbox(
    raw_wav_fixture: Path, tmp_path: Path
) -> None:
    m4a_path = tmp_path / "02 - Aerodynamic.m4a"
    transcode_for_rockbox(raw_wav_fixture, m4a_path, audio_format="m4a")
    assert m4a_path.is_file() and m4a_path.stat().st_size > 1000

    cover_bytes = normalize_cover_art_bytes(_make_16x9_webp_bytes(1280, 720))
    metadata = {
        "video_id": "L93-7vRfxNs",
        "title": "Aerodynamic",
        "artist": "Daft Punk",
        "album_artist": "Daft Punk",
        "album": "Discovery",
        "track_number": 2,
        "total_tracks": 14,
        "disc_number": 1,
        "total_discs": 1,
        "year": "2001",
    }
    tag_audio_file(m4a_path, metadata, cover_bytes)

    mp4 = MP4(str(m4a_path))
    assert mp4.tags is not None
    assert mp4.tags["\xa9nam"] == ["Aerodynamic"]
    assert mp4.tags["\xa9ART"] == ["Daft Punk"]
    assert mp4.tags["aART"] == ["Daft Punk"]
    assert mp4.tags["\xa9alb"] == ["Discovery"]
    assert mp4.tags["trkn"] == [(2, 14)]
    assert mp4.tags["disk"] == [(1, 1)]
    assert mp4.tags["\xa9day"] == ["2001"]
    assert bytes(mp4.tags["----:com.apple.iTunes:YTM_VIDEO_ID"][0]) == b"L93-7vRfxNs"

    covers = mp4.tags["covr"]
    assert len(covers) == 1
    assert covers[0].imageformat == MP4Cover.FORMAT_JPEG
    assert is_baseline_jpeg(bytes(covers[0]))
