"""Rockbox-safe 500x500 Baseline JPEG cover art normalization and MP3/M4A tagging."""

from __future__ import annotations

import hashlib
import io
import re
import struct
from contextlib import suppress
from pathlib import Path
from typing import Any, Callable

import httpx
from mutagen import apev2
from mutagen.id3 import (
    APIC,
    COMM,
    ID3,
    ID3NoHeaderError,
    TALB,
    TDRC,
    TIT2,
    TPE1,
    TPE2,
    TPOS,
    TRCK,
    Encoding,
)
from mutagen.mp4 import MP4, MP4Cover, MP4FreeForm
from PIL import Image, ImageDraw, ImageOps

from dewtube.config import ThumbnailCropMode

TARGET_COVER_SIZE = 500
_YEAR_RE = re.compile(r"\b(19\d{2}|20\d{2})\b")
_EXACT_YEAR_RE = re.compile(r"^\d{4}$")
_LOCAL_ARTWORK_URL_RE = re.compile(r"^/api/artwork/([0-9a-f]{64})\.jpg$")


def inspect_jpeg_sof_markers(jpeg_bytes: bytes) -> dict[str, Any]:
    """Parse JPEG segment headers before SOS (0xFFDA) to verify Baseline DCT (SOF0)."""
    if len(jpeg_bytes) < 4 or jpeg_bytes[:2] != b"\xff\xd8":
        raise ValueError("Not a valid JPEG byte stream (missing SOI 0xFFD8).")

    markers: list[int] = []
    width: int | None = None
    height: int | None = None
    components: int | None = None

    i = 2
    n = len(jpeg_bytes)
    while i < n:
        # Advance to 0xFF marker prefix
        if jpeg_bytes[i] != 0xFF:
            i += 1
            continue
        while i < n and jpeg_bytes[i] == 0xFF:
            i += 1
        if i >= n:
            break
        marker = jpeg_bytes[i]
        i += 1

        if marker == 0x00:
            continue
        if marker == 0xD9:  # EOI
            markers.append(marker)
            break
        if 0xD0 <= marker <= 0xD8 or marker == 0x01:
            markers.append(marker)
            continue

        markers.append(marker)
        if marker == 0xDA:  # SOS — compressed scan data follows
            break

        if i + 2 > n:
            break
        seg_len = struct.unpack(">H", jpeg_bytes[i : i + 2])[0]
        if seg_len < 2 or i + seg_len > n:
            break

        if marker in (0xC0, 0xC1, 0xC2) and seg_len >= 8:
            # SOF header payload: [precision:1][height:2][width:2][components:1]
            payload = jpeg_bytes[i + 2 : i + seg_len]
            height, width, components = struct.unpack(">HHB", payload[1:6])

        i += seg_len

    return {
        "markers": markers,
        "has_sof0_baseline": 0xC0 in markers,
        "has_sof2_progressive": 0xC2 in markers,
        "width": width,
        "height": height,
        "components": components,
    }


def is_baseline_jpeg(jpeg_bytes: bytes, expected_size: int | None = TARGET_COVER_SIZE) -> bool:
    """Return True iff jpeg_bytes is a valid RGB Baseline DCT JPEG (SOF0, non-progressive)."""
    try:
        info = inspect_jpeg_sof_markers(jpeg_bytes)
    except ValueError:
        return False
    if not info["has_sof0_baseline"] or info["has_sof2_progressive"]:
        return False
    if info["components"] != 3:
        return False
    if expected_size is not None:
        if info["width"] != expected_size or info["height"] != expected_size:
            return False
    return True


def normalize_cover_art_bytes(
    raw_bytes: bytes,
    *,
    crop_mode: ThumbnailCropMode = "center_crop",
    target_size: int = TARGET_COVER_SIZE,
) -> bytes:
    """Convert arbitrary image bytes into a 500x500 RGB Baseline JPEG for Rockbox."""
    if not raw_bytes:
        raise ValueError("Empty image bytes cannot be normalized.")

    with Image.open(io.BytesIO(raw_bytes)) as opened:
        img = ImageOps.exif_transpose(opened)

        # Composite transparent images cleanly onto solid black RGB background
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (12, 12, 14))
            bg.paste(rgba, mask=rgba.split()[3])
            rgb = bg
        else:
            rgb = img.convert("RGB")

        w, h = rgb.size
        if w <= 0 or h <= 0:
            raise ValueError(f"Invalid image dimensions: {w}x{h}")

        if w != h:
            if crop_mode == "pad_square":
                side = max(w, h)
                square = Image.new("RGB", (side, side), (12, 12, 14))
                offset_x = (side - w) // 2
                offset_y = (side - h) // 2
                square.paste(rgb, (offset_x, offset_y))
            else:
                side = min(w, h)
                left = (w - side) // 2
                top = (h - side) // 2
                square = rgb.crop((left, top, left + side, top + side))
        else:
            square = rgb

        if square.size != (target_size, target_size):
            resized = square.resize((target_size, target_size), Image.Resampling.LANCZOS)
        else:
            resized = square

        buf = io.BytesIO()
        resized.save(
            buf,
            format="JPEG",
            quality=90,
            optimize=True,
            progressive=False,
            subsampling=0,
        )
        return buf.getvalue()


