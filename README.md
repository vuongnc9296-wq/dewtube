# DewTube — YouTube Music to iPod (macOS)

**DewTube** is a macOS desktop application and local media pipeline for downloading your **YouTube Music** playlists and *Liked Music* offline with enriched metadata and **500×500 Baseline JPEG** cover art, then syncing them non-destructively onto **Rockbox**, **Stock Apple OS (`iTunesDB`)**, or **Dual-Boot** iPods.

DewTube ships with:
- A native **macOS SwiftUI + Liquid Glass app (`DewTube.app`)** targeting `arm64-apple-macosx26.0` (macOS 26/27) that automatically manages the local backend lifecycle.
- A **Python 3.13 + FastAPI** backend (`dewtube/`) backed by SQLite, `yt-dlp[default,deno]`, Homebrew FFmpeg, `mutagen`, `Pillow`, and `pygpod`.
- A **legacy local web UI** (`dewtube/static/`) served at `http://127.0.0.1:8765` via `./DewTube.command`.

For a concise, categorized breakdown of every implemented capability across the native macOS app, web UI, backend, and test suite, see **[`FEATURES.md`](FEATURES.md)**.

## Screenshots

![DewTube Library View — Obsidian Liquid Glass](docs/screenshot-library.jpg)

| Mini Player & Cross-Playlist Selection | Selected Queue (Grouped by Playlist) |
| :---: | :---: |
| ![DewTube Mini Player](docs/screenshot-mini-player.jpg) | ![DewTube Selected Queue](docs/screenshot-queue.jpg) |

| Themes & iPod Firmware Settings | 1-Click Browser Connect | iPod Storage Inspector (`⌘I`) |
| :---: | :---: | :---: |
| ![DewTube Settings](docs/screenshot-settings.jpg) | ![DewTube Connect](docs/screenshot-connect.jpg) | ![DewTube Inspector](docs/screenshot-inspector.jpg) |

---

## Architecture & Project Layout

```text
pers_dewtube/
├── DewTube.app/                # Built native macOS SwiftUI Liquid Glass bundle
├── DewTube.command             # CLI / Finder launcher for browser web UI (port 8765)
├── requirements.txt            # Runtime & dev dependencies (includes pygpod, yt-dlp[default,deno])
├── pyproject.toml              # Project metadata & pytest configuration (asyncio_mode = "auto")
├── FEATURES.md                 # Scannable feature matrix across all surfaces
├── macos/
│   ├── build_app.sh            # Compiles DewTube.app via swiftc, generates AppIcon.icns, ad-hoc signs
│   └── Sources/
│       ├── DewTubeApp.swift    # App lifecycle & Playback/Refresh keyboard shortcuts
│       ├── BackendManager.swift# Auto-starts/stops .venv uvicorn on 127.0.0.1:8765
│       ├── DewTubeStore.swift  # App state, cross-playlist selection, SSE client, retries
│       ├── AudioPreviewPlayer.swift # AVPlayer mini player + friendly error probe
│       ├── ThemeManager.swift  # Obsidian / Midnight / Daylight themes & spotlight hover
│       ├── APIClient.swift / Models.swift / ImageCache.swift
│       └── Views/              # ContentView.swift, TrackListView.swift, Sheets.swift
├── dewtube/
│   ├── main.py                 # FastAPI app factory, REST endpoints, SSE /api/events, lazy `app`
│   ├── config.py               # AppSettings (~/.dewtube/settings.json) & DEWTUBE_* env vars
│   ├── db.py                   # SQLite WAL store (albums_cache, tracks, overrides, jobs)
│   ├── browser_cookies.py      # 10-browser cookie extraction & ephemeral download Netscape cookies
│   ├── ytmusic_service.py      # YTMusic client, account switcher, playlists/LM, album cache
│   ├── downloader.py           # yt-dlp[default,deno] download & FFmpeg MP3/M4A transcoding
│   ├── artwork_and_tags.py     # 500x500 Baseline JPEG cover art normalization & ID3v2.3 / MP4 tagging
│   ├── preview.py              # Range-aware audio preview proxy & LRU preview cache
│   ├── rockbox_sync.py         # Volume detection, Rockbox sync, dot_clean -m, diskutil eject
│   ├── apple_ipod_sync.py      # pygpod Stock Apple iTunesDB/ArtworkDB sync + backups
│   ├── sanitize.py             # FAT32/Rockbox NFC & 260-byte MAX_PATH filename sanitization
│   ├── job_runner.py           # Single-active-job worker, auto-routing, post-edit re-tagging
│   └── static/                 # Legacy local web UI (index.html, app.js, styles.css, logo)
└── tests/                      # 8 pytest modules (34 automated tests)
```

---

## Requirements & Quick Start

