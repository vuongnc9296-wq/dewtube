"""Rockbox iPod discovery, non-destructive deduplicated sync, .m3u8 writer & safe eject."""

from __future__ import annotations

import hashlib
import os
import plistlib
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dewtube.sanitize import (
    build_rockbox_playlist_relpath,
    build_rockbox_track_relpath,
)

AUDIO_TRACK_EXTENSIONS = (
    ".mp3",
    ".m4a",
    ".flac",
    ".wav",
    ".ogg",
    ".opus",
    ".aac",
    ".aiff",
    ".aif",
    ".alac",
    ".wma",
)


class InsufficientStorageError(RuntimeError):
    """Raised when the target Rockbox iPod lacks sufficient free space."""


class RockboxNotConnectedError(RuntimeError):
    """Raised when an iPod sync or eject is requested without a mounted volume."""


@dataclass
class RockboxDeviceStatus:
    connected: bool
    mount_path: str | None = None
    volume_name: str | None = None
    ipod_id: str | None = None
    has_rockbox_dir: bool = False
    has_itunes_db: bool = False
    is_usb_ipod: bool = False
    total_bytes: int | None = None
    free_bytes: int | None = None
    used_bytes: int | None = None
    permission_error: bool = False
    message: str = "No iPod detected"

    def to_dict(self) -> dict[str, Any]:
        return {
            "connected": self.connected,
            "mount_path": self.mount_path,
            "volume_name": self.volume_name,
            "ipod_id": self.ipod_id,
            "has_rockbox_dir": self.has_rockbox_dir,
            "has_itunes_db": self.has_itunes_db,
            "is_usb_ipod": self.is_usb_ipod,
            "total_bytes": self.total_bytes,
            "free_bytes": self.free_bytes,
            "used_bytes": self.used_bytes,
            "permission_error": self.permission_error,
            "message": self.message,
        }


