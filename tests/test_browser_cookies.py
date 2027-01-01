"""Tests for direct browser cookie extraction and expired-session detection."""

from __future__ import annotations

from http.cookiejar import Cookie
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from dewtube.browser_cookies import _jar_to_cookie_header, list_available_browsers
from dewtube.main import create_app
from dewtube.ytmusic_service import is_session_expired_error


def _make_cookie(domain: str, name: str, value: str) -> Cookie:
    return Cookie(
        version=0,
        name=name,
        value=value,
        port=None,
        port_specified=False,
        domain=domain,
        domain_specified=True,
        domain_initial_dot=domain.startswith("."),
        path="/",
        path_specified=True,
        secure=True,
        expires=None,
        discard=False,
        comment=None,
        comment_url=None,
        rest={},
    )


def test_jar_to_cookie_header_filters_domains_and_prefers_music_subdomain() -> None:
    jar = [
        _make_cookie(".unrelated.example", "SECRET", "nope"),
        _make_cookie(".google.com", "SAPISID", "google_val"),
        _make_cookie(".youtube.com", "SAPISID", "yt_val"),
        _make_cookie("music.youtube.com", "__Secure-3PAPISID", "music_3p"),
        _make_cookie(".youtube.com", "LOGIN_INFO", "login_ok"),
    ]
    header = _jar_to_cookie_header(jar)
    assert "SECRET=" not in header
    assert "__Secure-3PAPISID=music_3p" in header
    assert "SAPISID=yt_val" in header
    assert "LOGIN_INFO=login_ok" in header


def test_list_available_browsers_includes_dia_and_chrome() -> None:
    browsers = list_available_browsers()
    ids = {b["id"] for b in browsers}
    assert {"dia", "arc", "chrome", "brave", "firefox", "safari"}.issubset(ids)


def test_is_session_expired_error_detects_sign_in_prompt() -> None:
    raw = RuntimeError(
        "Unable to find 'twoColumnBrowseResultsRenderer' on "
        "{'singleColumnBrowseResultsRenderer': {'text': 'Sign in to listen to your liked tracks'}}"
    )
    assert is_session_expired_error(raw) is True
    assert is_session_expired_error(RuntimeError("network timeout")) is False


@pytest.mark.asyncio
async def test_api_browser_auth_endpoints_and_401_on_expired_session(tmp_path: Path) -> None:
    class FakeYT:
        def __init__(self, _path: str) -> None:
            pass

        def get_library_playlists(self, limit: int | None = None) -> list[dict]:
            return [{"playlistId": "PL1", "title": "Roadtrip"}]

        def get_liked_songs(self, limit: int | None = None) -> dict:
            raise RuntimeError("Looking for what you've liked? Sign in to listen to your liked tracks")

        def get_playlist(self, playlist_id: str, limit: int | None = None) -> dict:
            raise RuntimeError("Looking for what you've liked? Sign in to listen to your liked tracks")

    app = create_app(data_dir=tmp_path / "data", yt_factory=FakeYT)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r_list = await client.get("/api/auth/browsers")
        assert r_list.status_code == 200
        assert any(b["id"] == "dia" for b in r_list.json()["browsers"])

        with patch(
            "dewtube.ytmusic_service.extract_ytmusic_cookie_header",
            return_value="Cookie: __Secure-3PAPISID=abc123; SID=xyz",
        ):
            r_conn = await client.post(
                "/api/auth/browser",
                json={"browser": "dia", "verify_remote": True},
            )
            assert r_conn.status_code == 200
            assert r_conn.json()["authenticated"] is True
            assert r_conn.json()["browser"] == "dia"

        r_pl = await client.get("/api/playlists/LM")
        assert r_pl.status_code == 401
        assert "expired" in r_pl.json()["detail"].lower()