### Prerequisites

- **macOS** (Apple Silicon `arm64-apple-macosx26.0` for `DewTube.app`; macOS `/usr/sbin/dot_clean`, `/usr/sbin/diskutil`, and `/usr/sbin/ioreg` for iPod volume management)
- **Python `>=3.11`** (tested with Python 3.13 in `.venv`)
- **Homebrew FFmpeg** (`brew install ffmpeg`)
- Python packages from `requirements.txt` (including `yt-dlp[default,deno]` and `pygpod`)

If `.venv` is not set up yet, `./DewTube.command` bootstraps `.venv` and runs `pip install -r requirements.txt` automatically, or you can create it manually:

```bash
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt
```

### Option A: Native macOS App (`DewTube.app`)

1. Build the `.app` bundle (requires Command Line Tools with `MacOSX26.5.sdk` and `.venv` Pillow):
   ```bash
   ./macos/build_app.sh
   ```
2. Launch **`DewTube.app`** from Finder or Terminal (`open DewTube.app`).
3. On launch, `BackendManager` checks `http://127.0.0.1:8765/api/status`. If no server is running, it spawns `.venv/bin/uvicorn dewtube.main:app --host 127.0.0.1 --port 8765` automatically, writes backend logs to `~/.dewtube/backend.log`, and terminates owned child processes when `DewTube.app` quits.

### Option B: Browser / Legacy Local Web UI

1. Double-click **`DewTube.command`** in Finder or run:
   ```bash
   ./DewTube.command
   ```
2. The script bootstraps `.venv` if needed, starts FastAPI on `http://127.0.0.1:${DEWTUBE_PORT:-8765}`, and opens your default browser automatically.

---

## Core Workflow & Key Capabilities

### 1. YouTube Music Authentication & Account Switching
- **1-Click Browser Connect**: Extracts `music.youtube.com` session cookies across 10 macOS browsers — **Dia**, **Arc**, **Google Chrome**, **Brave**, **Microsoft Edge**, **Chromium**, **Vivaldi**, **Opera**, **Firefox**, and **Safari** — saving `~/.dewtube/browser.json` with `0600` permissions.
- **Google Account Switcher**: Probes `x-goog-authuser` slots `0`–`4` so you can switch between brand/personal YouTube Music channels in one click (and auto-selects a non-empty slot on initial browser connect).
- **DevTools Fallback**: Accepts pasted `Copy as cURL`, raw HTTP/1.1 or HTTP/2 request headers, or JSON header objects in the Auth sheet/modal.

### 2. Library Discovery, Album Enrichment & Persistent Queue
- Loads all library playlists plus **Liked Music (`LM`)** and caches `get_album` canonical album metadata in SQLite (`albums_cache`, 30-day TTL).
- In `DewTube.app`, selections persist across playlist switches (`playlist_video_ids`) so you can mix whole checked playlists with individual tracks from other playlists and review everything grouped by playlist in the **Selected Queue** sheet.

### 3. Audio Transcoding, Cover Art & Metadata Editor
- **Audio Formats**: **MP3** via `libmp3lame` (`v0` VBR default or `320k` CBR) or **M4A** via Apple CoreAudio `aac_at` at `256k` (`-movflags +faststart -f ipod`, falling back to built-in `aac`), resampled to `44.1 kHz` stereo.
- **Download Cookie Safety**: Audio downloads and previews stay cookie-free by default (`use_browser_cookies_for_downloads: false`). Enabling it writes an ephemeral `0600` Netscape `cookies.txt` per operation and deletes it immediately afterward.
- **500×500 Baseline JPEG Artwork**: Normalizes all embedded and `cover.jpg` artwork (including uploads up to `12 MB`) to non-progressive `500×500` RGB Baseline JPEG (`SOF0`, `subsampling=0`) with `center_crop` or `pad_square` framing.
- **Pre- & Post-Download Editor**: Edit title, artist, album artist, album, track/total tracks, disc/total discs, year, and cover URL/upload, with **Clean Title**, **Split Artist - Title**, live Rockbox path preview, and **Reset to Original**. Editing an already-downloaded song re-tags existing Mac/iPod/sibling-format files without re-downloading from YouTube.

### 4. Audio Preview & Mini Player
- Hover any track thumbnail and click Play to open the floating **Mini Player** (`AVPlayer` streaming `/api/preview/{video_id}.m4a` in `DewTube.app`, or HTML5 `<audio>` + YouTube IFrame fallback in the web UI).
- Supports HTTP `206` Range requests, local Mac / preview-cache / iPod fast-paths, Now Playing toolbar pill, keyboard shortcuts (`Space` Play/Pause, `⌘→` Next Track, `⌘←` Previous Track, `⌘R` Refresh iPod & Status), and actionable bot-check / Premium error messages.

