"""Tests for audio preview endpoint (/api/preview/{video_id}), stream caching/Range proxy, and Mini Player UI."""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from dewtube.config import find_deno_binary
from dewtube.main import create_app
from dewtube.preview import (
    InvalidVideoIdError,
    PreviewSource,
    PreviewUnavailableError,
    _prune_preview_cache,
    extract_youtube_preview_source,
    guess_audio_media_type,
    validate_video_id,
)
from tests.test_api_and_auth import FakeYTMusicClient


def test_validate_video_id_and_media_type_helpers() -> None:
    assert validate_video_id("dQw4w9WgXcQ") == "dQw4w9WgXcQ"
    assert validate_video_id("  vid_omt-123  ") == "vid_omt-123"

    for bad in ("", "  ", "ab", "../secret", "foo/bar", "vid with space", "bad$id", "x" * 65):
        with pytest.raises(InvalidVideoIdError):
            validate_video_id(bad)

    assert guess_audio_media_type("m4a") == "audio/mp4"
    assert guess_audio_media_type(".mp3") == "audio/mpeg"
    assert guess_audio_media_type("webm", "opus") == "audio/webm"
    assert guess_audio_media_type("", "mp4a.40.2") == "audio/mp4"
    assert guess_audio_media_type("ogg") == "audio/ogg"
    assert guess_audio_media_type("wav") == "audio/wav"


def test_extract_youtube_preview_source_direct_http_and_hls_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cache_dir = tmp_path / "previews"
    future_exp = int(time.time()) + 3600

    calls: list[str] = []

    class FakeYDL:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts
            assert opts.get("cookiefile") is None
            assert opts.get("noplaylist") is True

        def __enter__(self) -> FakeYDL:
            return self

        def __exit__(self, *args: Any) -> None:
            return None

        def extract_info(self, url: str, download: bool = False) -> dict[str, Any]:
            assert download is False
            calls.append(url)
            if "vid_direct_m4a" in url:
                return {
                    "url": f"https://rr1.googlevideo.com/videoplayback?expire={future_exp}&itag=140",
                    "protocol": "https",
                    "ext": "m4a",
                    "acodec": "mp4a.40.2",
                    "http_headers": {
                        "User-Agent": "TestYTClient/1.0",
                        "Accept-Encoding": "gzip",
                        "Host": "rr1.googlevideo.com",
                    },
                }
            if "vid_direct_webm" in url:
                return {
                    "url": "https://rr2.googlevideo.com/videoplayback?itag=251",
                    "protocol": "https",
                    "ext": "webm",
                    "acodec": "opus",
                    "http_headers": {"User-Agent": "TestYTClient/1.0"},
                }
            if "vid_hls_only" in url:
                return {
                    "url": "https://manifest.googlevideo.com/api/manifest/hls_playlist/id/vid_hls_only/file/index.m3u8",
                    "protocol": "m3u8_native",
                    "ext": "mp4",
                }
            raise RuntimeError("Video unavailable")

    monkeypatch.setattr("dewtube.preview.yt_dlp.YoutubeDL", FakeYDL)

    dl_calls: list[str] = []

    def _fake_download(
        video_id: str,
        staging_dir: Path,
        *,
        on_progress: Any = None,
        cancel_event: Any = None,
        enable_pacing_sleep: bool = True,
    ) -> Path:
        assert enable_pacing_sleep is False
        dl_calls.append(video_id)
        work = staging_dir / f"dl-{video_id}-tmp"
        work.mkdir(parents=True, exist_ok=True)
        out = work / "raw.m4a"
        out.write_bytes(b"FAKE_M4A_AUDIO_PAYLOAD")
        return out

    monkeypatch.setattr("dewtube.preview.download_youtube_audio_stream", _fake_download)

    # 1. Direct progressive M4A URL
    src_m4a = extract_youtube_preview_source("vid_direct_m4a", cache_dir)
    assert src_m4a.origin == "stream"
    assert src_m4a.local_path is None
    assert src_m4a.media_type == "audio/mp4"
    assert src_m4a.http_headers == {"User-Agent": "TestYTClient/1.0"}
    assert abs(src_m4a.expires_at - (future_exp - 60.0)) < 2.0
    assert src_m4a.is_fresh()

    # 2. Direct progressive WebM/Opus URL
    src_webm = extract_youtube_preview_source("vid_direct_webm", cache_dir)
    assert src_webm.media_type == "audio/webm"
    assert src_webm.is_fresh()

    # 3. HLS-only stream falls back to cached local file, and second call hits disk cache directly
    src_hls1 = extract_youtube_preview_source("vid_hls_only", cache_dir)
    assert src_hls1.origin == "cache"
    assert src_hls1.local_path is not None and src_hls1.local_path.is_file()
    assert src_hls1.local_path.read_bytes() == b"FAKE_M4A_AUDIO_PAYLOAD"
    assert len(dl_calls) == 1
    calls_before = len(calls)

    src_hls2 = extract_youtube_preview_source("vid_hls_only", cache_dir)
    assert src_hls2.origin == "cache"
    assert src_hls2.local_path == src_hls1.local_path
    assert len(calls) == calls_before  # yt-dlp not called again when disk cache exists!

    # 4. Unavailable video raises PreviewUnavailableError
    with pytest.raises(PreviewUnavailableError):
        extract_youtube_preview_source("vid_missing", cache_dir)

    # 5. LRU cache pruning keeps at most max_files
    for idx in range(20):
        f = cache_dir / f"vid_extra_{idx:02d}.m4a"
        f.write_bytes(b"audio")
    _prune_preview_cache(cache_dir, max_files=16)
    remaining = [p for p in cache_dir.iterdir() if p.is_file()]
    assert len(remaining) == 16


