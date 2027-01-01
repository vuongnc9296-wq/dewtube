# DewTube Features

DewTube pairs a native macOS SwiftUI Liquid Glass desktop app (`DewTube.app`) and legacy local web UI with a local Python 3.13 FastAPI backend to download YouTube Music libraries offline and sync them to Rockbox, Stock Apple OS (`iTunesDB`), or Dual-Boot iPods. For setup instructions, configuration details, and the REST/SSE API reference, see [`README.md`](README.md).

## Feature Matrix

### Native macOS App (`DewTube.app`) & Local Web UI

| Feature | Implementation & Details | Target Surface |
| :--- | :--- | :--- |
| **Native Liquid Glass Desktop App** | SwiftUI app built with `macos/build_app.sh` (`arm64-apple-macosx26.0`, bundle ID `local.dewtube.mac`) using macOS 26/27 Liquid Glass (`.glassEffect`, `.buttonStyle(.glass)`, `.buttonStyle(.glassProminent)`, `ToolbarSpacer`) and programmatic `AppIcon.icns` | `DewTube.app` (`macos/Sources/`) |
| **Managed Backend Lifecycle** | `BackendManager.swift` checks `GET /api/status` on `127.0.0.1:8765`, auto-spawns `.venv/bin/uvicorn dewtube.main:app` with Homebrew `PATH`, logs to `~/.dewtube/backend.log`, and terminates owned backend processes on quit | `DewTube.app` (`BackendManager.swift`) |
| **Themes & Ambient Backdrop** | 3 selectable themes persisted in `UserDefaults` (`Obsidian`, `Midnight`, `Daylight`) paired with blurred album-art ambient color bleed (`DewTubeBackdropView`) | `DewTube.app` (`ThemeManager.swift`) |
| **Cursor-Tracking Spotlight Hover** | Continuous `UnitPoint` radial spotlight gradient (`CursorSpotlightBackground`) following pointer movement over track rows, plus inline `On iPod` / `On Mac` / `Not synced` / `Edited` badges | `DewTube.app` (`TrackListView.swift`) |
| **Unified Toolbar Controls** | `IpodStatusCapsule` (live status dot, volume name, `ROCKBOX` / `APPLE DB` / `DUAL` badge, free space, refresh, safe eject), `NowPlayingToolbarPill`, `MP3`/`M4A` & `Keep`/`Clean` segmented pickers, Settings, and Account button | `DewTube.app` (`ContentView.swift`) |
| **Legacy Local Web UI** | Browser UI served at `/` and `/static` (`dewtube/static/`) launched via `./DewTube.command` with playlists, metadata editor, HTML5 `<audio>` + YouTube IFrame fallback player, and live sync drawer | Browser UI (`dewtube/static/`) |

### Authentication & Multi-Account Support

| Feature | Implementation & Details | Target Surface |
| :--- | :--- | :--- |
| **1-Click Browser Cookie Extraction** | Extracts `music.youtube.com` / `.youtube.com` / `.google.com` cookies from 10 macOS browsers (`dia`, `arc`, `chrome`, `brave`, `edge`, `chromium`, `vivaldi`, `opera`, `firefox`, `safari`) via custom Dia/Arc Chromium decryptors and `yt_dlp` extractors | `DewTube.app`, Browser UI, `GET /api/auth/browsers`, `POST /api/auth/browser` |
| **Google Account Switcher** | Probes `x-goog-authuser` slots `0`–`4`, deduplicates `(accountName, channelHandle)`, displays profile avatars and playlist counts, auto-selects the non-empty slot on initial browser connect, and switches slots cleanly | `DewTube.app`, Browser UI, `GET /api/auth/accounts`, `POST /api/auth/account` |
| **cURL / Raw Headers Fallback** | Parses DevTools `Copy as cURL` (including ANSI-C `$'...'` strings and line continuations), raw HTTP/1.1 & HTTP/2 headers, or JSON objects; computes `SAPISIDHASH` and stores `~/.dewtube/browser.json` (`0600`) with automatic rollback on failed verification | `DewTube.app`, Browser UI, `POST /api/auth/headers` |
| **Session Expiry & Disconnect** | Detects sign-in prompts (`is_session_expired_error`) to return HTTP `401` on `/api/playlists*` and clears `~/.dewtube/browser.json` on `DELETE /api/auth` | Backend, `DewTube.app`, Browser UI |

### Library Discovery, Caching & Selection

