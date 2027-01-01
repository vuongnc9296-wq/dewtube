"""Unit tests for FAT32 and Rockbox path/filename sanitization."""

from __future__ import annotations

import unicodedata
import pytest

from dewtube.sanitize import (
    build_rockbox_playlist_relpath,
    build_rockbox_track_relpath,
    format_track_filename,
    sanitize_component,
)

FAT32_ILLEGAL = set('\\/:*?"<>|')


def test_strips_fat32_illegal_and_control_characters() -> None:
    dirty = 'AC/DC: "Back*In?Black" <Live|1991>\x00\n\t\x7f'
    cleaned = sanitize_component(dirty)
    assert not (set(cleaned) & FAT32_ILLEGAL)
    assert "\x00" not in cleaned
    assert "\n" not in cleaned
    assert "AC - DC" in cleaned
    assert "BackInBlack" in cleaned


def test_strips_leading_and_trailing_dots_and_spaces() -> None:
    assert sanitize_component("  Daft Punk...   ") == "Daft Punk"
    assert sanitize_component("...And Justice for All...") == "And Justice for All"
    assert sanitize_component("...", fallback="Unknown Album") == "Unknown Album"
    assert sanitize_component("   ", fallback="Untitled") == "Untitled"
    assert sanitize_component(None, fallback="Fallback") == "Fallback"


def test_normalizes_macos_nfd_unicode_to_nfc() -> None:
    nfd_input = unicodedata.normalize("NFD", "Beyonce\u0301 — Cafe\u0301 Mu\u0308nchen")
    assert not unicodedata.is_normalized("NFC", nfd_input)

    result = sanitize_component(nfd_input)
    assert unicodedata.is_normalized("NFC", result)
    assert "Beyoncé" in result
    assert "Café" in result
    assert "München" in result


def test_guards_reserved_fat32_device_names() -> None:
    for reserved in ("CON", "con", "Aux", "NUL", "PRN", "COM1", "lpt9", "aux.txt"):
        res = sanitize_component(reserved)
        stem = res.split(".", 1)[0].upper()
        assert stem not in {"CON", "AUX", "NUL", "PRN", "COM1", "LPT9"}
        assert res.startswith("_")


def test_truncates_long_multibyte_titles_within_rockbox_max_path() -> None:
    long_artist = "椎名林檎 (Sheena Ringo) " * 10
    long_album = "加爾基 精液 栗ノ花 (Kalk Samen Kuri no Hana) " * 10
    long_title = "茎 (Stem) — 大名遊ビ編 Orchestral Arrangement. " * 10

    relpath = build_rockbox_track_relpath(
        artist=long_artist,
        album=long_album,
        title=long_title,
        track_number=3,
        audio_format="mp3",
    )
    assert relpath.startswith("/Music/")
    assert relpath.endswith(".mp3")
    # Rockbox MAX_PATH is 260 UTF-8 bytes
    assert len(relpath.encode("utf-8")) < 250
    # Verify no component ends with a space or dot after byte truncation
    for part in relpath.strip("/").split("/"):
        assert not part.endswith(" ")
        assert not part.endswith(".")


def test_track_and_playlist_relpath_formatting() -> None:
    path_mp3 = build_rockbox_track_relpath(
        artist="Daft Punk",
        album="Discovery",
        title="One More Time",
        track_number=1,
        audio_format="mp3",
    )
    assert path_mp3 == "/Music/Daft Punk/Discovery/01 - One More Time.mp3"

    path_multidisc = build_rockbox_track_relpath(
        artist="Pink Floyd",
        album="The Wall",
        title="Comfortably Numb",
        track_number=6,
        disc_number=2,
        total_discs=2,
        audio_format="m4a",
    )
    assert path_multidisc == "/Music/Pink Floyd/The Wall/2-06 - Comfortably Numb.m4a"

    pl_path = build_rockbox_playlist_relpath("Late Night: Lo-Fi / Chill?")
    assert pl_path == "/Playlists/Late Night - Lo-Fi - Chill.m3u8"

    with pytest.raises(ValueError):
        format_track_filename("Song", 1, audio_format="ogg")