@pytest.mark.asyncio
async def test_preview_endpoint_local_ipod_range_proxy_cache_and_403_refresh(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "data"
    volumes_root = tmp_path / "Volumes"
    ipod_mount = volumes_root / "ROCKBOX_IPOD"
    (ipod_mount / ".rockbox").mkdir(parents=True)

    # Upstream audio payload (256 deterministic bytes)
    upstream_audio = bytes(range(256))
    stale_tokens_rejected: set[str] = {"stale_tok"}
    upstream_requests: list[tuple[str, str, str | None, str | None]] = []

    def _mock_upstream_handler(request: httpx.Request) -> httpx.Response:
        token = request.url.params.get("token")
        range_hdr = request.headers.get("range")
        ua = request.headers.get("user-agent")
        upstream_requests.append((request.method, str(request.url), range_hdr, ua))

        if request.url.params.get("fail") == "500":
            return httpx.Response(500, content=b"Upstream error")

        if token in stale_tokens_rejected:
            return httpx.Response(403, content=b"Expired signature")

        total = len(upstream_audio)
        if range_hdr and range_hdr.startswith("bytes="):
            spec = range_hdr[len("bytes=") :]
            start_str, _, end_str = spec.partition("-")
            start = int(start_str) if start_str else 0
            end = int(end_str) if end_str else total - 1
            if start >= total:
                return httpx.Response(
                    416,
                    headers={
                        "Content-Type": "audio/mp4",
                        "Content-Range": f"bytes */{total}",
                    },
                )
            end = min(end, total - 1)
            chunk = upstream_audio[start : end + 1]
            headers = {
                "Content-Type": "audio/mp4",
                "Accept-Ranges": "bytes",
                "Content-Range": f"bytes {start}-{end}/{total}",
                "Content-Length": str(len(chunk)),
            }
            return httpx.Response(206, headers=headers, content=b"" if request.method == "HEAD" else chunk)

        headers = {
            "Content-Type": "audio/mp4",
            "Accept-Ranges": "bytes",
            "Content-Length": str(total),
        }
        return httpx.Response(200, headers=headers, content=b"" if request.method == "HEAD" else upstream_audio)

    extractor_calls: dict[str, int] = {}
    extractor_lock = threading.Lock()

    def _fake_extractor(video_id: str, _cache_dir: Path) -> PreviewSource:
        with extractor_lock:
            count = extractor_calls.get(video_id, 0) + 1
            extractor_calls[video_id] = count
        if video_id == "vid_slow_coalesce":
            time.sleep(0.08)
            return PreviewSource(
                stream_url="https://mock.googlevideo.test/audio?token=good_tok",
                http_headers={"User-Agent": "CustomYTDLP/2.0"},
                media_type="audio/mp4",
                expires_at=time.time() + 600,
                origin="stream",
            )
        if video_id == "vid_rotating_token":
            tok = "stale_tok" if count == 1 else "fresh_tok"
            return PreviewSource(
                stream_url=f"https://mock.googlevideo.test/audio?token={tok}",
                http_headers={"User-Agent": "CustomYTDLP/2.0"},
                media_type="audio/mp4",
                expires_at=time.time() + 600,
                origin="stream",
            )
        if video_id == "vid_upstream_500":
            return PreviewSource(
                stream_url="https://mock.googlevideo.test/audio?fail=500",
                media_type="audio/mp4",
                expires_at=time.time() + 600,
                origin="stream",
            )
        if video_id == "vid_broken":
            raise PreviewUnavailableError("Video blocked in region")
        return PreviewSource(
            stream_url="https://mock.googlevideo.test/audio?token=good_tok",
            http_headers={"User-Agent": "CustomYTDLP/2.0"},
            media_type="audio/mp4",
            expires_at=time.time() + 600,
            origin="stream",
        )

    app = create_app(
        data_dir=data_dir,
        yt_factory=lambda _p: FakeYTMusicClient(),
        volumes_root=volumes_root,
        preview_extractor=_fake_extractor,
        preview_http_transport=httpx.MockTransport(_mock_upstream_handler),
    )
    container = app.state.container

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        # 1. Invalid video ID -> 400 with X-DewTube-Preview: error
        bad_resp = await client.get("/api/preview/bad$id")
        assert bad_resp.status_code == 400
        assert bad_resp.headers.get("x-dewtube-preview") == "error"

        # 2. Remote stream proxy: Safari 2-byte Range probe, then chorus seek, then HEAD
        probe = await client.get(
            "/api/preview/vid_remote1",
            headers={"Range": "bytes=0-1"},
        )
        assert probe.status_code == 206
        assert probe.headers["x-dewtube-preview"] == "stream"
        assert probe.headers["accept-ranges"] == "bytes"
        assert probe.headers["content-range"] == "bytes 0-1/256"
        assert probe.content == upstream_audio[0:2]

        seek = await client.get(
            "/api/preview/vid_remote1",
            headers={"Range": "bytes=64-127"},
        )
        assert seek.status_code == 206
        assert seek.headers["content-range"] == "bytes 64-127/256"
        assert seek.content == upstream_audio[64:128]

        head = await client.head("/api/preview/vid_remote1")
        assert head.status_code == 200
        assert head.headers["content-length"] == "256"
        assert head.content == b""

        # Extractor was called ONLY ONCE across probe + seek + HEAD, and User-Agent was forwarded!
        assert extractor_calls["vid_remote1"] == 1
        assert upstream_requests[0][3] == "CustomYTDLP/2.0"

        # Out-of-bounds Range passes 416 cleanly
        oob = await client.get(
            "/api/preview/vid_remote1",
            headers={"Range": "bytes=9999-"},
        )
        assert oob.status_code == 416

        # 3. Concurrent requests for uncached video_id coalesce into 1 extraction
        r1, r2, r3 = await asyncio.gather(
            client.get("/api/preview/vid_slow_coalesce", headers={"Range": "bytes=0-15"}),
            client.get("/api/preview/vid_slow_coalesce", headers={"Range": "bytes=16-31"}),
            client.get("/api/preview/vid_slow_coalesce", headers={"Range": "bytes=32-47"}),
        )
        assert (r1.status_code, r2.status_code, r3.status_code) == (206, 206, 206)
        assert r1.content == upstream_audio[0:16]
        assert r2.content == upstream_audio[16:32]
        assert r3.content == upstream_audio[32:48]
        assert extractor_calls["vid_slow_coalesce"] == 1

        # 4. Stale cached URL returning 403 evicts cache and retries fresh URL transparently
        # Prime cache while stale_tok is temporarily allowed, then revoke stale_tok
        stale_tokens_rejected.clear()
        first_ok = await client.get(
            "/api/preview/vid_rotating_token",
            headers={"Range": "bytes=0-7"},
        )
        assert first_ok.status_code == 206
        assert extractor_calls["vid_rotating_token"] == 1

        stale_tokens_rejected.add("stale_tok")
        refreshed = await client.get(
            "/api/preview/vid_rotating_token",
            headers={"Range": "bytes=8-15"},
        )
        assert refreshed.status_code == 206
        assert refreshed.content == upstream_audio[8:16]
        assert extractor_calls["vid_rotating_token"] == 2

        # 5. Extractor error & upstream 500 return 502 with X-DewTube-Preview: error
        err_resp = await client.get("/api/preview/vid_broken")
        assert err_resp.status_code == 502
        assert err_resp.headers.get("x-dewtube-preview") == "error"
        assert "blocked" in err_resp.json()["detail"]

        up500_resp = await client.get("/api/preview/vid_upstream_500")
        assert up500_resp.status_code == 502
        assert up500_resp.headers.get("x-dewtube-preview") == "error"

        # 6. Local Mac file fast-path (including cross-format fallback & deleted-file resilience)
        local_mp3 = tmp_path / "MacLib" / "Daft Punk" / "01 - One More Time.mp3"
        local_mp3.parent.mkdir(parents=True, exist_ok=True)
        local_mp3_bytes = b"ID3_LOCAL_MP3_BYTES_" * 10
        local_mp3.write_bytes(local_mp3_bytes)
        container.db.upsert_track(
            {
                "video_id": "vid_local_song",
                "audio_format": "mp3",
                "title": "One More Time",
                "artist": "Daft Punk",
                "album": "Discovery",
                "local_path": str(local_mp3),
                "file_size": len(local_mp3_bytes),
            }
        )
        # Even if user switched active format setting to M4A, existing local MP3 is still used!
        container.config.update({"audio_format": "m4a"})
        loc_resp = await client.get(
            "/api/preview/vid_local_song",
            headers={"Range": "bytes=0-19"},
        )
        assert loc_resp.status_code == 206
        assert loc_resp.headers["x-dewtube-preview"] == "local"
        assert loc_resp.content == local_mp3_bytes[:20]
        assert "vid_local_song" not in extractor_calls

        # If user deletes local file in Finder, endpoint gracefully falls back to remote stream!
        local_mp3.unlink()
        fallback_resp = await client.get(
            "/api/preview/vid_local_song",
            headers={"Range": "bytes=0-9"},
        )
        assert fallback_resp.status_code == 206
        assert fallback_resp.headers["x-dewtube-preview"] == "stream"
        assert fallback_resp.content == upstream_audio[:10]

        # 7. Mounted Rockbox iPod fast-path when Mac copy was cleaned up
        ipod_status = container.runner.detect_ipod()
        assert ipod_status.connected and ipod_status.ipod_id
        ipod_relpath = "/Music/Kavinsky/Night Drive/02 - Midnight.m4a"
        ipod_file = ipod_mount / Path(ipod_relpath.lstrip("/"))
        ipod_file.parent.mkdir(parents=True, exist_ok=True)
        ipod_bytes = b"M4A_ON_ROCKBOX_IPOD_" * 8
        ipod_file.write_bytes(ipod_bytes)
        container.db.record_ipod_sync(
            ipod_id=ipod_status.ipod_id,
            video_id="vid_on_ipod",
            audio_format="m4a",
            ipod_relpath=ipod_relpath,
            file_size=len(ipod_bytes),
        )
        ipod_resp = await client.get(
            "/api/preview/vid_on_ipod",
            headers={"Range": "bytes=0-19"},
        )
        assert ipod_resp.status_code == 206
        assert ipod_resp.headers["x-dewtube-preview"] == "ipod"
        assert ipod_resp.content == ipod_bytes[:20]


def test_frontend_html_ids_and_mini_player_dom_behavior_in_deno_v8(tmp_path: Path) -> None:
    project_root = Path(__file__).resolve().parent.parent
    index_html = (project_root / "dewtube" / "static" / "index.html").read_text(encoding="utf-8")
    app_js = (project_root / "dewtube" / "static" / "app.js").read_text(encoding="utf-8")
    styles_css = (project_root / "dewtube" / "static" / "styles.css").read_text(encoding="utf-8")

    # 1. Verify cache-busting query versions incremented and CSS rules present
    assert '/static/styles.css?v=9' in index_html
    assert '/static/app.js?v=8' in index_html
    assert ".track-art-play-btn" in styles_css
    assert ".mini-player" in styles_css
    assert ".has-mini-player .table-container" in styles_css

    # 2. Every static el("...") lookup in app.js must exist as id="..." in index.html
    html_ids = set(re.findall(r'\bid="([^"]+)"', index_html))
    js_el_ids = set(re.findall(r'\bel\("([^"]+)"\)', app_js))
    missing_ids = js_el_ids - html_ids
    assert not missing_ids, f"app.js references IDs missing from index.html: {missing_ids}"

    # 3. Execute actual app.js in bundled Deno V8 against a DOM harness to verify interactive flows
    deno_bin = find_deno_binary()
    assert deno_bin is not None, "Bundled Deno binary expected in .venv"

    harness_path = tmp_path / "verify_mini_player.mjs"
    harness_code = r"""
import fs from "node:fs";

const htmlText = fs.readFileSync(Deno.args[0], "utf8");
const appJsText = fs.readFileSync(Deno.args[1], "utf8");

// Lightweight DOM implementation sufficient to execute app.js end-to-end
class ClassList {
  constructor(el) { this.el = el; this.set = new Set(); }
  _syncFromAttr(str) {
    this.set = new Set((str || "").split(/\s+/).filter(Boolean));
  }
  add(...names) { for (const n of names) if (n) this.set.add(n); }
  remove(...names) { for (const n of names) this.set.delete(n); }
  contains(n) { return this.set.has(n); }
  toggle(n, force) {
    const should = force === undefined ? !this.set.has(n) : Boolean(force);
    if (should) this.set.add(n); else this.set.delete(n);
    return should;
  }
  toString() { return Array.from(this.set).join(" "); }
}

class FakeElement {
  constructor(tagName, id = "") {
    this.tagName = tagName.toUpperCase();
    this.id = id;
    this.classList = new ClassList(this);
    this.dataset = {};
    this.style = {
      props: {},
      setProperty(k, v) { this.props[k] = String(v); },
      getPropertyValue(k) { return this.props[k] || ""; },
    };
    this.attributes = new Map();
    if (id) this.attributes.set("id", id);
    this.children = [];
    this.parentElement = null;
    this.listeners = new Map();
    this._textContent = "";
    this.value = "";
    this.checked = false;
    this.indeterminate = false;
    this.disabled = false;
    this.title = "";
    // Media properties for <audio>
    this.paused = true;
    this.currentTime = 0;
    this.duration = NaN;
    this.readyState = 0;
    this.volume = 1;
    this.muted = false;
    this.playCalls = 0;
    this.pauseCalls = 0;
    this.loadCalls = 0;
  }
  get className() { return this.classList.toString(); }
  set className(v) { this.classList._syncFromAttr(v); }
  get textContent() {
    if (this.children.length === 0) return this._textContent;
    return this._textContent + this.children.map((c) => c.textContent).join("");
  }
  set textContent(v) {
    this._textContent = String(v ?? "");
    this.children = [];
  }
  get src() { return this.attributes.get("src") || ""; }
  set src(v) { this.attributes.set("src", String(v)); }
  setAttribute(k, v) {
    this.attributes.set(k, String(v));
    if (k === "id") { this.id = String(v); idRegistry.set(this.id, this); }
    if (k === "class") this.className = String(v);
  }
  getAttribute(k) { return this.attributes.has(k) ? this.attributes.get(k) : null; }
  removeAttribute(k) { this.attributes.delete(k); }
  appendChild(child) {
    child.parentElement = this;
    this.children.push(child);
    if (child.id) idRegistry.set(child.id, child);
    return child;
  }
  remove() {
    if (!this.parentElement) return;
    this.parentElement.children = this.parentElement.children.filter((c) => c !== this);
    this.parentElement = null;
  }
  addEventListener(type, fn) {
    if (!this.listeners.has(type)) this.listeners.set(type, []);
    this.listeners.get(type).push(fn);
  }
  dispatchEvent(ev) {
    ev.target = ev.target || this;
    ev.currentTarget = this;
    let stopped = false;
    ev.stopPropagation = () => { stopped = true; };
    ev.preventDefault = () => { ev.defaultPrevented = true; };
    const fns = this.listeners.get(ev.type) || [];
    for (const fn of fns) fn(ev);
    if (!stopped && ev.bubbles !== false && this.parentElement) {
      this.parentElement.dispatchEvent(ev);
    }
  }
  click() {
    if (this.disabled) return;
    if (this.tagName === "INPUT" && this.type === "checkbox") {
      this.checked = !this.checked;
      this.dispatchEvent({ type: "click", bubbles: true });
      this.dispatchEvent({ type: "change", bubbles: true });
      return;
    }
    this.dispatchEvent({ type: "click", bubbles: true });
  }
  closest(selector) {
    const parts = selector.split(",").map((s) => s.trim());
    let cur = this;
    while (cur) {
      for (const p of parts) {
        if (matchesSimple(cur, p)) return cur;
      }
      cur = cur.parentElement;
    }
    return null;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  querySelectorAll(selector) {
    const results = [];
    const walk = (node) => {
      for (const ch of node.children) {
        if (matchesChain(ch, selector)) results.push(ch);
        walk(ch);
      }
    };
    walk(this);
    return results;
  }
  getBoundingClientRect() { return { left: 0, top: 0, width: 100, height: 40 }; }
  load() {
    this.loadCalls += 1;
    if (!this.paused) {
      this.paused = true;
      queueMicrotask(() => this.dispatchEvent({ type: "pause", bubbles: false }));
    }
  }
  play() {
    this.playCalls += 1;
    this.paused = false;
    return Promise.resolve();
  }
  pause() {
    this.pauseCalls += 1;
    const wasPlaying = !this.paused;
    this.paused = true;
    if (wasPlaying) this.dispatchEvent({ type: "pause", bubbles: false });
  }
}

function matchesSimple(el, sel) {
  if (!el || !sel) return false;
  if (sel.startsWith("#")) return el.id === sel.slice(1);
  if (sel.startsWith(".")) return el.classList.contains(sel.slice(1));
  if (sel === "input[type='checkbox']") return el.tagName === "INPUT" && el.type === "checkbox";
  return el.tagName === sel.toUpperCase();
}

function matchesChain(el, selector) {
  const tokens = selector.trim().split(/\s+/);
  if (!matchesSimple(el, tokens[tokens.length - 1])) return false;
  let cur = el.parentElement;
  for (let i = tokens.length - 2; i >= 0; i--) {
    while (cur && !matchesSimple(cur, tokens[i])) cur = cur.parentElement;
    if (!cur) return false;
    cur = cur.parentElement;
  }
  return true;
}

const idRegistry = new Map();
const docRoot = new FakeElement("html");
const headEl = docRoot.appendChild(new FakeElement("head"));
const bodyEl = docRoot.appendChild(new FakeElement("body"));

// Seed all elements with id="..." from index.html preserving hidden classes & button children
const tagRe = /<([a-zA-Z0-9]+)\b([^>]*)>/g;
let m;
const byIdStack = [];
while ((m = tagRe.exec(htmlText)) !== null) {
  const tag = m[1];
  const attrs = m[2] || "";
  const idMatch = attrs.match(/\bid="([^"]+)"/);
  const clsMatch = attrs.match(/\bclass="([^"]+)"/);
  if (idMatch) {
    const elem = new FakeElement(tag, idMatch[1]);
    if (clsMatch) elem.className = clsMatch[1];
    const dataFmt = attrs.match(/\bdata-format="([^"]+)"/);
    if (dataFmt) elem.dataset.format = dataFmt[1];
    const dataSt = attrs.match(/\bdata-storage="([^"]+)"/);
    if (dataSt) elem.dataset.storage = dataSt[1];
    // Attach expected SVG icon children inside miniPlayPauseBtn & miniMuteBtn
    if (elem.id === "miniPlayPauseBtn") {
      const p = new FakeElement("svg"); p.className = "mini-icon-play"; elem.appendChild(p);
      const pa = new FakeElement("svg"); pa.className = "mini-icon-pause hidden"; elem.appendChild(pa);
      const sp = new FakeElement("span"); sp.className = "mini-spinner hidden"; elem.appendChild(sp);
    }
    if (elem.id === "miniMuteBtn") {
      const v = new FakeElement("svg"); v.className = "mini-icon-vol"; elem.appendChild(v);
      const mu = new FakeElement("svg"); mu.className = "mini-icon-muted hidden"; elem.appendChild(mu);
    }
    bodyEl.appendChild(elem);
    idRegistry.set(elem.id, elem);
  }
}

const playlistsData = {
  PL_A: {
    id: "PL_A",
    title: "French Touch",
    track_count: 3,
    thumbnail: "https://img.test/pla.jpg",
    tracks: [
      { video_id: "vid_1", is_available: true, playlist_index: 1, title: "One More Time", artist: "Daft Punk", album: "Discovery", duration_seconds: 320, on_mac: false, on_ipod: false },
      { video_id: "", is_available: false, playlist_index: 2, title: "Deleted Track", artist: "Ghost", album: "None", duration_seconds: 0 },
      { video_id: "vid_3", is_available: true, playlist_index: 3, title: "Nightcall", artist: "Kavinsky", album: "OutRun", duration_seconds: 258, on_mac: true, on_ipod: false },
    ],
  },
  PL_B: {
    id: "PL_B",
    title: "Chill Synth",
    track_count: 1,
    thumbnail: "https://img.test/plb.jpg",
    tracks: [
      { video_id: "vid_9", is_available: true, playlist_index: 1, title: "Resonance", artist: "HOME", album: "Odyssey", duration_seconds: 212, on_mac: false, on_ipod: false },
    ],
  },
};

let nextPreviewProbe = { status: 502, headers: { "x-dewtube-preview": "error" }, body: { detail: "Stream temporarily unavailable" } };

globalThis.Element = FakeElement;
globalThis.EventSource = class { addEventListener() {} close() {} };
globalThis.requestAnimationFrame = (fn) => setTimeout(fn, 0);
globalThis.setInterval = () => 1;
globalThis.clearInterval = () => {};

const storageMap = new Map();
const docListeners = new Map();
const winListeners = new Map();

globalThis.document = {
  head: headEl,
  body: bodyEl,
  activeElement: bodyEl,
  getElementById: (id) => idRegistry.get(id) || null,
  createElement: (tag) => new FakeElement(tag),
  createElementNS: (_ns, tag) => new FakeElement(tag),
  querySelector: (sel) => bodyEl.querySelector(sel),
  querySelectorAll: (sel) => bodyEl.querySelectorAll(sel),
  addEventListener: (t, fn) => {
    if (!docListeners.has(t)) docListeners.set(t, []);
    docListeners.get(t).push(fn);
  },
  dispatchEvent: (ev) => {
    for (const fn of docListeners.get(ev.type) || []) fn(ev);
  },
};

globalThis.window = {
  location: { origin: "http://127.0.0.1:8765" },
  localStorage: {
    getItem: (k) => (storageMap.has(k) ? storageMap.get(k) : null),
    setItem: (k, v) => storageMap.set(k, String(v)),
  },
  addEventListener: (t, fn) => {
    if (!winListeners.has(t)) winListeners.set(t, []);
    winListeners.get(t).push(fn);
  },
};

globalThis.fetch = async (url) => {
  const path = String(url).split("?")[0];
  if (path === "/api/status") {
    return {
      ok: true,
      status: 200,
      headers: { get: () => null },
      json: async () => ({
        authenticated: true,
        account: { name: "Test User" },
        ffmpeg_ready: true,
        deno_ready: true,
        ipod: { connected: false, message: "Offline" },
        settings: { audio_format: "mp3", mp3_quality: "v0", storage_mode: "keep_mac_copy", thumbnail_crop_mode: "center_crop", mac_library_dir: "/tmp" },
        active_job_id: null,
        latest_job: null,
      }),
    };
  }
  if (path === "/api/playlists") {
    return {
      ok: true,
      status: 200,
      headers: { get: () => null },
      json: async () => ({
        playlists: [
          { id: "PL_A", title: "French Touch", count: 3, is_liked_music: false },
          { id: "PL_B", title: "Chill Synth", count: 1, is_liked_music: false },
        ],
      }),
    };
  }
  if (path.startsWith("/api/playlists/")) {
    const plId = decodeURIComponent(path.replace("/api/playlists/", ""));
    return {
      ok: true,
      status: 200,
      headers: { get: () => null },
      json: async () => playlistsData[plId],
    };
  }
  if (path.startsWith("/api/preview/")) {
    return {
      ok: nextPreviewProbe.status >= 200 && nextPreviewProbe.status < 300,
      status: nextPreviewProbe.status,
      headers: { get: (k) => nextPreviewProbe.headers[k.toLowerCase()] || null },
      json: async () => nextPreviewProbe.body,
    };
  }
  throw new Error("Unhandled fetch: " + url);
};

// Execute app.js and trigger DOMContentLoaded
(0, eval)(appJsText);
for (const fn of docListeners.get("DOMContentLoaded") || []) {
  await fn();
}

const assert = (cond, msg) => {
  if (!cond) throw new Error("ASSERTION FAILED: " + msg);
};

// Click playlist PL_A in sidebar
const plItems = idRegistry.get("playlistList").children;
assert(plItems.length === 2, "Expected 2 playlists rendered");
plItems[0].click();
await new Promise((r) => setTimeout(r, 20));

const rows = idRegistry.get("trackTableBody").children;
assert(rows.length === 3, "Expected 3 track rows in PL_A");

// Available tracks have .track-art-play-btn; unavailable row (#2) does NOT!
const btn1 = rows[0].querySelector(".track-art-play-btn");
const btnUnavailable = rows[1].querySelector(".track-art-play-btn");
const btn3 = rows[2].querySelector(".track-art-play-btn");
assert(btn1 !== null, "Available track 1 must have hover play button");
assert(btnUnavailable === null, "Unavailable track 2 must NOT have hover play button");
assert(btn3 !== null, "Available track 3 must have hover play button");

// Mini player starts hidden
const miniPlayer = idRegistry.get("miniPlayer");
const mainContent = idRegistry.get("mainContent");
const audio = idRegistry.get("previewAudio");
assert(miniPlayer.classList.contains("hidden"), "Mini player initially hidden");

// 1. Clicking thumbnail play button opens mini player, loads /api/preview/vid_1, and does NOT select row!
btn1.click();
await new Promise((r) => setTimeout(r, 10));
assert(!miniPlayer.classList.contains("hidden"), "Mini player opened on play click");
assert(mainContent.classList.contains("has-mini-player"), "mainContent has .has-mini-player padding class");
assert(audio.src === "/api/preview/vid_1", `Expected audio.src=/api/preview/vid_1, got ${audio.src}`);
assert(!rows[0].classList.contains("selected-row"), "Clicking thumbnail play button must NOT toggle row selection");
assert(rows[0].classList.contains("playing-row"), "Active preview row highlighted with .playing-row");
assert(idRegistry.get("miniPlayerTitle").textContent === "One More Time", "Mini player shows track title");
assert(idRegistry.get("miniDuration").textContent === "5:20", "Mini player shows formatted duration");

// Simulate <audio> playing & timeupdate
audio.duration = 320;
audio.readyState = 4;
audio.dispatchEvent({ type: "loadedmetadata" });
audio.dispatchEvent({ type: "playing" });
audio.currentTime = 75;
audio.dispatchEvent({ type: "timeupdate" });
assert(idRegistry.get("miniCurrentTime").textContent === "1:15", "Scrubber time updated to 1:15");
assert(btn1.dataset.iconKind === "pause", "Active playing row thumbnail button shows pause icon");

// 2. Clicking thumbnail play button on ALREADY playing track pauses it (does not close or restart)
btn1.click();
assert(audio.paused === true, "Second click on active thumbnail button paused audio");
assert(btn1.dataset.iconKind === "play", "Paused row thumbnail button shows play icon");

// 3. Clicking "+ Select" inside mini player selects track in table & syncs 2-way!
const miniSelectBtn = idRegistry.get("miniSelectTrackBtn");
assert(!miniSelectBtn.classList.contains("hidden"), "+ Select button visible for active playlist track");
assert(idRegistry.get("miniSelectTrackText").textContent === "+ Select", "Initially + Select");
miniSelectBtn.click();
assert(rows[0].classList.contains("selected-row"), "Row 0 marked .selected-row from mini player");
assert(idRegistry.get("miniSelectTrackText").textContent === "✓ Selected", "Button flipped to ✓ Selected");

// Unselecting by clicking row body updates mini player button back to "+ Select"
rows[0].click();
assert(!rows[0].classList.contains("selected-row"), "Row 0 unselected via row click");
assert(idRegistry.get("miniSelectTrackText").textContent === "+ Select", "Button synced back to + Select");

// 4. Next button skips unavailable track (#2) and plays Nightcall (vid_3)!
assert(idRegistry.get("miniPrevBtn").disabled === true, "Prev disabled on first track");
assert(idRegistry.get("miniNextBtn").disabled === false, "Next enabled when another available track follows");
idRegistry.get("miniNextBtn").click();
await new Promise((r) => setTimeout(r, 10));
assert(audio.src === "/api/preview/vid_3", "Next skipped unavailable track and loaded vid_3");
assert(idRegistry.get("miniPlayerTitle").textContent === "Nightcall", "Mini player updated to Nightcall");
assert(!rows[0].classList.contains("playing-row") && rows[2].classList.contains("playing-row"), "Playing row indicator moved to Nightcall");

// 5. Switching to Playlist B keeps mini player open while hiding per-playlist "+ Select" button (no cross-playlist pollution!)
plItems[1].click();
await new Promise((r) => setTimeout(r, 20));
assert(!miniPlayer.classList.contains("hidden"), "Mini player stays open across playlist navigation");
assert(miniSelectBtn.classList.contains("hidden"), "+ Select hidden when viewing a different playlist");

// 6. Backend 502 error displays clean error state in mini player
audio.dispatchEvent({ type: "error" });
await new Promise((r) => setTimeout(r, 20));
assert(idRegistry.get("miniPlayerStatusBadge").textContent === "Error", "Error badge shown on 502");
assert(idRegistry.get("miniPlayerSub").textContent.includes("temporarily unavailable"), "Server error detail displayed");

// 7. Escape key closes mini player and resets audio src
document.dispatchEvent({ type: "keydown", key: "Escape", code: "Escape", preventDefault() {} });
assert(miniPlayer.classList.contains("hidden"), "Escape closed mini player");
assert(!mainContent.classList.contains("has-mini-player"), "has-mini-player removed on close");
assert(audio.getAttribute("src") === null, "Audio src attribute cleared on close");

console.log("ALL_DENO_MINI_PLAYER_CHECKS_PASSED");
"""
    harness_path.write_text(harness_code, encoding="utf-8")
    proc = subprocess.run(
        [
            deno_bin,
            "run",
            "--allow-read",
            str(harness_path),
            str(project_root / "dewtube" / "static" / "index.html"),
            str(project_root / "dewtube" / "static" / "app.js"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Deno mini-player test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert "ALL_DENO_MINI_PLAYER_CHECKS_PASSED" in proc.stdout