### 5. Dual-Mode & Auto-Routed iPod Sync
- **`rockbox` mode**:
  - Tracks: `/Music/<Artist>/<Album>/<Track> - <Title>.<mp3|m4a>` (or `<Disc>-<Track> - <Title>.<ext>` for multi-disc albums; omitted when track number is unset).
  - Artwork: `500×500` Baseline `cover.jpg` in each album folder plus embedded `ID3v2.3 APIC` / MP4 `covr`.
  - Playlists: UTF-8 (no BOM) `/Playlists/<Playlist Name>.m3u8` with root-relative `/Music/...` paths.
  - FAT32 hygiene & safety: NFC Unicode + Rockbox 260-byte `MAX_PATH` sanitization, `4 MB` free-space precheck, atomic `.dewtube_tmp_*` writes, foreign-file preservation, `/usr/sbin/dot_clean -m`, and `diskutil eject`.
- **`apple_db` mode (Stock Apple OS)**:
  - Uses `pygpod` (`dewtube/apple_ipod_sync.py`) to write tracks, `ArtworkDB` covers, and playlists directly into `iPod_Control/iTunes/iTunesDB` without erasing existing songs/playlists.
  - Automatically backs up `iTunesDB`, `iTunesCDB`, `ArtworkDB`, and `SysInfo` to `~/.dewtube/backups/ipod_YYYYMMDD-HHMMSS/` before any modification.
- **`both` & Auto-Routing**:
  - Set `sync_target` to `"both"` for dual-boot iPods with both `.rockbox` and `iTunesDB`.
  - When a mounted iPod has `iPod_Control/iTunes/iTunesDB` and no `.rockbox` folder, DewTube automatically routes sync jobs to `apple_db`.

### 6. Native `DewTube.app` UX & Batch Recovery
- Choose from **Obsidian**, **Midnight**, and **Daylight** themes with blurred album-art ambient glow and cursor-tracking row spotlight hover.
- The bottom sync dock stays scoped to the current session (never reopening stale prior-launch jobs) and opens **Sync Details** with clickable `<N> songs`, `<N> succeed`, and `<N> failed` filters plus single-track and batch retry.

---

## Configuration & Environment Variables

### Persisted Settings (`~/.dewtube/settings.json`)

| Key | Allowed Values | Default | Description |
| :--- | :--- | :--- | :--- |
| `audio_format` | `"mp3"` \| `"m4a"` | `"mp3"` | Output audio format for Mac & iPod sync |
| `mp3_quality` | `"v0"` \| `"320k"` | `"v0"` | `libmp3lame` quality (`-q:a 0` VBR or `320 kbps` CBR) |
| `storage_mode` | `"keep_mac_copy"` \| `"cleanup_after_transfer"` | `"keep_mac_copy"` | Keep local Mac copy or remove after verified iPod transfer |
| `mac_library_dir` | Path string | `~/Music/DewTube` | Local offline music library folder |
| `thumbnail_crop_mode` | `"center_crop"` \| `"pad_square"` | `"center_crop"` | Square framing mode for non-square artwork |
| `sync_target` | `"rockbox"` \| `"apple_db"` \| `"both"` | `"rockbox"` | iPod sync target (auto-routed to `apple_db` if only `iTunesDB` exists) |
| `use_browser_cookies_for_downloads` | `true` \| `false` | `false` | Pass ephemeral `0600` cookies from `browser.json` to `yt-dlp` |
| `ipod_mount_override` | Path string \| `null` | `null` | Explicit mount path override instead of scanning `/Volumes` |

### Environment Variables

| Variable | Default | Purpose |
| :--- | :--- | :--- |
| `DEWTUBE_DATA_DIR` | `~/.dewtube` | App state directory (`settings.json`, `browser.json`, `dewtube.db`, `staging/`, `artwork_cache/`, `backups/`, `backend.log`). Created lazily when the app starts, not on module import. |
| `DEWTUBE_MAC_LIBRARY_DIR` | `~/Music/DewTube` | Overrides default `mac_library_dir`. |
| `DEWTUBE_PORT` | `8765` | Port used by `./DewTube.command` (`DewTube.app` connects to `127.0.0.1:8765`). |
| `DEWTUBE_FFMPEG_BIN` | Auto-detected | Explicit path to `ffmpeg` (checked before `/opt/homebrew/bin/ffmpeg`, `/usr/local/bin/ffmpeg`, `PATH`). |
| `DEWTUBE_DENO_BIN` | Auto-detected | Explicit path to `deno` (checked before `.venv/bin/deno`, `PATH`). |

---

## API Overview

The FastAPI server (`dewtube/main.py`) exposes the following endpoints on `http://127.0.0.1:8765`:

| Method | Endpoint | Purpose |
| :--- | :--- | :--- |
| `GET` | `/` | Serve legacy local web UI (`dewtube/static/index.html`) |
| `GET` | `/api/status` | Auth state, connected account, FFmpeg/Deno readiness, iPod detection, settings, active/latest job |
| `GET` | `/api/auth/browsers` | List 10 supported macOS browsers and local profile availability |
| `POST` | `/api/auth/browser` | Extract cookies from selected browser and save `browser.json` (`0600`) |
| `GET` | `/api/auth/accounts` | Probe `x-goog-authuser` slots `0`–`4` for connected Google accounts |
| `POST` | `/api/auth/account` | Switch active Google account slot (`x-goog-authuser`) |
| `POST` | `/api/auth/headers` | Parse DevTools cURL, raw HTTP headers, or JSON and save verified `browser.json` |
| `DELETE` | `/api/auth` | Disconnect YouTube Music and remove `browser.json` |
| `GET` | `/api/playlists` | List library playlists plus Liked Music (`LM`) |
| `GET` | `/api/playlists/{playlist_id}` | Fetch playlist tracks (`?enrich_albums=false\|true`) with status badges & overrides |
| `GET` | `/api/tracks/{video_id}/metadata` | Get saved metadata overrides for a track |
| `PUT` | `/api/tracks/{video_id}/metadata` | Replace metadata overrides for a track |
| `PATCH` | `/api/tracks/{video_id}/metadata` | Merge partial metadata overrides for a track |
| `DELETE` | `/api/tracks/{video_id}/metadata` | Reset/delete metadata overrides for a track |
| `POST` | `/api/artwork/upload` | Normalize uploaded base64 image (max `12 MB`) to `500×500` Baseline JPEG |
| `GET` | `/api/artwork/{filename}` | Serve cached `500×500` JPEG artwork (`<sha256>.jpg`) |
| `POST` | `/api/settings` | Partially update `settings.json` and re-detect iPod |
| `POST` | `/api/jobs/start` | Start `download_mac` or `sync_ipod` job (`playlist_ids`, optional `video_ids` / `playlist_video_ids`) |
| `POST` | `/api/jobs/cancel` | Request cooperative cancellation of active job |
| `GET` | `/api/jobs/latest` | Return `active_job_id` and latest persisted job |
| `GET` | `/api/jobs/{job_id}` | Fetch a job snapshot and per-item status (`404` if missing) |
| `GET`, `HEAD` | `/api/preview/{video_id}` | Range-aware audio preview stream (optional `.m4a`/`.mp3`/`.mp4`/`.wav`/`.ogg` suffix) |
| `POST` | `/api/ipod/eject` | Run `dot_clean -m` on `/Music` & `/Playlists` and eject via `diskutil eject` |
| `GET` | `/api/events` | Server-Sent Events (`connected`, `job_started`, `track_progress`, `track_failed`, `job_finished`) |

---

## Running Tests

Run the full automated suite (34 tests across 8 modules):

```bash
.venv/bin/pytest -v
```

| Test Module | Coverage |
| :--- | :--- |
| `tests/test_api_and_auth.py` | Header/cURL parsing, `AuthType.BROWSER`, end-to-end API auth/job pipelines, lazy `dewtube.main:app` import |
| `tests/test_apple_ipod_sync.py` | Stock Apple `iTunesDB` detection via `pygpod`, timestamped backups, track/artwork/playlist sync & deduplication |
| `tests/test_artwork_and_tags.py` | `500×500` Baseline JPEG normalization (`center_crop`/`pad_square`), caching, MP3 ID3v2.3 & M4A MP4 tagging |
| `tests/test_browser_cookies.py` | Cookie domain filtering, 10-browser discovery (including Dia & Arc), expired-session detection & `401` handling |
| `tests/test_metadata_edit.py` | Metadata validation/XSS/path guards, pre/post-download edits, case-only renames, sibling sync, Deno V8 DOM tests |
| `tests/test_preview.py` | Video ID validation, direct HTTP & HLS fallback extraction, Range `206`/`416`/`HEAD` proxy, `403` refresh, Deno V8 DOM tests |
| `tests/test_rockbox_sync.py` | Volume detection, deduplicated sync, `cleanup_after_transfer`, storage precheck, foreign-file safety, TCC `PermissionError` |
| `tests/test_sanitize.py` | FAT32 illegal/control char stripping, dot/space trimming, NFD→NFC normalization, DOS device guards, 260-byte path caps |

## Disclaimer

DewTube is a personal, open-source offline backup tool for music you have the right to access. It is not affiliated with, endorsed by, or sponsored by Apple or YouTube / Google. Licensed under the [MIT License](LICENSE).