def _check_apple_usb_ipod_connected() -> bool:
    """Return True if ioreg reports an Apple USB iPod mass-storage device attached."""
    ioreg_bin = "/usr/sbin/ioreg"
    if not Path(ioreg_bin).is_file():
        return False
    try:
        res = subprocess.run(
            [ioreg_bin, "-r", "-c", "IOUSBHostDevice", "-l"],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        out = res.stdout or ""
        # Apple vendor ID 1452 (0x05ac) + iPod product string
        return ("1452" in out or "0x5ac" in out.lower()) and ("ipod" in out.lower())
    except Exception:
        return False


def _get_diskutil_external_mounts() -> dict[str, dict[str, Any]]:
    """Return map of mount_point -> diskutil partition info for mounted volumes."""
    diskutil_bin = "/usr/sbin/diskutil"
    if not Path(diskutil_bin).is_file():
        return {}
    try:
        res = subprocess.run(
            [diskutil_bin, "list", "-plist"],
            capture_output=True,
            timeout=4.0,
            check=False,
        )
        if res.returncode != 0 or not res.stdout:
            return {}
        data = plistlib.loads(res.stdout)
    except Exception:
        return {}

    mounts: dict[str, dict[str, Any]] = {}

    def _walk(items: list[dict[str, Any]]) -> None:
        for item in items:
            if not isinstance(item, dict):
                continue
            mp = item.get("MountPoint")
            if isinstance(mp, str) and mp.startswith("/Volumes/"):
                mounts[str(Path(mp).resolve())] = item
            for subkey in ("Partitions", "APFSVolumes"):
                sub = item.get(subkey)
                if isinstance(sub, list):
                    _walk(sub)

    all_disks = data.get("AllDisksAndPartitions")
    if isinstance(all_disks, list):
        _walk(all_disks)
    return mounts


def _resolve_or_create_ipod_id(mount_dir: Path, volume_uuid: str | None = None) -> str:
    """Resolve a persistent identifier for a Rockbox iPod so delta-syncs track per device."""
    rockbox_dir = mount_dir / ".rockbox"
    id_file = rockbox_dir / ".dewtube_id"
    if id_file.is_file():
        try:
            existing = id_file.read_text(encoding="utf-8").strip()
            if existing:
                return existing
        except OSError:
            pass

    if volume_uuid:
        device_id = f"vol-{volume_uuid}"
    else:
        digest = hashlib.sha256(str(mount_dir.resolve()).encode("utf-8")).hexdigest()[:12]
        device_id = f"rb-{mount_dir.name}-{digest}"

    if rockbox_dir.is_dir():
        try:
            id_file.write_text(device_id, encoding="utf-8")
        except OSError:
            pass
    return device_id


def _inspect_volume(
    vol_path: Path,
    *,
    volume_uuid: str | None = None,
    is_usb_ipod: bool = False,
    allow_without_rockbox_dir: bool = False,
) -> RockboxDeviceStatus | None:
    try:
        if not vol_path.exists() or not vol_path.is_dir():
            return None
    except PermissionError:
        return RockboxDeviceStatus(
            connected=True,
            mount_path=str(vol_path),
            volume_name=vol_path.name,
            is_usb_ipod=is_usb_ipod,
            permission_error=True,
            message=(
                f"macOS blocked access to {vol_path}. Click 'Allow' on the Removable Volumes "
                "prompt or enable access in System Settings → Privacy & Security → Files and Folders."
            ),
        )

    try:
        # Trigger directory read to check macOS TCC Removable Volumes permission
        _ = os.listdir(vol_path)
        has_rockbox = (vol_path / ".rockbox").is_dir()
        has_itunes_db = (vol_path / "iPod_Control" / "iTunes" / "iTunesDB").is_file()
    except PermissionError:
        return RockboxDeviceStatus(
            connected=True,
            mount_path=str(vol_path),
            volume_name=vol_path.name,
            is_usb_ipod=is_usb_ipod,
            permission_error=True,
            message=(
                f"macOS blocked access to {vol_path}. Grant Removable Volumes permission "
                "in System Settings → Privacy & Security → Files and Folders."
            ),
        )
    except OSError:
        return None

    if not has_rockbox and not has_itunes_db and not allow_without_rockbox_dir:
        return None

    try:
        usage = shutil.disk_usage(vol_path)
        total_b, used_b, free_b = int(usage.total), int(usage.used), int(usage.free)
    except OSError:
        total_b = used_b = free_b = None

    ipod_id = _resolve_or_create_ipod_id(vol_path, volume_uuid=volume_uuid)
    if has_rockbox and has_itunes_db:
        label = "iPod ready (Rockbox + Apple DB)"
    elif has_rockbox:
        label = "Rockbox iPod ready"
    elif has_itunes_db:
        label = "Stock Apple iPod ready"
    else:
        label = "Custom removable volume ready"
    return RockboxDeviceStatus(
        connected=True,
        mount_path=str(vol_path),
        volume_name=vol_path.name,
        ipod_id=ipod_id,
        has_rockbox_dir=has_rockbox,
        has_itunes_db=has_itunes_db,
        is_usb_ipod=is_usb_ipod,
        total_bytes=total_b,
        free_bytes=free_b,
        used_bytes=used_b,
        permission_error=False,
        message=f"{label} ({vol_path.name})",
    )


def detect_rockbox_ipod(
    *,
    mount_override: str | None = None,
    volumes_root: Path = Path("/Volumes"),
) -> RockboxDeviceStatus:
    """Detect a mounted Rockbox click-wheel iPod under /Volumes (or user mount_override)."""
    usb_ipod = _check_apple_usb_ipod_connected()
    diskutil_mounts = _get_diskutil_external_mounts() if volumes_root == Path("/Volumes") else {}

    if mount_override:
        override_path = Path(mount_override).expanduser()
        meta = diskutil_mounts.get(str(override_path.resolve()), {})
        inspected = _inspect_volume(
            override_path,
            volume_uuid=meta.get("VolumeUUID"),
            is_usb_ipod=usb_ipod,
            allow_without_rockbox_dir=True,
        )
        if inspected is not None:
            return inspected
        return RockboxDeviceStatus(
            connected=False,
            is_usb_ipod=usb_ipod,
            message=f"Configured volume path not mounted: {override_path}",
        )

    try:
        volumes_exists = volumes_root.is_dir()
    except PermissionError:
        return RockboxDeviceStatus(
            connected=False,
            is_usb_ipod=usb_ipod,
            permission_error=True,
            message=(
                f"macOS blocked access to {volumes_root}. Click 'Allow' on the Removable Volumes "
                "prompt or enable access in System Settings → Privacy & Security → Files and Folders."
            ),
        )
    except OSError:
        volumes_exists = False

    if not volumes_exists:
        return RockboxDeviceStatus(
            connected=False,
            is_usb_ipod=usb_ipod,
            message="Offline Mac Mode — plug in Rockbox iPod anytime",
        )

    permission_blocked: RockboxDeviceStatus | None = None
    try:
        entries = sorted(volumes_root.iterdir(), key=lambda p: p.name)
    except PermissionError:
        return RockboxDeviceStatus(
            connected=False,
            is_usb_ipod=usb_ipod,
            permission_error=True,
            message=(
                f"macOS blocked access to {volumes_root}. Grant Removable Volumes permission "
                "in System Settings → Privacy & Security → Files and Folders."
            ),
        )
    except OSError:
        entries = []

    root_dev = None
    try:
        root_dev = Path("/").stat().st_dev
    except OSError:
        pass

    for candidate in entries:
        # Skip macOS root symlink (/Volumes/Macintosh HD -> /)
        if candidate.is_symlink():
            try:
                if candidate.resolve() == Path("/"):
                    continue
            except OSError:
                continue
        if volumes_root == Path("/Volumes") and root_dev is not None:
            try:
                if candidate.stat().st_dev == root_dev:
                    continue
            except PermissionError:
                pass
            except OSError:
                continue

        resolved_str = str(candidate)
        try:
            resolved_str = str(candidate.resolve())
        except OSError:
            pass
        meta = diskutil_mounts.get(resolved_str, {})

        status = _inspect_volume(
            candidate,
            volume_uuid=meta.get("VolumeUUID"),
            is_usb_ipod=usb_ipod,
            allow_without_rockbox_dir=False,
        )
        if status is not None:
            if status.permission_error:
                permission_blocked = permission_blocked or status
            elif status.has_rockbox_dir or status.has_itunes_db:
                return status

    if permission_blocked is not None:
        return permission_blocked

    msg = (
        "USB iPod detected, waiting for Rockbox volume mount..."
        if usb_ipod
        else "Offline Mac Mode — plug in Rockbox iPod anytime"
    )
    return RockboxDeviceStatus(connected=False, is_usb_ipod=usb_ipod, message=msg)


def mac_library_track_path(
    mac_library_dir: Path,
    rockbox_relpath: str,
) -> Path:
    """Map '/Music/<Artist>/<Album>/<File>' to '<mac_library_dir>/<Artist>/<Album>/<File>'."""
    rel = rockbox_relpath.lstrip("/")
    if rel.startswith("Music/"):
        rel = rel[len("Music/") :]
    return mac_library_dir / Path(rel)


def store_track_in_mac_library(
    staging_audio_path: Path,
    mac_library_dir: Path,
    rockbox_relpath: str,
    cover_jpeg: bytes | None = None,
) -> Path:
    """Atomically store a tagged audio track (and album cover.jpg) in the Mac library."""
    dest_path = mac_library_track_path(mac_library_dir, rockbox_relpath)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    _sync_parent_dir_casing(dest_path, mac_library_dir)

    _atomic_copy_file(staging_audio_path, dest_path)

    if cover_jpeg:
        cover_path = dest_path.parent / "cover.jpg"
        if not cover_path.is_file() or cover_path.stat().st_size == 0:
            atomic_write_bytes(cover_path, cover_jpeg)

    return dest_path


def ensure_ipod_free_space(
    ipod_mount: Path,
    required_bytes: int,
    *,
    safety_margin_bytes: int = 4 * 1024 * 1024,
) -> None:
    """Verify the mounted iPod has enough free space for required_bytes + safety margin."""
    usage = shutil.disk_usage(ipod_mount)
    needed = max(0, int(required_bytes)) + max(0, int(safety_margin_bytes))
    if usage.free < needed:
        free_mb = usage.free / (1024 * 1024)
        need_mb = needed / (1024 * 1024)
        raise InsufficientStorageError(
            f"Not enough free space on iPod ({free_mb:.1f} MB free, {need_mb:.1f} MB required)."
        )


def sync_track_to_ipod(
    source_audio_path: Path,
    ipod_mount: Path,
    *,
    rockbox_relpath: str,
    cover_jpeg: bytes | None = None,
    safety_margin_bytes: int = 4 * 1024 * 1024,
    allow_overwrite: bool = True,
    force_copy: bool = False,
) -> dict[str, Any]:
    """Copy a tagged track + cover.jpg to /Volumes/<IPOD>/Music/<Artist>/<Album>/... atomically.

    Deduplicates automatically: if the destination track already exists with matching
    non-zero file size, skips rewriting the file while leaving all unrelated iPod files intact.

    When ``allow_overwrite`` is False and a *different* non-empty file already occupies the
    destination path (e.g. music the user put on the iPod themselves), that file is preserved
    untouched and the result is flagged with ``preserved_foreign_file=True``.
    """
    if not ipod_mount.is_dir():
        raise RockboxNotConnectedError(f"iPod volume is not mounted at {ipod_mount}")
    if not source_audio_path.is_file():
        raise FileNotFoundError(f"Source audio file missing: {source_audio_path}")

    src_size = source_audio_path.stat().st_size
    if src_size <= 0:
        raise ValueError(f"Refusing to sync empty audio file: {source_audio_path}")

    dest_path = ipod_mount / Path(rockbox_relpath.lstrip("/"))
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    copied = False
    if not force_copy and dest_path.is_file() and dest_path.stat().st_size == src_size:
        copied = False
    elif (
        not allow_overwrite
        and dest_path.is_file()
        and dest_path.stat().st_size > 0
    ):
        return {
            "dest_path": str(dest_path),
            "rockbox_relpath": rockbox_relpath,
            "file_size": dest_path.stat().st_size,
            "copied": False,
            "skipped_existing": True,
            "preserved_foreign_file": True,
            "cover_written": False,
        }
    else:
        extra_cover = len(cover_jpeg) if cover_jpeg else 0
        ensure_ipod_free_space(
            ipod_mount,
            src_size + extra_cover,
            safety_margin_bytes=safety_margin_bytes,
        )
        _sync_parent_dir_casing(dest_path, ipod_mount / "Music")
        _atomic_copy_file(source_audio_path, dest_path)
        copied = True

    # Verify destination integrity
    if not dest_path.is_file() or dest_path.stat().st_size != src_size:
        raise IOError(f"Verification failed after copying track to iPod: {dest_path}")

    # Write 500x500 Baseline JPEG cover.jpg into the album directory if missing
    cover_path = dest_path.parent / "cover.jpg"
    cover_written = False
    if cover_jpeg and (not cover_path.is_file() or cover_path.stat().st_size == 0):
        atomic_write_bytes(cover_path, cover_jpeg)
        cover_written = True

    return {
        "dest_path": str(dest_path),
        "rockbox_relpath": rockbox_relpath,
        "file_size": src_size,
        "copied": copied,
        "skipped_existing": not copied,
        "preserved_foreign_file": False,
        "cover_written": cover_written,
    }


def cleanup_mac_copy_after_verified_transfer(
    local_mac_path: Path,
    ipod_dest_path: Path,
    *,
    mac_library_root: Path | None = None,
) -> bool:
    """Delete local Mac track ONLY after verifying matching non-zero byte size on iPod."""
    if not local_mac_path.is_file():
        return False
    local_size = local_mac_path.stat().st_size
    if not ipod_dest_path.is_file():
        raise IOError(f"Refusing Mac cleanup: iPod file missing at {ipod_dest_path}")
    ipod_size = ipod_dest_path.stat().st_size
    if ipod_size <= 0 or ipod_size != local_size:
        raise IOError(
            f"Refusing Mac cleanup: size mismatch (Mac={local_size}, iPod={ipod_size})"
        )

    album_dir = local_mac_path.parent
    local_mac_path.unlink()

    # Tidy empty album/artist directories inside mac_library_root if no audio tracks remain
    if mac_library_root is not None:
        try:
            root_resolved = mac_library_root.resolve()
            album_resolved = album_dir.resolve()
            if root_resolved in album_resolved.parents:
                remaining_audio = [
                    p
                    for p in album_resolved.iterdir()
                    if p.is_file() and p.suffix.lower() in AUDIO_TRACK_EXTENSIONS
                ]
                if not remaining_audio:
                    cover_file = album_resolved / "cover.jpg"
                    if cover_file.is_file():
                        cover_file.unlink(missing_ok=True)
                    ds_store = album_resolved / ".DS_Store"
                    if ds_store.is_file():
                        ds_store.unlink(missing_ok=True)
                    if not any(album_resolved.iterdir()):
                        artist_dir = album_resolved.parent
                        album_resolved.rmdir()
                        if artist_dir != root_resolved:
                            ds_artist = artist_dir / ".DS_Store"
                            if ds_artist.is_file() and len(list(artist_dir.iterdir())) == 1:
                                ds_artist.unlink(missing_ok=True)
                            if not any(artist_dir.iterdir()):
                                artist_dir.rmdir()
        except OSError:
            pass

    return True


def write_rockbox_playlist(
    ipod_mount: Path,
    playlist_name: str,
    tracks: list[dict[str, Any]],
) -> Path:
    """Write a UTF-8 Rockbox .m3u8 playlist with root-relative /Music/... paths."""
    if not ipod_mount.is_dir():
        raise RockboxNotConnectedError(f"iPod volume is not mounted at {ipod_mount}")

    playlist_relpath = build_rockbox_playlist_relpath(playlist_name)
    dest_path = ipod_mount / Path(playlist_relpath.lstrip("/"))
    dest_path.parent.mkdir(parents=True, exist_ok=True)

    lines: list[str] = ["#EXTM3U"]
    for tr in tracks:
        relpath = tr.get("rockbox_relpath")
        if not relpath:
            relpath = build_rockbox_track_relpath(
                artist=tr.get("album_artist") or tr.get("primary_artist") or tr.get("artist"),
                album=tr.get("album"),
                title=tr.get("title"),
                track_number=tr.get("track_number"),
                audio_format=tr.get("audio_format", "mp3"),
                disc_number=tr.get("disc_number"),
                total_discs=tr.get("total_discs"),
            )
        dur = tr.get("duration_seconds")
        dur_int = int(dur) if isinstance(dur, (int, float)) and dur > 0 else -1
        artist = str(tr.get("artist") or "Unknown Artist").replace("\n", " ").strip()
        title = str(tr.get("title") or "Untitled").replace("\n", " ").strip()
        lines.append(f"#EXTINF:{dur_int},{artist} - {title}")
        lines.append(str(relpath))

    content = ("\n".join(lines) + "\n").encode("utf-8")
    _atomic_write_bytes(dest_path, content)
    return dest_path


def run_dot_clean(ipod_mount: Path) -> bool:
    """Purge macOS AppleDouble (._*) files from synced Rockbox directories."""
    dot_clean_bin = "/usr/sbin/dot_clean"
    if not Path(dot_clean_bin).is_file() or not ipod_mount.is_dir():
        return False

    targets = [
        p
        for p in (ipod_mount / "Music", ipod_mount / "Playlists")
        if p.is_dir()
    ]
    if not targets:
        return True

    ok = True
    for target in targets:
        try:
            res = subprocess.run(
                [dot_clean_bin, "-m", str(target)],
                capture_output=True,
                text=True,
                timeout=15.0,
                check=False,
            )
            if res.returncode != 0:
                ok = False
        except Exception:
            ok = False
    return ok


def eject_ipod(ipod_mount: Path) -> dict[str, Any]:
    """Run dot_clean -m on synced directories, then safely eject the iPod via diskutil."""
    if not ipod_mount.exists():
        raise RockboxNotConnectedError(f"iPod volume is not mounted: {ipod_mount}")

    dot_cleaned = run_dot_clean(ipod_mount)
    diskutil_bin = "/usr/sbin/diskutil"
    if not Path(diskutil_bin).is_file():
        raise RuntimeError("/usr/sbin/diskutil is unavailable on this system.")

    res = subprocess.run(
        [diskutil_bin, "eject", str(ipod_mount)],
        capture_output=True,
        text=True,
        timeout=20.0,
        check=False,
    )
    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip() or f"exit code {res.returncode}"
        raise RuntimeError(f"Failed to eject {ipod_mount.name}: {detail}")

    return {
        "ejected": True,
        "mount_path": str(ipod_mount),
        "dot_cleaned": dot_cleaned,
        "message": f"Safely ejected {ipod_mount.name}. You can unplug your Rockbox iPod.",
    }


def _rename_entry_case_exact(parent: Path, desired_name: str) -> None:
    """Ensure an existing file or folder inside parent uses exact desired_name casing."""
    try:
        entries = os.listdir(parent)
        if desired_name in entries:
            return
        desired_cf = desired_name.casefold()
        for existing_name in entries:
            if existing_name != desired_name and existing_name.casefold() == desired_cf:
                src_entry = parent / existing_name
                dst_entry = parent / desired_name
                os.replace(src_entry, dst_entry)
                if desired_name not in os.listdir(parent):
                    hop = parent / f".dewtube_case_{uuid.uuid4().hex[:8]}"
                    os.replace(src_entry, hop)
                    os.replace(hop, dst_entry)
                return
    except OSError:
        pass


def _sync_parent_dir_casing(dest_file: Path, root_dir: Path) -> None:
    """Update Artist/Album folder casing under root_dir on case-insensitive volumes."""
    try:
        rel_parts = dest_file.parent.relative_to(root_dir).parts
    except ValueError:
        return
    cur = root_dir
    for part in rel_parts:
        if not cur.is_dir():
            return
        _rename_entry_case_exact(cur, part)
        cur = cur / part


def _atomic_copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = f".dewtube_tmp_{uuid.uuid4().hex[:10]}{dst.suffix}"
    tmp_path = dst.parent / tmp_name
    try:
        with open(src, "rb") as rf, open(tmp_path, "wb") as wf:
            shutil.copyfileobj(rf, wf, length=256 * 1024)
            wf.flush()
            os.fsync(wf.fileno())
        os.replace(tmp_path, dst)
        _rename_entry_case_exact(dst.parent, dst.name)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_bytes(dst: Path, payload: bytes) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_str = tempfile.mkstemp(
        prefix=".dewtube_tmp_", suffix=dst.suffix, dir=str(dst.parent)
    )
    tmp_path = Path(tmp_str)
    try:
        with os.fdopen(fd, "wb") as wf:
            wf.write(payload)
            wf.flush()
            os.fsync(wf.fileno())
        os.replace(tmp_path, dst)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


_atomic_write_bytes = atomic_write_bytes