def generate_placeholder_cover(target_size: int = TARGET_COVER_SIZE) -> bytes:
    """Create a clean 500x500 Baseline JPEG placeholder cover for tracks without artwork."""
    img = Image.new("RGB", (target_size, target_size), (20, 24, 34))
    draw = ImageDraw.Draw(img)
    center = target_size // 2
    for radius, color in (
        (180, (38, 45, 62)),
        (125, (52, 62, 86)),
        (54, (224, 93, 68)),
        (18, (20, 24, 34)),
    ):
        draw.ellipse(
            (center - radius, center - radius, center + radius, center + radius),
            fill=color,
        )
    buf = io.BytesIO()
    img.save(
        buf,
        format="JPEG",
        quality=90,
        optimize=True,
        progressive=False,
        subsampling=0,
    )
    return buf.getvalue()


def fetch_and_cache_cover_art(
    cover_url: str | None,
    cache_dir: Path,
    *,
    crop_mode: ThumbnailCropMode = "center_crop",
    allow_placeholder: bool = True,
    http_get: Callable[[str], bytes] | None = None,
) -> tuple[bytes | None, str | None]:
    """Download, normalize to 500x500 Baseline JPEG, cache on disk, and return (bytes, sha256)."""
    cache_dir.mkdir(parents=True, exist_ok=True)

    if cover_url and cover_url.strip():
        url = cover_url.strip()
        local_match = _LOCAL_ARTWORK_URL_RE.match(url)
        if local_match:
            local_file = cache_dir / f"{local_match.group(1)}.jpg"
            if local_file.is_file():
                local_bytes = local_file.read_bytes()
                if is_baseline_jpeg(local_bytes):
                    art_hash = hashlib.sha256(local_bytes).hexdigest()
                    return local_bytes, art_hash
            if not allow_placeholder:
                return None, None
            url = ""

    if cover_url and cover_url.strip() and not _LOCAL_ARTWORK_URL_RE.match(cover_url.strip()):
        url = cover_url.strip()
        cache_key = hashlib.sha256(f"{url}|{crop_mode}".encode("utf-8")).hexdigest()
        cache_file = cache_dir / f"{cache_key}.jpg"
        if cache_file.is_file():
            cached_bytes = cache_file.read_bytes()
            if is_baseline_jpeg(cached_bytes):
                art_hash = hashlib.sha256(cached_bytes).hexdigest()
                return cached_bytes, art_hash

        try:
            if http_get is not None:
                raw_bytes = http_get(url)
            else:
                with httpx.Client(timeout=20.0, follow_redirects=True) as client:
                    resp = client.get(url)
                    resp.raise_for_status()
                    raw_bytes = resp.content
            normalized = normalize_cover_art_bytes(raw_bytes, crop_mode=crop_mode)
            cache_file.write_bytes(normalized)
            art_hash = hashlib.sha256(normalized).hexdigest()
            return normalized, art_hash
        except Exception:
            if not allow_placeholder:
                return None, None

    if not allow_placeholder:
        return None, None

    placeholder = generate_placeholder_cover()
    art_hash = hashlib.sha256(placeholder).hexdigest()
    return placeholder, art_hash


def extract_clean_year(raw_year: Any) -> str | None:
    if raw_year is None:
        return None
    text = str(raw_year).strip()
    if not text:
        return None
    if _EXACT_YEAR_RE.match(text):
        return text
    m = _YEAR_RE.search(text)
    return m.group(1) if m else None


_extract_clean_year = extract_clean_year


