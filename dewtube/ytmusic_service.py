"""YouTube Music authentication, playlist discovery, and album metadata enrichment."""

from __future__ import annotations

import json
import os
import re
import shlex
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable

from ytmusicapi import YTMusic
from ytmusicapi.helpers import get_authorization, initialize_headers

from dewtube.browser_cookies import extract_ytmusic_cookie_header
from dewtube.config import ConfigManager
from dewtube.db import Database


class AuthValidationError(ValueError):
    """Raised when pasted browser headers/cURL lack valid YouTube Music auth."""


class NotAuthenticatedError(RuntimeError):
    """Raised when YouTube Music operations are attempted before connecting."""


def is_session_expired_error(exc: Exception) -> bool:
    """Detect ytmusicapi responses caused by an expired/logged-out YouTube Music session."""
    msg = str(exc)
    markers = (
        "Sign in to listen to your liked tracks",
        "Looking for what you've liked?",
        "signInEndpoint",
        "twoColumnBrowseResultsRenderer",
        "singleColumnBrowseResultsRenderer",
    )
    return any(m in msg for m in markers)


_GOOGLE_THUMB_SIZE_RE = re.compile(r"=w\d+-h\d+[^/?#]*$")
_GOOGLE_THUMB_S_RE = re.compile(r"=s\d+[^/?#]*$")
_ANSI_C_QUOTE_RE = re.compile(r"\$'((?:[^'\\]|\\.)*)'")


def _decode_ansi_c_string(match: re.Match[str]) -> str:
    """Convert bash $'...' ANSI-C quoted string into standard single-quoted string for shlex."""
    inner = match.group(1)
    out: list[str] = []
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch == "\\" and i + 1 < n:
            nxt = inner[i + 1]
            if nxt in ("'", "\\", '"'):
                out.append(nxt)
                i += 2
            elif nxt == "n":
                out.append("\n")
                i += 2
            elif nxt == "r":
                out.append("\r")
                i += 2
            elif nxt == "t":
                out.append("\t")
                i += 2
            elif nxt == "x" and i + 3 < n:
                try:
                    out.append(chr(int(inner[i + 2 : i + 4], 16)))
                    i += 4
                except ValueError:
                    out.append("\\x")
                    i += 2
            elif nxt == "u" and i + 5 < n:
                try:
                    out.append(chr(int(inner[i + 2 : i + 6], 16)))
                    i += 6
                except ValueError:
                    out.append("\\u")
                    i += 2
            else:
                out.append(nxt)
                i += 2
        else:
            out.append(ch)
            i += 1
    decoded = "".join(out)
    # Re-wrap safely as single-quoted POSIX literal
    return "'" + decoded.replace("'", "'\"'\"'") + "'"


def pick_best_thumbnail(thumbnails: list[dict[str, Any]] | None) -> str | None:
    """Select the highest-resolution thumbnail and upgrade googleusercontent dimensions."""
    if not thumbnails:
        return None
    valid = [t for t in thumbnails if isinstance(t, dict) and t.get("url")]
    if not valid:
        return None
    best = max(
        valid,
        key=lambda t: int(t.get("width") or 0) * int(t.get("height") or 0),
    )
    url = str(best["url"]).strip()
    if "googleusercontent.com" in url or "ggpht.com" in url:
        if _GOOGLE_THUMB_SIZE_RE.search(url):
            url = _GOOGLE_THUMB_SIZE_RE.sub("=w600-h600-l90-rj", url)
        elif _GOOGLE_THUMB_S_RE.search(url):
            url = _GOOGLE_THUMB_S_RE.sub("=w600-h600-l90-rj", url)
    return url