| Feature | Implementation & Details | Target Surface |
| :--- | :--- | :--- |
| **Playlists & Liked Music (`LM`)** | Fetches `get_library_playlists(limit=None)`, normalizes `VL`-prefixed IDs, always includes Liked Music (`LM`), and upgrades artwork URLs to `=w600-h600-l90-rj` | `DewTube.app`, Browser UI, `GET /api/playlists` |
| **SQLite Album Enrichment Cache** | `get_album` enrichment persists canonical album title, `album_artist`, `year`, `total_tracks`, `cover_url`, and per-track `trackNumber` in SQLite `albums_cache` with a 30-day TTL | Backend (`db.py`, `ytmusic_service.py`), `GET /api/playlists/{playlist_id}?enrich_albums=true` |
| **Cross-Playlist Selection & Queue** | Preserves checked tracks across playlist navigation (`selectedTracksByPlaylist`), shows sidebar per-playlist count pills, sends `playlist_video_ids` per-playlist filters on job start, and groups queued items in `SelectedQueueSheet` (`Whole Playlist` or individual tracks) | `DewTube.app` (`DewTubeStore.swift`, `SelectedQueueSheet`) |

### Audio Download, Transcoding & Cookie Safety

| Feature | Implementation & Details | Target Surface |
| :--- | :--- | :--- |
| **YouTube Audio Extraction** | `yt-dlp[default,deno]` extracts `bestaudio/best` with Deno JS runtime resolution (`find_deno_binary`), retries (`3`), and batch pacing (`2–4s` sleep) | Backend (`downloader.py`, `config.py`) |
| **Opt-In Ephemeral Download Cookies** | Downloads and previews run cookie-free by default (`use_browser_cookies_for_downloads: false`); when enabled, creates a temporary `0600` Netscape `cookies.txt` from `browser.json` and deletes it in a `finally` block | `DewTube.app` (`SettingsSheet`), Backend (`browser_cookies.py`) |
| **Rockbox/iPod Audio Transcoding** | Homebrew FFmpeg strips video/source metadata (`-vn -map_metadata -1`) and resamples to `44.1 kHz` stereo: **MP3** via `libmp3lame` (`v0` VBR or `320k` CBR) and **M4A** via Apple CoreAudio `aac_at` (`256k`, `-movflags +faststart -f ipod`) with automatic `aac` fallback | `DewTube.app`, Browser UI, Backend (`downloader.py`) |

### Cover Art & Metadata Editor

| Feature | Implementation & Details | Target Surface |
| :--- | :--- | :--- |
| **`500×500` Baseline JPEG Cover Art** | EXIF-transposes images, composites alpha channels onto dark `#0C0C0E`, squares via `center_crop` or `pad_square`, resizes with Lanczos to `500×500`, and writes non-progressive Baseline RGB JPEG (`SOF0`, `subsampling=0`) with vinyl placeholder fallback | Backend (`artwork_and_tags.py`), `POST /api/artwork/upload`, `GET /api/artwork/{filename}` |
| **Strict ID3v2.3 & MP4 Tagging** | Strips stray APEv2 tags on MP3 and writes strict ID3v2.3 (`TIT2`, `TPE1`, `TPE2`, `TALB`, `TRCK`, `TPOS`, `TYER`, `COMM`, `APIC` type `3`); writes MP4 atoms (`\xa9nam`, `\xa9ART`, `aART`, `\xa9alb`, `trkn`, `disk`, `\xa9day`, `covr`) on M4A | Backend (`artwork_and_tags.py`) |
| **Pre- & Post-Download Metadata Editor** | Edits 10 fields (`title`, `artist`, `album_artist`, `album`, `track_number`, `total_tracks`, `disc_number`, `total_discs`, `year`, `cover_url`), supports local image upload (up to `12 MB`), live Rockbox path preview, **Clean Title**, **Split Artist - Title**, and **Reset to Original** | `DewTube.app` (`MetadataEditorSheet`), Browser UI, `/api/tracks/{video_id}/metadata` |
| **Zero-Redownload Post-Edit Sync** | Updating metadata on an already-downloaded track re-tags from existing Mac or iPod audio files, updates sibling format (`mp3`/`m4a`) copies, updates `cover.jpg`, handles case-only renames on APFS/FAT32, and prunes stale files/empty folders | Backend (`job_runner.py`) |

### Audio Preview & Mini Player

| Feature | Implementation & Details | Target Surface |
| :--- | :--- | :--- |
| **Thumbnail Hover Preview & Mini Player** | Hovering any track thumbnail reveals a Play/Pause button that launches the floating Mini Player with scrubber, prev/next track, auto-advance, `+ Select` / `✓ Selected`, quick Edit Metadata, and Now Playing toolbar pill | `DewTube.app` (`AudioPreviewPlayer.swift`, `ContentView.swift`), Browser UI |
| **Range-Aware Preview Streaming** | `/api/preview/{video_id}[.m4a]` resolves local Mac copy → LRU disk preview cache (`max_files=16`) → mounted iPod file → YouTube progressive M4A / HLS fallback, supporting HTTP `206` / `416` / `HEAD`, concurrent extraction coalescing, and `401`/`403` URL auto-refresh | Backend (`preview.py`, `main.py`) |
| **Keyboard Shortcuts & Friendly Errors** | Menu/keyboard shortcuts (`Space` Play/Pause, `⌘→` Next Track, `⌘←` Previous Track, `⌘R` Refresh iPod & Status) plus Range `bytes=0-1` probe to show actionable bot-check / Music Premium hints instead of raw `AVPlayer` errors | `DewTube.app` (`DewTubeApp.swift`, `AudioPreviewPlayer.swift`) |

