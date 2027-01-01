"""Extract YouTube Music cookies directly from locally installed macOS browsers."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from yt_dlp import cookies as ytdlp_cookies

# Browsers shown in the UI (ordered by likelihood on macOS)
_APP_SUPPORT = Path.home() / "Library" / "Application Support"

CUSTOM_CHROMIUM_BROWSERS: dict[str, dict[str, Any]] = {
    "dia": {
        "name": "Dia",
        "dir": _APP_SUPPORT / "Dia" / "User Data",
        "keyring_name": "Dia",
    },
    "arc": {
        "name": "Arc",
        "dir": _APP_SUPPORT / "Arc" / "User Data",
        "keyring_name": "Arc",
    },
}

BUILTIN_BROWSERS: dict[str, dict[str, Any]] = {
    "chrome": {"name": "Google Chrome", "dir": _APP_SUPPORT / "Google" / "Chrome"},
    "brave": {"name": "Brave", "dir": _APP_SUPPORT / "BraveSoftware" / "Brave-Browser"},
    "edge": {"name": "Microsoft Edge", "dir": _APP_SUPPORT / "Microsoft Edge"},
    "chromium": {"name": "Chromium", "dir": _APP_SUPPORT / "Chromium"},
    "vivaldi": {"name": "Vivaldi", "dir": _APP_SUPPORT / "Vivaldi"},
    "opera": {"name": "Opera", "dir": _APP_SUPPORT / "com.operasoftware.Opera"},
    "firefox": {"name": "Firefox", "dir": _APP_SUPPORT / "Firefox"},
    "safari": {"name": "Safari", "dir": Path.home() / "Library" / "Cookies"},
}

_ALLOWED_DOMAIN_SUFFIXES = (
    ".youtube.com",
    "youtube.com",
    ".google.com",
    "google.com",
)

# Prioritized cookie names required by YouTube Music inner-tube auth
_PREFERRED_AUTH_COOKIES = (
    "__Secure-3PAPISID",
    "__Secure-1PAPISID",
    "SAPISID",
    "APISID",
    "HSID",
    "SSID",
    "SID",
    "__Secure-1PSID",
    "__Secure-3PSID",
    "__Secure-1PSIDTS",
    "__Secure-3PSIDTS",
    "__Secure-1PSIDCC",
    "__Secure-3PSIDCC",
    "SIDCC",
    "LOGIN_INFO",
    "PREF",
    "YSC",
    "VISITOR_INFO1_LIVE",
    "VISITOR_PRIVACY_METADATA",
    "SOCS",
    "CONSENT",
)


def _has_dir_accessible(path: Path) -> bool:
    try:
        return path.exists() and path.is_dir()
    except PermissionError:
        return False


def list_available_browsers() -> list[dict[str, Any]]:
    """Return supported browsers and whether their data directory exists on this Mac."""
    results: list[dict[str, Any]] = []
    for bid, info in CUSTOM_CHROMIUM_BROWSERS.items():
        results.append(
            {
                "id": bid,
                "name": info["name"],
                "detected": _has_dir_accessible(info["dir"]),
            }
        )
    for bid, info in BUILTIN_BROWSERS.items():
        results.append(
            {
                "id": bid,
                "name": info["name"],
                "detected": _has_dir_accessible(info["dir"]),
            }
        )
    return results


def _domain_matches(domain: str) -> bool:
    d = domain.strip().lower()
    if d == "music.youtube.com" or d.endswith(".music.youtube.com"):
        return True
    return d in _ALLOWED_DOMAIN_SUFFIXES or d.endswith(".youtube.com") or d.endswith(".google.com")


def _extract_custom_chromium_jar(browser_dir: Path, keyring_name: str) -> Any:
    """Extract cookies from Dia/Arc using yt-dlp's SQLite + macOS Keychain decryptor."""
    logger = ytdlp_cookies.YDLLogger()
    if not browser_dir.exists():
        raise FileNotFoundError(f"Browser data directory not found: {browser_dir}")

    cookie_db = ytdlp_cookies._newest(
        ytdlp_cookies._find_files(str(browser_dir), "Cookies", logger)
    )
    if not cookie_db:
        raise FileNotFoundError(
            f"Could not find Cookies database inside '{browser_dir}'."
        )

    with tempfile.TemporaryDirectory(prefix="dewtube_ck_") as tmpdir:
        cursor = ytdlp_cookies._open_database_copy(cookie_db, tmpdir)
        try:
            meta_row = cursor.execute(
                "SELECT value FROM meta WHERE key = 'version'"
            ).fetchone()
            meta_version = int(meta_row[0]) if meta_row else None
            decryptor = ytdlp_cookies.get_cookie_decryptor(
                str(browser_dir),
                keyring_name,
                logger,
                meta_version=meta_version,
            )
            cursor.connection.text_factory = bytes
            column_names = ytdlp_cookies._get_column_names(cursor, "cookies")
            secure_column = "is_secure" if "is_secure" in column_names else "secure"
            cursor.execute(
                f"SELECT host_key, name, value, encrypted_value, path, expires_utc, "
                f"{secure_column} FROM cookies"
            )
            jar = ytdlp_cookies.YoutubeDLCookieJar()
            for row in cursor.fetchall():
                _, cookie = ytdlp_cookies._process_chrome_cookie(decryptor, *row)
                if cookie:
                    jar.set_cookie(cookie)
            return jar
        finally:
            cursor.close()