def _safe_positive_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        n = int(val)
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def tag_mp3_file(
    file_path: Path,
    metadata: dict[str, Any],
    cover_jpeg: bytes | None = None,
) -> None:
    """Write complete Rockbox-compatible ID3v2.3 (UTF-16) metadata and Baseline JPEG APIC."""
    path_str = str(file_path)

    # Strip any stray APEv2 tags that could confuse hardware tag parsers
    with suppress(Exception):
        apev2.delete(path_str)

    try:
        tags = ID3(path_str)
        tags.clear()
    except ID3NoHeaderError:
        tags = ID3()

    title = str(metadata.get("title") or "Untitled").strip()
    artist = str(metadata.get("artist") or "Unknown Artist").strip()
    album_artist = str(metadata.get("album_artist") or artist).strip()
    album = str(metadata.get("album") or "Unknown Album").strip()

    tags.add(TIT2(encoding=Encoding.UTF16, text=[title]))
    tags.add(TPE1(encoding=Encoding.UTF16, text=[artist]))
    tags.add(TPE2(encoding=Encoding.UTF16, text=[album_artist]))
    tags.add(TALB(encoding=Encoding.UTF16, text=[album]))

    track_num = _safe_positive_int(metadata.get("track_number"))
    total_tracks = _safe_positive_int(metadata.get("total_tracks"))
    if track_num is not None:
        trck_str = f"{track_num}/{total_tracks}" if total_tracks else str(track_num)
        tags.add(TRCK(encoding=Encoding.LATIN1, text=[trck_str]))

    if "disc_number" in metadata:
        disc_num = _safe_positive_int(metadata.get("disc_number"))
    else:
        disc_num = 1
    if "total_discs" in metadata:
        total_discs = _safe_positive_int(metadata.get("total_discs"))
    else:
        total_discs = max(1, disc_num) if disc_num is not None else 1
    if disc_num is not None:
        tpos_str = f"{disc_num}/{total_discs}" if total_discs else str(disc_num)
        tags.add(TPOS(encoding=Encoding.LATIN1, text=[tpos_str]))

    year = _extract_clean_year(metadata.get("year"))
    if year:
        tags.add(TDRC(encoding=Encoding.LATIN1, text=[year]))

    video_id = str(metadata.get("video_id") or "").strip()
    if video_id:
        tags.add(
            COMM(
                encoding=Encoding.UTF16,
                lang="eng",
                desc="",
                text=[f"ytm_video_id:{video_id}"],
            )
        )

    if cover_jpeg:
        tags.add(
            APIC(
                encoding=Encoding.LATIN1,
                mime="image/jpeg",
                type=3,  # Front Cover
                desc="Cover",
                data=cover_jpeg,
            )
        )

    # Convert ID3v2.4 frames (e.g. TDRC -> TYER) before writing strict ID3v2.3
    tags.update_to_v23()
    tags.save(path_str, v2_version=3)


def tag_m4a_file(
    file_path: Path,
    metadata: dict[str, Any],
    cover_jpeg: bytes | None = None,
) -> None:
    """Write complete iTunes/Rockbox-compatible MP4 atoms and Baseline JPEG covr."""
    mp4 = MP4(str(file_path))
    if mp4.tags is None:
        mp4.add_tags()
    assert mp4.tags is not None
    mp4.tags.clear()

    title = str(metadata.get("title") or "Untitled").strip()
    artist = str(metadata.get("artist") or "Unknown Artist").strip()
    album_artist = str(metadata.get("album_artist") or artist).strip()
    album = str(metadata.get("album") or "Unknown Album").strip()

    mp4.tags["\xa9nam"] = [title]
    mp4.tags["\xa9ART"] = [artist]
    mp4.tags["aART"] = [album_artist]
    mp4.tags["\xa9alb"] = [album]

    track_num = _safe_positive_int(metadata.get("track_number"))
    total_tracks = _safe_positive_int(metadata.get("total_tracks")) or 0
    if track_num is not None:
        mp4.tags["trkn"] = [(track_num, total_tracks)]

    if "disc_number" in metadata:
        disc_num = _safe_positive_int(metadata.get("disc_number"))
    else:
        disc_num = 1
    if "total_discs" in metadata:
        total_discs = _safe_positive_int(metadata.get("total_discs")) or 0
    else:
        total_discs = max(1, disc_num) if disc_num is not None else 1
    if disc_num is not None:
        mp4.tags["disk"] = [(disc_num, total_discs)]

    year = _extract_clean_year(metadata.get("year"))
    if year:
        mp4.tags["\xa9day"] = [year]

    video_id = str(metadata.get("video_id") or "").strip()
    if video_id:
        mp4.tags["----:com.apple.iTunes:YTM_VIDEO_ID"] = [
            MP4FreeForm(video_id.encode("utf-8"))
        ]

    if cover_jpeg:
        mp4.tags["covr"] = [MP4Cover(cover_jpeg, imageformat=MP4Cover.FORMAT_JPEG)]

    mp4.save()


def tag_audio_file(
    file_path: Path,
    metadata: dict[str, Any],
    cover_jpeg: bytes | None = None,
) -> None:
    """Tag either an .mp3 or .m4a audio file with complete metadata and 500x500 Baseline JPEG."""
    suffix = file_path.suffix.lower()
    if suffix == ".mp3":
        tag_mp3_file(file_path, metadata, cover_jpeg)
    elif suffix == ".m4a":
        tag_m4a_file(file_path, metadata, cover_jpeg)
    else:
        raise ValueError(f"Unsupported audio file extension for tagging: {file_path.suffix!r}")