def _parse_cookie_map(raw_cookie: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for entry in raw_cookie.replace('"', "").split(";"):
        key, sep, val = entry.partition("=")
        if sep:
            k = key.strip()
            v = val.strip()
            if k:
                cookies[k] = v
    return cookies


def _parse_curl_headers(raw_input: str) -> dict[str, str]:
    """Extract HTTP headers and -b/--cookie flags from a DevTools 'Copy as cURL' block."""
    # Join backslash-newline continuations
    normalized = re.sub(r"\\\r?\n\s*", " ", raw_input.strip())
    normalized = _ANSI_C_QUOTE_RE.sub(_decode_ansi_c_string, normalized)

    try:
        tokens = shlex.split(normalized, posix=True)
    except ValueError as exc:
        raise AuthValidationError(f"Malformed cURL command: {exc}") from exc

    headers: dict[str, str] = {}
    cookies: list[str] = []

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in ("-H", "--header") and i + 1 < len(tokens):
            hdr = tokens[i + 1]
            key, sep, val = hdr.partition(":")
            if sep and not key.strip().startswith(":"):
                k_lower = key.strip().lower()
                v_clean = val.strip()
                if k_lower == "cookie":
                    cookies.append(v_clean)
                else:
                    headers[k_lower] = v_clean
            i += 2
            continue
        if (tok.startswith("-H") and len(tok) > 2) or tok.startswith("--header="):
            hdr = tok[2:] if tok.startswith("-H") else tok.split("=", 1)[1]
            key, sep, val = hdr.partition(":")
            if sep and not key.strip().startswith(":"):
                k_lower = key.strip().lower()
                v_clean = val.strip()
                if k_lower == "cookie":
                    cookies.append(v_clean)
                else:
                    headers[k_lower] = v_clean
            i += 1
            continue
        if tok in ("-b", "--cookie") and i + 1 < len(tokens):
            cookies.append(tokens[i + 1].strip())
            i += 2
            continue
        if tok.startswith("--cookie="):
            cookies.append(tok.split("=", 1)[1].strip())
            i += 1
            continue
        i += 1

    if cookies:
        headers["cookie"] = "; ".join(c for c in cookies if c)
    return headers


def _parse_raw_http_headers(raw_input: str) -> dict[str, str]:
    """Parse raw HTTP request headers (including Chrome's 2-line DevTools format)."""
    headers: dict[str, str] = {}
    pending_key: str | None = None

    for raw_line in raw_input.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        # Skip HTTP/1.1 request line (e.g. POST /youtubei/v1/browse HTTP/1.1)
        if re.match(r"^(GET|POST|PUT|DELETE|OPTIONS|HEAD)\s+\S+\s+HTTP/\d", line, re.IGNORECASE):
            continue
        # Skip HTTP/2 pseudo-headers (:authority, :method, :path, :scheme)
        if line.startswith(":"):
            pending_key = None
            continue

        if pending_key is not None:
            headers[pending_key.lower()] = line
            pending_key = None
            continue

        if ":" in line:
            key, _, value = line.partition(":")
            key_clean = key.strip()
            val_clean = value.strip()
            if not key_clean:
                continue
            if val_clean == "":
                # Chrome multi-line format: "cookie:" on one line, value on next line
                pending_key = key_clean
            else:
                headers[key_clean.lower()] = val_clean
        else:
            # Chrome key-without-colon multi-line format
            pending_key = line

    return headers


def parse_browser_headers(raw_input: str) -> dict[str, str]:
    """Parse cURL, raw HTTP headers, or JSON into a validated ytmusicapi browser.json dict."""
    if not raw_input or not raw_input.strip():
        raise AuthValidationError("Please paste your request headers or 'Copy as cURL' text.")

    stripped = raw_input.strip()
    parsed: dict[str, str]

    if stripped.startswith("{"):
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise AuthValidationError(f"Invalid JSON headers payload: {exc}") from exc
        if not isinstance(obj, dict):
            raise AuthValidationError("JSON auth payload must be an object of header key/values.")
        parsed = {str(k).strip().lower(): str(v).strip() for k, v in obj.items() if v is not None}
    elif re.match(r"^curl(\s|$)", stripped, re.IGNORECASE):
        parsed = _parse_curl_headers(stripped)
    else:
        parsed = _parse_raw_http_headers(stripped)

    cookie_raw = parsed.get("cookie", "").strip()
    if not cookie_raw:
        raise AuthValidationError(
            "No 'Cookie' header found. Copy a POST '/browse' request from music.youtube.com while signed in."
        )

    cookie_map = _parse_cookie_map(cookie_raw)
    sapisid = (
        cookie_map.get("__Secure-3PAPISID")
        or cookie_map.get("SAPISID")
        or cookie_map.get("__Secure-1PAPISID")
    )
    if not sapisid:
        raise AuthValidationError(
            "Authentication cookie '__Secure-3PAPISID' / 'SAPISID' is missing. "
            "Make sure you are signed into music.youtube.com in a regular (non-logged-out) tab."
        )

    # Ensure __Secure-3PAPISID is explicitly present because ytmusicapi's sapisid_from_cookie requires it
    if "__Secure-3PAPISID" not in cookie_map:
        cookie_raw = f"{cookie_raw.rstrip('; ')}; __Secure-3PAPISID={sapisid}"

    # Remove hop-by-hop & sec-* headers
    ignore_exact = {"host", "content-length", "accept-encoding", "connection"}
    cleaned: dict[str, str] = {}
    for k, v in parsed.items():
        if k in ignore_exact or k.startswith("sec-"):
            continue
        cleaned[k] = v

    # Start from ytmusicapi's standard headers, preserving user-agent and custom x-goog-* headers
    base = {k.lower(): str(v) for k, v in initialize_headers().items()}
    user_agent = cleaned.get("user-agent")
    base.update(cleaned)
    if user_agent:
        base["user-agent"] = user_agent

    origin = "https://music.youtube.com"
    base["cookie"] = cookie_raw
    base["origin"] = origin
    base["x-origin"] = origin
    base.setdefault("x-goog-authuser", "0")

    auth_val = base.get("authorization", "")
    if "SAPISIDHASH" not in auth_val:
        base["authorization"] = get_authorization(f"{sapisid} {origin}")

    return dict(sorted(base.items()))


def _parse_duration_seconds(track: dict[str, Any]) -> int | None:
    if isinstance(track.get("duration_seconds"), int) and track["duration_seconds"] > 0:
        return int(track["duration_seconds"])
    raw_dur = track.get("duration") or track.get("length")
    if isinstance(raw_dur, str) and ":" in raw_dur:
        parts = raw_dur.strip().split(":")
        try:
            nums = [int(p) for p in parts]
            total = 0
            for n in nums:
                total = total * 60 + n
            return total
        except ValueError:
            return None
    return None


def _join_artists(artists: list[dict[str, Any]] | None) -> tuple[str, str]:
    """Return (display_artists, primary_artist)."""
    if not artists:
        return ("Unknown Artist", "Unknown Artist")
    names = [str(a.get("name", "")).strip() for a in artists if isinstance(a, dict) and a.get("name")]
    names = [n for n in names if n]
    if not names:
        return ("Unknown Artist", "Unknown Artist")
    return (", ".join(names), names[0])


EDITABLE_METADATA_FIELDS = (
    "title",
    "artist",
    "album_artist",
    "album",
    "track_number",
    "total_tracks",
    "disc_number",
    "total_discs",
    "year",
    "cover_url",
)


def snapshot_original_metadata(track: dict[str, Any]) -> dict[str, Any]:
    """Extract the canonical baseline metadata fields from a track dict."""
    return {
        "title": track.get("title"),
        "artist": track.get("artist"),
        "primary_artist": track.get("primary_artist"),
        "album_artist": track.get("album_artist"),
        "album": track.get("album"),
        "track_number": track.get("track_number"),
        "total_tracks": track.get("total_tracks"),
        "disc_number": track.get("disc_number"),
        "total_discs": track.get("total_discs"),
        "year": track.get("year"),
        "cover_url": track.get("cover_url"),
    }


def apply_track_metadata_override(
    track: dict[str, Any],
    overrides: dict[str, Any] | None,
) -> dict[str, Any]:
    """Return a copy of track with user pre-download metadata overrides applied."""
    result = dict(track)
    if not overrides:
        result["has_custom_metadata"] = False
        result["metadata_overrides"] = {}
        return result

    clean_overrides = {
        k: v for k, v in overrides.items() if k in EDITABLE_METADATA_FIELDS
    }
    if not clean_overrides:
        result["has_custom_metadata"] = False
        result["metadata_overrides"] = {}
        return result

    base_artist = str(result.get("artist") or "").strip()
    base_album_artist = str(result.get("album_artist") or "").strip()

    if "title" in clean_overrides and clean_overrides["title"] is not None:
        clean_title = str(clean_overrides["title"]).strip()
        if clean_title:
            result["title"] = clean_title

    if "artist" in clean_overrides and clean_overrides["artist"] is not None:
        new_artist = str(clean_overrides["artist"]).strip()
        if new_artist:
            result["artist"] = new_artist
            result["primary_artist"] = new_artist
            # When album_artist wasn't separately overridden and originally matched artist,
            # keep folder/album_artist aligned with the edited artist.
            if "album_artist" not in clean_overrides and (
                not base_album_artist
                or base_album_artist == base_artist
                or base_album_artist == "Unknown Artist"
            ):
                result["album_artist"] = new_artist

    if "album_artist" in clean_overrides:
        raw_aa = clean_overrides["album_artist"]
        if raw_aa is not None and str(raw_aa).strip():
            result["album_artist"] = str(raw_aa).strip()
        else:
            result["album_artist"] = str(result.get("artist") or "Unknown Artist").strip()

    if "album" in clean_overrides:
        raw_album = clean_overrides["album"]
        if raw_album is not None and str(raw_album).strip():
            result["album"] = str(raw_album).strip()
        else:
            result["album"] = "Unknown Album"

    for int_field in ("track_number", "total_tracks", "disc_number", "total_discs"):
        if int_field in clean_overrides:
            val = clean_overrides[int_field]
            result[int_field] = None if val is None else int(val)

    if (
        not result.get("album_id")
        and ("album" in clean_overrides or "track_number" in clean_overrides)
        and "total_tracks" not in clean_overrides
    ):
        result["total_tracks"] = None

    tr_num = result.get("track_number")
    tot_tracks = result.get("total_tracks")
    if isinstance(tr_num, int) and isinstance(tot_tracks, int) and tot_tracks < tr_num:
        if "total_tracks" not in clean_overrides:
            result["total_tracks"] = None
        elif "track_number" not in clean_overrides:
            result["track_number"] = None

    disc_num = result.get("disc_number")
    tot_discs = result.get("total_discs")
    if (
        isinstance(disc_num, int)
        and disc_num > 1
        and "total_discs" not in clean_overrides
        and (not isinstance(tot_discs, int) or tot_discs < disc_num)
    ):
        result["total_discs"] = disc_num
    elif (
        isinstance(disc_num, int)
        and isinstance(tot_discs, int)
        and tot_discs < disc_num
        and "total_discs" in clean_overrides
        and "disc_number" not in clean_overrides
    ):
        result["disc_number"] = tot_discs

    if "year" in clean_overrides:
        raw_yr = clean_overrides["year"]
        result["year"] = (
            str(raw_yr).strip() if (raw_yr is not None and str(raw_yr).strip()) else None
        )

    if "cover_url" in clean_overrides:
        raw_cov = clean_overrides["cover_url"]
        result["cover_url"] = (
            str(raw_cov).strip() if (raw_cov is not None and str(raw_cov).strip()) else None
        )

    result["has_custom_metadata"] = True
    result["metadata_overrides"] = clean_overrides
    return result


class YTMusicService:
    """Manages YouTube Music browser authentication, playlists, and canonical track metadata."""

    def __init__(
        self,
        config: ConfigManager,
        db: Database,
        yt_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self.config = config
        self.db = db
        self._yt_factory = yt_factory or (lambda auth_path: YTMusic(auth_path))
        self._lock = threading.RLock()
        self._client: Any | None = None
        self._account_cache: dict[str, Any] | None = None

    def is_authenticated(self) -> bool:
        path = self.config.browser_auth_path
        if not path.is_file():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return isinstance(data, dict) and bool(data.get("cookie"))
        except Exception:
            return False

    def _get_client(self) -> Any:
        with self._lock:
            if not self.is_authenticated():
                raise NotAuthenticatedError("YouTube Music is not connected yet.")
            if self._client is None:
                self._client = self._yt_factory(str(self.config.browser_auth_path))
            return self._client

    def save_and_verify_headers(
        self,
        raw_input: str,
        *,
        verify_remote: bool = True,
    ) -> dict[str, Any]:
        """Parse pasted headers/cURL, write ~/.dewtube/browser.json (0600), and verify."""
        headers_dict = parse_browser_headers(raw_input)
        auth_path = self.config.browser_auth_path
        auth_path.parent.mkdir(parents=True, exist_ok=True)

        previous_bytes = auth_path.read_bytes() if auth_path.is_file() else None
        payload = json.dumps(headers_dict, indent=2, sort_keys=True, ensure_ascii=True)

        fd, tmp_name = tempfile.mkstemp(
            prefix=".browser-", suffix=".json", dir=str(auth_path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, auth_path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

        try:
            client = self._yt_factory(str(auth_path))
            sample_count = 0
            if verify_remote:
                playlists = client.get_library_playlists(limit=5)
                sample_count = len(playlists) if isinstance(playlists, list) else 0
            with self._lock:
                self._client = client
                self._account_cache = None
            account = self.get_connected_account(refresh=True) if verify_remote else None
            return {
                "authenticated": True,
                "sample_playlists_found": sample_count,
                "account": account,
            }
        except Exception as exc:
            # Roll back invalid credentials so we don't leave a broken browser.json
            with self._lock:
                self._client = None
                self._account_cache = None
            if previous_bytes is not None:
                auth_path.write_bytes(previous_bytes)
                os.chmod(auth_path, 0o600)
            elif auth_path.exists():
                auth_path.unlink()
            raise AuthValidationError(
                f"YouTube Music rejected these credentials: {exc}"
            ) from exc

    def _read_auth_dict(self) -> dict[str, Any] | None:
        path = self.config.browser_auth_path
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            return None

    def _write_auth_dict(self, headers_dict: dict[str, Any]) -> None:
        auth_path = self.config.browser_auth_path
        auth_path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(headers_dict, indent=2, sort_keys=True, ensure_ascii=True)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".browser-", suffix=".json", dir=str(auth_path.parent)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, auth_path)
        except Exception:
            if os.path.exists(tmp_name):
                os.unlink(tmp_name)
            raise

    def get_connected_account(self, *, refresh: bool = False) -> dict[str, Any] | None:
        """Return display info for the currently active Google/YouTube Music account."""
        if not self.is_authenticated():
            return None
        with self._lock:
            if self._account_cache is not None and not refresh:
                return dict(self._account_cache)
        try:
            client = self._get_client()
            raw_info = client.get_account_info()
        except Exception:
            return None
        if not isinstance(raw_info, dict):
            return None
        auth_dict = self._read_auth_dict() or {}
        info = {
            "authuser": str(auth_dict.get("x-goog-authuser") or "0"),
            "name": raw_info.get("accountName") or "Connected Account",
            "handle": raw_info.get("channelHandle"),
            "photo_url": raw_info.get("accountPhotoUrl"),
        }
        with self._lock:
            self._account_cache = info
        return dict(info)

    def list_auth_accounts(self, max_authuser: int = 5) -> list[dict[str, Any]]:
        """Probe x-goog-authuser slots on the current cookie jar to list Google accounts."""
        auth_dict = self._read_auth_dict()
        if not auth_dict or not auth_dict.get("cookie"):
            return []
        active_au = str(auth_dict.get("x-goog-authuser") or "0")
        accounts: list[dict[str, Any]] = []
        seen_identities: set[tuple[str | None, str | None]] = set()

        for idx in range(max_authuser):
            au = str(idx)
            probe = dict(auth_dict)
            probe["x-goog-authuser"] = au
            fd, tmp_name = tempfile.mkstemp(prefix=".probe-", suffix=".json")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(probe, fh)
                os.chmod(tmp_name, 0o600)
                yt = self._yt_factory(tmp_name)
                raw_info = yt.get_account_info()
                if not isinstance(raw_info, dict) or not raw_info.get("accountName"):
                    continue
                name = str(raw_info.get("accountName"))
                handle = raw_info.get("channelHandle")
                identity = (name, handle)
                if identity in seen_identities and au != active_au:
                    continue
                seen_identities.add(identity)
                try:
                    pls = yt.get_library_playlists(limit=25) or []
                    pl_count = len(pls) if isinstance(pls, list) else 0
                except Exception:
                    pl_count = 0
                accounts.append(
                    {
                        "authuser": au,
                        "name": name,
                        "handle": handle,
                        "photo_url": raw_info.get("accountPhotoUrl"),
                        "playlist_count": pl_count,
                        "active": au == active_au,
                    }
                )
            except Exception:
                # Out-of-range authuser or signed-out slot
                continue
            finally:
                if os.path.exists(tmp_name):
                    try:
                        os.unlink(tmp_name)
                    except OSError:
                        pass
        return accounts

    def switch_auth_account(self, authuser: str) -> dict[str, Any]:
        """Switch active x-goog-authuser slot in ~/.dewtube/browser.json and reconnect."""
        au = str(authuser).strip()
        if not au.isdigit():
            raise AuthValidationError(f"Invalid account index: {authuser!r}")
        auth_dict = self._read_auth_dict()
        if not auth_dict or not auth_dict.get("cookie"):
            raise NotAuthenticatedError("YouTube Music is not connected yet.")
        previous = dict(auth_dict)
        auth_dict["x-goog-authuser"] = au
        self._write_auth_dict(auth_dict)
        try:
            client = self._yt_factory(str(self.config.browser_auth_path))
            playlists = client.get_library_playlists(limit=5)
            sample_count = len(playlists) if isinstance(playlists, list) else 0
            with self._lock:
                self._client = client
                self._account_cache = None
            account = self.get_connected_account(refresh=True)
            return {
                "authenticated": True,
                "authuser": au,
                "sample_playlists_found": sample_count,
                "account": account,
            }
        except Exception as exc:
            self._write_auth_dict(previous)
            with self._lock:
                self._client = None
                self._account_cache = None
            raise AuthValidationError(f"Failed to switch account: {exc}") from exc

    def connect_from_browser(
        self,
        browser_id: str,
        *,
        verify_remote: bool = True,
    ) -> dict[str, Any]:
        """Extract YouTube Music cookies directly from a local browser and save browser.json."""
        try:
            cookie_header = extract_ytmusic_cookie_header(browser_id)
        except Exception as exc:
            raise AuthValidationError(str(exc)) from exc
        result = self.save_and_verify_headers(cookie_header, verify_remote=verify_remote)
        result["browser"] = browser_id
        # If authuser=0 has no playlists, auto-select the account with the most playlists
        if verify_remote and result.get("sample_playlists_found", 0) == 0:
            try:
                accounts = self.list_auth_accounts()
                best = max(accounts, key=lambda a: a.get("playlist_count", 0), default=None)
                if best and best.get("playlist_count", 0) > 0 and best["authuser"] != "0":
                    switched = self.switch_auth_account(best["authuser"])
                    result["account"] = switched.get("account")
                    result["sample_playlists_found"] = switched.get("sample_playlists_found", 0)
            except Exception:
                pass
        return result

    def disconnect(self) -> None:
        with self._lock:
            self._client = None
            self._account_cache = None
            if self.config.browser_auth_path.exists():
                self.config.browser_auth_path.unlink()

    def list_playlists(self) -> list[dict[str, Any]]:
        """List all user library playlists, ensuring 'Liked Music' (LM) is included."""
        client = self._get_client()
        raw_playlists = client.get_library_playlists(limit=None) or []

        results: list[dict[str, Any]] = []
        has_liked = False

        for pl in raw_playlists:
            if not isinstance(pl, dict):
                continue
            pl_id = str(pl.get("playlistId") or "").strip()
            if not pl_id:
                continue
            if pl_id.startswith("VL"):
                pl_id_norm = pl_id[2:]
            else:
                pl_id_norm = pl_id

            if pl_id in ("LM", "VLLM") or pl_id_norm == "LM":
                has_liked = True
                pl_id = "LM"

            raw_count = pl.get("count")
            track_count: int | None = None
            if isinstance(raw_count, int):
                track_count = raw_count
            elif isinstance(raw_count, str):
                digits = re.sub(r"\D", "", raw_count)
                if digits:
                    track_count = int(digits)

            results.append(
                {
                    "id": pl_id,
                    "title": str(pl.get("title") or "Untitled Playlist").strip(),
                    "count": track_count,
                    "description": str(pl.get("description") or "").strip(),
                    "thumbnail": pick_best_thumbnail(pl.get("thumbnails")),
                    "is_liked_music": pl_id == "LM",
                }
            )

        if not has_liked:
            liked_count: int | None = None
            liked_thumb: str | None = None
            try:
                liked_preview = client.get_liked_songs(limit=1) or {}
                if isinstance(liked_preview.get("trackCount"), int):
                    liked_count = liked_preview["trackCount"]
                liked_thumb = pick_best_thumbnail(liked_preview.get("thumbnails"))
            except Exception:
                pass
            results.insert(
                0,
                {
                    "id": "LM",
                    "title": "Liked Music",
                    "count": liked_count,
                    "description": "Your liked songs on YouTube Music",
                    "thumbnail": liked_thumb,
                    "is_liked_music": True,
                },
            )

        return results

    def _get_album_metadata(self, browse_id: str) -> dict[str, Any] | None:
        if not browse_id:
            return None
        cached = self.db.get_cached_album(browse_id)
        if cached is not None:
            return cached
        try:
            client = self._get_client()
            raw_album = client.get_album(browse_id)
            if not isinstance(raw_album, dict):
                return None

            _, primary_album_artist = _join_artists(raw_album.get("artists"))
            album_tracks_summary: list[dict[str, Any]] = []
            raw_tracks = raw_album.get("tracks") or []
            for idx, tr in enumerate(raw_tracks, start=1):
                if not isinstance(tr, dict):
                    continue
                tr_num = tr.get("trackNumber")
                if not isinstance(tr_num, int) or tr_num <= 0:
                    tr_num = idx
                album_tracks_summary.append(
                    {
                        "videoId": tr.get("videoId"),
                        "title": str(tr.get("title") or "").strip(),
                        "trackNumber": tr_num,
                    }
                )

            total_tracks = raw_album.get("trackCount")
            if not isinstance(total_tracks, int) or total_tracks <= 0:
                total_tracks = len(album_tracks_summary) or None

            summary = {
                "browse_id": browse_id,
                "title": str(raw_album.get("title") or "").strip(),
                "album_artist": primary_album_artist,
                "year": str(raw_album.get("year") or "").strip() or None,
                "total_tracks": total_tracks,
                "cover_url": pick_best_thumbnail(raw_album.get("thumbnails")),
                "tracks": album_tracks_summary,
            }
            self.db.set_cached_album(browse_id, summary)
            return summary
        except Exception:
            return None

    def get_playlist_detail(
        self,
        playlist_id: str,
        *,
        enrich_albums: bool = False,
        audio_format: str = "mp3",
        ipod_id: str | None = None,
    ) -> dict[str, Any]:
        """Fetch playlist metadata + track listing, optionally enriching via cached albums."""
        client = self._get_client()
        clean_id = playlist_id.strip()
        if clean_id in ("LM", "VLLM"):
            raw = client.get_liked_songs(limit=None) or {}
            clean_id = "LM"
            default_title = "Liked Music"
        else:
            if clean_id.startswith("VL"):
                clean_id = clean_id[2:]
            raw = client.get_playlist(clean_id, limit=None) or {}
            default_title = "Playlist"

        playlist_title = str(raw.get("title") or default_title).strip()
        raw_tracks = raw.get("tracks") or []
        total_in_playlist = len(raw_tracks)

        tracks: list[dict[str, Any]] = []
        video_ids: list[str] = []

        for idx, item in enumerate(raw_tracks, start=1):
            if not isinstance(item, dict):
                continue
            video_id = str(item.get("videoId") or "").strip()
            is_available = bool(video_id) and (item.get("isAvailable", True) is not False)
            title = str(item.get("title") or "Untitled").strip()
            artist_display, primary_artist = _join_artists(item.get("artists"))

            album_obj = item.get("album") if isinstance(item.get("album"), dict) else None
            album_name = (
                str(album_obj.get("name") or "").strip() if album_obj else ""
            )
            album_id = (
                str(album_obj.get("id") or "").strip() if album_obj else ""
            )

            year: str | None = str(item.get("year") or "").strip() or None
            album_artist = primary_artist
            track_number: int | None = idx
            total_tracks: int | None = total_in_playlist if not album_name else None
            cover_url = pick_best_thumbnail(item.get("thumbnails"))

            # Always check SQLite album cache; fetch remotely if enrich_albums=True
            album_info: dict[str, Any] | None = None
            if album_id:
                album_info = (
                    self._get_album_metadata(album_id)
                    if enrich_albums
                    else self.db.get_cached_album(album_id)
                )

            if album_info:
                if album_info.get("title"):
                    album_name = album_info["title"]
                if album_info.get("album_artist") and album_info["album_artist"] != "Unknown Artist":
                    album_artist = album_info["album_artist"]
                if album_info.get("year"):
                    year = album_info["year"]
                if album_info.get("total_tracks"):
                    total_tracks = album_info["total_tracks"]
                if album_info.get("cover_url"):
                    cover_url = album_info["cover_url"]

                matched_num = _match_album_track_number(
                    album_info.get("tracks") or [],
                    video_id=video_id,
                    title=title,
                )
                if matched_num is not None:
                    track_number = matched_num

            if not album_name:
                album_name = playlist_title or "YouTube Music Singles"

            duration_seconds = _parse_duration_seconds(item)
            if video_id:
                video_ids.append(video_id)

            tracks.append(
                {
                    "video_id": video_id,
                    "is_available": is_available,
                    "playlist_index": idx,
                    "playlist_id": clean_id,
                    "playlist_title": playlist_title,
                    "title": title,
                    "artist": artist_display,
                    "primary_artist": primary_artist,
                    "album_artist": album_artist,
                    "album": album_name,
                    "album_id": album_id or None,
                    "track_number": track_number,
                    "total_tracks": total_tracks,
                    "disc_number": 1,
                    "total_discs": 1,
                    "year": year,
                    "duration_seconds": duration_seconds,
                    "cover_url": cover_url,
                }
            )

        # Annotate with cached Mac & iPod sync badges and apply user metadata overrides
        mac_map = self.db.get_tracks_map(video_ids, audio_format)
        ipod_map = self.db.get_ipod_synced_map(video_ids, audio_format, ipod_id=ipod_id)
        overrides_map = self.db.get_track_metadata_overrides_map(video_ids)

        final_tracks: list[dict[str, Any]] = []
        for tr in tracks:
            vid = tr["video_id"]
            mac_entry = mac_map.get(vid)
            on_mac = bool(
                mac_entry
                and mac_entry.get("local_path")
                and Path(mac_entry["local_path"]).is_file()
            )
            tr["on_mac"] = on_mac
            tr["on_ipod"] = vid in ipod_map
            tr["original_metadata"] = snapshot_original_metadata(tr)
            final_tracks.append(
                apply_track_metadata_override(tr, overrides_map.get(vid) if vid else None)
            )

        return {
            "id": clean_id,
            "title": playlist_title,
            "description": str(raw.get("description") or "").strip(),
            "thumbnail": pick_best_thumbnail(raw.get("thumbnails"))
            or (final_tracks[0]["cover_url"] if final_tracks else None),
            "track_count": len(final_tracks),
            "tracks": final_tracks,
        }

    def enrich_track_metadata(self, track: dict[str, Any]) -> dict[str, Any]:
        """Enrich a single track dictionary with canonical album metadata, preserving user overrides."""
        enriched = dict(track)
        orig = track.get("original_metadata")
        if isinstance(orig, dict):
            for field in (*EDITABLE_METADATA_FIELDS, "primary_artist"):
                if field in orig:
                    enriched[field] = orig[field]

        video_id = str(enriched.get("video_id") or "").strip()
        album_id = str(enriched.get("album_id") or "").strip()
        album_info = self._get_album_metadata(album_id) if album_id else None

        if album_info:
            if album_info.get("title"):
                enriched["album"] = album_info["title"]
            if (
                album_info.get("album_artist")
                and album_info["album_artist"] != "Unknown Artist"
            ):
                enriched["album_artist"] = album_info["album_artist"]
            if album_info.get("year"):
                enriched["year"] = album_info["year"]
            if album_info.get("total_tracks"):
                enriched["total_tracks"] = album_info["total_tracks"]
            if album_info.get("cover_url"):
                enriched["cover_url"] = album_info["cover_url"]

            matched_num = _match_album_track_number(
                album_info.get("tracks") or [],
                video_id=video_id,
                title=str(enriched.get("title") or ""),
            )
            if matched_num is not None:
                enriched["track_number"] = matched_num

        enriched["original_metadata"] = snapshot_original_metadata(enriched)
        if video_id:
            effective_overrides = self.db.get_track_metadata_override(video_id)
        else:
            effective_overrides = (
                track.get("metadata_overrides")
                if isinstance(track.get("metadata_overrides"), dict)
                else None
            )
        return apply_track_metadata_override(enriched, effective_overrides)


def _match_album_track_number(
    album_tracks: list[dict[str, Any]],
    *,
    video_id: str,
    title: str,
) -> int | None:
    if not album_tracks:
        return None
    for entry in album_tracks:
        if video_id and entry.get("videoId") == video_id:
            num = entry.get("trackNumber")
            if isinstance(num, int) and num > 0:
                return num
    norm_title = title.strip().casefold()
    if norm_title:
        for entry in album_tracks:
            if str(entry.get("title") or "").strip().casefold() == norm_title:
                num = entry.get("trackNumber")
                if isinstance(num, int) and num > 0:
                    return num
    return None