### iPod Detection, Sync Modes & Safety Guarantees

| Feature | Implementation & Details | Target Surface |
| :--- | :--- | :--- |
| **Hardware & Mount Detection** | Combines `/usr/sbin/ioreg`, `/usr/sbin/diskutil list -plist`, and `/Volumes` (or `ipod_mount_override`) to detect `.rockbox` (`has_rockbox_dir`) and `iPod_Control/iTunes/iTunesDB` (`has_itunes_db`), handling macOS TCC `PermissionError` gracefully | Backend (`rockbox_sync.py`) |
| **Rockbox Sync Mode (`rockbox`)** | Writes `/Music/<Artist>/<Album>/<Track> - <Title>.<ext>` (with `<Disc>-<Track>` on multi-disc albums), `cover.jpg`, UTF-8 (no BOM) `/Playlists/<Playlist>.m3u8`, and runs `/usr/sbin/dot_clean -m` before `diskutil eject` | Backend (`rockbox_sync.py`, `sanitize.py`), `POST /api/ipod/eject` |
| **Stock Apple OS Mode (`apple_db`)** | Uses `pygpod` (`sync_tracks_to_apple_ipod`) to back up `iTunesDB`, `iTunesCDB`, `ArtworkDB`, and `SysInfo` under `~/.dewtube/backups/ipod_YYYYMMDD-HHMMSS/`, deduplicate by `(title, artist, album)`, copy audio, embed `ArtworkDB` covers, and update playlists non-destructively | Backend (`apple_ipod_sync.py`) |
| **Dual-Boot (`both`) & Auto-Routing** | Supports syncing both Rockbox files and Stock Apple `iTunesDB` in one pass (`sync_target: "both"`); automatically routes `sync_target` to `"apple_db"` when a connected iPod has `iTunesDB` and no `.rockbox` directory | `DewTube.app` (`SettingsSheet`), Backend (`job_runner.py`) |
| **FAT32 Sanitization & Non-Destructive Safety** | Enforces NFC Unicode, strips illegal/control chars and trailing dots/spaces, guards DOS device names (`CON`, `PRN`, etc.), caps path depth under Rockbox's 260-byte `MAX_PATH`, pre-checks `4 MB` free-space margin, uses atomic `.dewtube_tmp_*` writes, never overwrites foreign iPod files, and verifies iPod file size before `cleanup_after_transfer` | Backend (`sanitize.py`, `rockbox_sync.py`, `job_runner.py`) |

### Batch Jobs, Observability & Testing

| Feature | Implementation & Details | Target Surface |
| :--- | :--- | :--- |
| **Single-Active-Job SSE Runner** | Persists jobs and per-track items in SQLite (`jobs`, `job_items`), enforces single active job (`409` on conflict), supports cooperative cancellation, and streams live SSE events (`/api/events`), including `job_finalizing` progress during Apple `iTunesDB` writes | Backend (`job_runner.py`, `apple_ipod_sync.py`, `db.py`, `main.py`) |
| **iPod Storage Inspector (`⌘I`)** | Read-only live diagnostic sheet (toolbar `ⓘ` button / `⌘I`) scanning `iPod_Control/Music/` file counts, `iTunesDB` size/tracks/playlists, `ArtworkDB` `.ithmb` files, `SysInfo` status, and active job progress | `DewTube.app` (`IpodInspectorSheet`), `GET /api/ipod/inspect` |
| **Session-Only Sync Dock & Details Sheet** | Bottom dock appears only for active selections or current-session jobs (never reopens old sessions), shows `Writing iPod DB` live finalization progress, and opens `SyncDetailsSheet` with clickable `<N> songs` / `<N> succeed` / `<N> failed` filters plus single-track and batch retry | `DewTube.app` (`ContentView.swift`, `Sheets.swift`) |
| **Automated Test Suite** | 8 pytest modules (34 tests) verifying auth/API pipelines, `pygpod` `iTunesDB` sync + backups, `500×500` Baseline JPEG & ID3v2.3/MP4 tagging, 10-browser cookie extraction, metadata editing + Deno V8 DOM tests, Range preview streaming, Rockbox safety, and FAT32 path sanitization | `tests/` (`.venv/bin/pytest -v`) |