def _jar_to_cookie_header(jar: Any) -> str:
    """Convert extracted cookie jar into a clean YouTube Music Cookie header string."""
    # Prefer music.youtube.com > .youtube.com > .google.com for duplicate names
    cookie_map: dict[str, tuple[int, str]] = {}
    for ck in jar:
        domain = (ck.domain or "").lower()
        if not _domain_matches(domain):
            continue
        name = (ck.name or "").strip()
        value = (ck.value or "").strip()
        if not name or not value:
            continue
        if "music.youtube.com" in domain:
            prio = 3
        elif "youtube.com" in domain:
            prio = 2
        else:
            prio = 1
        existing = cookie_map.get(name)
        if existing is None or prio >= existing[0]:
            cookie_map[name] = (prio, value)

    if not cookie_map:
        return ""

    ordered: list[str] = []
    seen: set[str] = set()
    for name in _PREFERRED_AUTH_COOKIES:
        if name in cookie_map:
            ordered.append(f"{name}={cookie_map[name][1]}")
            seen.add(name)
    # Include remaining YouTube-specific cookies if present
    for name, (_, val) in sorted(cookie_map.items()):
        if name not in seen:
            ordered.append(f"{name}={val}")
    return "; ".join(ordered)


def extract_ytmusic_cookie_header(browser_id: str) -> str:
    """Extract a 'Cookie: ...' header string for music.youtube.com from the given browser."""
    bid = (browser_id or "").strip().lower()
    if bid in CUSTOM_CHROMIUM_BROWSERS:
        info = CUSTOM_CHROMIUM_BROWSERS[bid]
        jar = _extract_custom_chromium_jar(info["dir"], info["keyring_name"])
    elif bid in BUILTIN_BROWSERS:
        logger = ytdlp_cookies.YDLLogger()
        jar = ytdlp_cookies.extract_cookies_from_browser(bid, logger=logger)
    else:
        supported = ", ".join(
            [*CUSTOM_CHROMIUM_BROWSERS.keys(), *BUILTIN_BROWSERS.keys()]
        )
        raise ValueError(f"Unsupported browser '{browser_id}'. Supported: {supported}")

    header = _jar_to_cookie_header(jar)
    if not header:
        raise ValueError(
            f"No YouTube Music cookies found in {browser_id}. "
            "Make sure you are signed into music.youtube.com in that browser."
        )
    return f"Cookie: {header}"


def write_temp_netscape_cookies_from_browser_json(browser_json_path: Path) -> Path | None:
    """Create a temporary Netscape cookies.txt from ~/.dewtube/browser.json (mode 0600).

    Caller is responsible for deleting the returned temp file in a finally block so
    browser.json is never overwritten or corrupted by yt-dlp.
    """
    if not browser_json_path.is_file():
        return None
    try:
        data = json.loads(browser_json_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    raw_cookie = str(data.get("cookie") or "").strip() if isinstance(data, dict) else ""
    if not raw_cookie:
        return None

    pairs: list[tuple[str, str]] = []
    for entry in raw_cookie.split(";"):
        key, sep, val = entry.partition("=")
        if sep:
            k = key.strip()
            v = val.strip()
            if k and v:
                pairs.append((k, v))
    if not pairs:
        return None

    # Far-future expiry so yt-dlp sends cookies without dropping session entries
    expires = "2147483647"
    lines = ["# Netscape HTTP Cookie File"]
    for k, v in pairs:
        secure = "TRUE" if k.startswith("__Secure-") or k.startswith("__Host-") or k in ("SAPISID", "APISID", "HSID", "SSID", "SID") else "FALSE"
        if k.startswith("__Host-"):
            lines.append(f"music.youtube.com\tFALSE\t/\tTRUE\t{expires}\t{k}\t{v}")
        else:
            lines.append(f".youtube.com\tTRUE\t/\t{secure}\t{expires}\t{k}\t{v}")

    fd, tmp_name = tempfile.mkstemp(prefix=".ytdlp-ck-", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        os.chmod(tmp_name, 0o600)
        return Path(tmp_name)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        return None
