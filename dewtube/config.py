"""Application configuration and persistent user settings for DewTube."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

AudioFormat = Literal["mp3", "m4a"]
Mp3Quality = Literal["v0", "320k"]
StorageMode = Literal["keep_mac_copy", "cleanup_after_transfer"]
ThumbnailCropMode = Literal["center_crop", "pad_square"]
SyncTarget = Literal["rockbox", "apple_db", "both"]


def default_data_dir() -> Path:
    env_dir = os.environ.get("DEWTUBE_DATA_DIR")
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    return (Path.home() / ".dewtube").resolve()


def default_mac_library_dir() -> str:
    env_dir = os.environ.get("DEWTUBE_MAC_LIBRARY_DIR")
    if env_dir:
        return str(Path(env_dir).expanduser().resolve())
    return str((Path.home() / "Music" / "DewTube").resolve())


def find_ffmpeg_binary() -> str | None:
    env_bin = os.environ.get("DEWTUBE_FFMPEG_BIN")
    if env_bin and Path(env_bin).is_file():
        return env_bin
    for candidate in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return shutil.which("ffmpeg")


def find_deno_binary() -> str | None:
    env_bin = os.environ.get("DEWTUBE_DENO_BIN")
    if env_bin and Path(env_bin).is_file():
        return env_bin
    venv_bin = Path(sys.executable).resolve().parent / "deno"
    if venv_bin.is_file() and os.access(venv_bin, os.X_OK):
        return str(venv_bin)
    project_venv_deno = Path(__file__).resolve().parent.parent / ".venv" / "bin" / "deno"
    if project_venv_deno.is_file() and os.access(project_venv_deno, os.X_OK):
        return str(project_venv_deno)
    return shutil.which("deno")


class AppSettings(BaseModel):
    """User-configurable settings persisted in ~/.dewtube/settings.json."""

    audio_format: AudioFormat = "mp3"
    mp3_quality: Mp3Quality = "v0"
    storage_mode: StorageMode = "keep_mac_copy"
    mac_library_dir: str = Field(default_factory=default_mac_library_dir)
    thumbnail_crop_mode: ThumbnailCropMode = "center_crop"
    sync_target: SyncTarget = "rockbox"
    use_browser_cookies_for_downloads: bool = False
    ipod_mount_override: str | None = None

    @field_validator("mac_library_dir")
    @classmethod
    def _normalize_library_dir(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            return default_mac_library_dir()
        return str(Path(cleaned).expanduser())

    @field_validator("ipod_mount_override")
    @classmethod
    def _normalize_mount_override(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        return str(Path(cleaned).expanduser())


class SettingsUpdate(BaseModel):
    """Partial update payload for POST /api/settings."""

    audio_format: AudioFormat | None = None
    mp3_quality: Mp3Quality | None = None
    storage_mode: StorageMode | None = None
    mac_library_dir: str | None = None
    thumbnail_crop_mode: ThumbnailCropMode | None = None
    sync_target: SyncTarget | None = None
    use_browser_cookies_for_downloads: bool | None = None
    ipod_mount_override: str | None = None


class ConfigManager:
    """Thread-safe manager for ~/.dewtube paths and persistent AppSettings."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir = (data_dir or default_data_dir()).expanduser().resolve()
        self._lock = threading.RLock()
        self._ensure_dirs()

    @property
    def settings_path(self) -> Path:
        return self.data_dir / "settings.json"

    @property
    def browser_auth_path(self) -> Path:
        return self.data_dir / "browser.json"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "dewtube.db"

    @property
    def staging_dir(self) -> Path:
        return self.data_dir / "staging"

    @property
    def artwork_cache_dir(self) -> Path:
        return self.data_dir / "artwork_cache"

    def _ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.data_dir, 0o700)
        except OSError:
            pass
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self.artwork_cache_dir.mkdir(parents=True, exist_ok=True)

    def load(self) -> AppSettings:
        with self._lock:
            if not self.settings_path.is_file():
                settings = AppSettings()
                self.save(settings)
                return settings
            try:
                raw = json.loads(self.settings_path.read_text(encoding="utf-8"))
                return AppSettings.model_validate(raw)
            except Exception:
                return AppSettings()

    def save(self, settings: AppSettings) -> AppSettings:
        with self._lock:
            self._ensure_dirs()
            payload = json.dumps(settings.model_dump(), indent=2, sort_keys=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=".settings-", suffix=".json", dir=str(self.data_dir)
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                os.chmod(tmp_name, 0o600)
                os.replace(tmp_name, self.settings_path)
            except Exception:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
                raise
            return settings

    def update(self, patch: SettingsUpdate | dict[str, Any]) -> AppSettings:
        with self._lock:
            current = self.load()
            if isinstance(patch, SettingsUpdate):
                updates = patch.model_dump(exclude_unset=True)
            else:
                updates = {k: v for k, v in patch.items() if k in AppSettings.model_fields}
            merged = current.model_dump()
            merged.update(updates)
            validated = AppSettings.model_validate(merged)
            return self.save(validated)
