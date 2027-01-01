(() => {
  "use strict";

  const FALLBACK_ART =
    "data:image/svg+xml;utf8," +
    encodeURIComponent(
      `<svg xmlns="http://www.w3.org/2000/svg" width="80" height="80" viewBox="0 0 80 80">
        <rect width="80" height="80" fill="#1b2230"/>
        <circle cx="40" cy="40" r="24" fill="#283246"/>
        <circle cx="40" cy="40" r="9" fill="#f05d43"/>
      </svg>`
    );

  const state = {
    authenticated: false,
    account: null,
    ffmpegReady: false,
    denoReady: false,
    ipod: { connected: false, message: "Scanning…" },
    settings: {
      audio_format: "mp3",
      mp3_quality: "v0",
      storage_mode: "keep_mac_copy",
      thumbnail_crop_mode: "center_crop",
      mac_library_dir: "",
      ipod_mount_override: null,
    },
    playlists: [],
    selectedPlaylistIds: new Set(),
    activePlaylistId: null,
    activePlaylistDetail: null,
    selectedVideoIds: new Set(),
    playlistFilter: "",
    trackFilter: "",
    activeJobId: null,
    lastJob: null,
    sessionJobIds: new Set(),
    dismissedJobIds: new Set(),
    jobDetailsExpanded: false,
    trackStates: new Map(), // video_id -> { state, progress, error }
    failedVideoIds: new Set(),
    lastJobMode: "download_mac",
    eventSource: null,
    preview: {
      open: false,
      videoId: null,
      playlistId: null,
      track: null,
      playing: false,
      loading: false,
      error: null,
      currentTime: 0,
      duration: 0,
      volume: 0.85,
      lastNonZeroVolume: 0.85,
      muted: false,
      isScrubbing: false,
      pendingSeekTime: null,
      seq: 0,
      mode: "audio", // "audio" | "yt"
      backendUnsupported: false,
    },
    metadataEditor: {
      open: false,
      videoId: null,
      track: null,
      original: null,
      dirtyFields: new Set(),
      albumArtistAutoSync: false,
      saving: false,
      uploadingCover: false,
    },
  };

  const el = (id) => document.getElementById(id);

  function showToast(message, kind = "info") {
    const container = el("toastContainer");
    const div = document.createElement("div");
    div.className = `toast ${kind}`;
    div.textContent = message;
    container.appendChild(div);
    setTimeout(() => {
      div.remove();
    }, 4500);
  }

  function formatBytes(bytes) {
    if (bytes == null || isNaN(bytes)) return "";
    const gb = bytes / (1024 ** 3);
    if (gb >= 1) return `${gb.toFixed(1)} GB`;
    const mb = bytes / (1024 ** 2);
    return `${mb.toFixed(0)} MB`;
  }

  function formatDuration(sec) {
    if (!sec || sec <= 0) return "—";
    const m = Math.floor(sec / 60);
    const s = Math.floor(sec % 60);
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  function formatPlayerTime(sec, unknownAsPlaceholder = false) {
    if (sec == null || !Number.isFinite(sec) || sec < 0) {
      return unknownAsPlaceholder ? "--:--" : "0:00";
    }
    if (unknownAsPlaceholder && sec <= 0) {
      return "--:--";
    }
    const total = Math.floor(sec);
    const hrs = Math.floor(total / 3600);
    const mins = Math.floor((total % 3600) / 60);
    const secs = total % 60;
    if (hrs > 0) {
      return `${hrs}:${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
    }
    return `${mins}:${String(secs).padStart(2, "0")}`;
  }

  async function api(path, options = {}) {
    const opts = {
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
      ...options,
    };
    const resp = await fetch(path, opts);
    let data = null;
    try {
      data = await resp.json();
    } catch (_) {
      data = null;
    }
    if (!resp.ok) {
      const msg = (data && data.detail) || `Request failed (${resp.status})`;
      throw new Error(msg);
    }
    return data;
  }

  function stepLabelForState(st, audioFormat) {
    const fmt = (audioFormat || state.settings.audio_format || "mp3").toUpperCase();
    switch (st) {
      case "queued":
        return "Queued";
      case "downloading":
        return "Downloading";
      case "transcoding":
        return `Encoding ${fmt}`;
      case "tagging":
        return "Embedding 500×500 Art & Tags";
      case "transferring":
        return "Copying to Rockbox";
      case "done":
        return "Done";
      case "failed":
        return "Failed";
      case "cancelled":
        return "Cancelled";
      default:
        return st || "Ready";
    }
  }

  // --- Rendering ---

  function renderTopBar() {
    // Auth Pill
    const authDot = el("authDot");
    const authText = el("authBtnText");
    const authAvatar = el("authAvatar");
    if (state.authenticated) {
      authDot.classList.add("connected");
      if (state.account && state.account.name) {
        authText.textContent = state.account.name;
        if (state.account.photo_url) {
          authAvatar.src = state.account.photo_url;
          authAvatar.classList.remove("hidden");
        } else {
          authAvatar.classList.add("hidden");
        }
      } else {
        authText.textContent = "YT Music Connected";
        authAvatar.classList.add("hidden");
      }
      el("disconnectAuthBtn").classList.remove("hidden");
    } else {
      authDot.classList.remove("connected");
      authAvatar.classList.add("hidden");
      authText.textContent = "Connect YT Music";
      el("disconnectAuthBtn").classList.add("hidden");
    }

    // Welcome checklist
    el("chkFfmpeg").textContent = state.ffmpegReady
      ? "✓ Homebrew FFmpeg ready (LAME MP3 & Apple CoreAudio AAC)"
      : "⚠ FFmpeg not found — install via: brew install ffmpeg";
    el("chkDeno").textContent = state.denoReady
      ? "✓ Bundled Deno runtime ready (cookie-free stream extraction)"
      : "⚠ Bundled Deno binary not detected";
    el("chkAuth").textContent = state.authenticated
      ? "✓ YouTube Music connected"
      : "• Connect YouTube Music to view your playlists";

    // Format toggle
    document.querySelectorAll("#formatToggle .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.format === state.settings.audio_format);
    });

    // Storage toggle
    document.querySelectorAll("#storageToggle .seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.storage === state.settings.storage_mode);
    });

    // iPod Status
    const ipod = state.ipod || {};
    const dot = el("ipodDot");
    const nameEl = el("ipodName");
    const badgeEl = el("rockboxBadge");
    const spaceEl = el("ipodSpaceText");
    const meterWrap = el("ipodMeterWrap");
    const meterFill = el("ipodMeterFill");
    const ejectBtn = el("ejectIpodBtn");

    dot.className = "ipod-indicator";
    if (ipod.permission_error) {
      dot.classList.add("warn");
      nameEl.textContent = ipod.volume_name || "Removable Volume Blocked";
      badgeEl.classList.add("hidden");
      spaceEl.textContent = "Grant macOS Removable Volume access";
      meterWrap.classList.add("hidden");
      ejectBtn.classList.add("hidden");
    } else if (ipod.connected) {
      dot.classList.add("online");
      nameEl.textContent = ipod.volume_name || "Rockbox iPod";
      badgeEl.classList.toggle("hidden", !ipod.has_rockbox_dir);
      if (ipod.free_bytes != null && ipod.total_bytes != null && ipod.total_bytes > 0) {
        spaceEl.textContent = `${formatBytes(ipod.free_bytes)} free of ${formatBytes(ipod.total_bytes)}`;
        const usedPct = Math.min(100, Math.max(2, ((ipod.total_bytes - ipod.free_bytes) / ipod.total_bytes) * 100));
        meterFill.style.width = `${usedPct.toFixed(0)}%`;
        meterWrap.classList.remove("hidden");
      } else {
        spaceEl.textContent = ipod.mount_path || "Mounted";
        meterWrap.classList.add("hidden");
      }
      ejectBtn.classList.remove("hidden");
      ejectBtn.disabled = Boolean(state.activeJobId);
    } else {
      nameEl.textContent = "Offline Mac Mode";
      badgeEl.classList.add("hidden");
      spaceEl.textContent = ipod.message || "Plug in Rockbox iPod anytime";
      meterWrap.classList.add("hidden");
      ejectBtn.classList.add("hidden");
    }

    renderActionBar();
  }

  function getFilteredPlaylists() {
    const q = state.playlistFilter.trim().toLowerCase();
    if (!q) return state.playlists;
    return state.playlists.filter((p) => (p.title || "").toLowerCase().includes(q));
  }

  function renderPlaylistsSidebar() {
    const listEl = el("playlistList");
    listEl.textContent = "";

    if (!state.authenticated) {
      const empty = document.createElement("div");
      empty.className = "empty-sidebar";
      empty.textContent = "Connect your YouTube Music account to browse your playlists & Liked Music.";
      listEl.appendChild(empty);
      el("selectedPlaylistsCount").textContent = "0 selected";
      return;
    }

    const filtered = getFilteredPlaylists();
    if (filtered.length === 0) {
      const empty = document.createElement("div");
      empty.className = "empty-sidebar";
      empty.textContent = state.playlists.length === 0 ? "Loading playlists…" : "No matching playlists.";
      listEl.appendChild(empty);
    }

    for (const pl of filtered) {
      const row = document.createElement("div");
      row.className = "playlist-item" + (pl.id === state.activePlaylistId ? " active" : "");

      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = state.selectedPlaylistIds.has(pl.id);
      cb.addEventListener("click", (ev) => {
        ev.stopPropagation();
        if (cb.checked) {
          state.selectedPlaylistIds.add(pl.id);
        } else {
          state.selectedPlaylistIds.delete(pl.id);
        }
        el("selectedPlaylistsCount").textContent = `${state.selectedPlaylistIds.size} selected`;
        renderActionBar();
      });

      const img = document.createElement("img");
      img.className = "playlist-thumb";
      img.src = pl.thumbnail || FALLBACK_ART;
      img.alt = "";
      img.addEventListener("error", () => {
        img.src = FALLBACK_ART;
      });

      const info = document.createElement("div");
      info.className = "playlist-item-info";

      const title = document.createElement("div");
      title.className = "playlist-item-title";
      title.textContent = pl.is_liked_music ? `♥ ${pl.title}` : pl.title;

      const sub = document.createElement("div");
      sub.className = "playlist-item-sub";
      sub.textContent = pl.count != null ? `${pl.count} tracks` : "Playlist";

      info.appendChild(title);
      info.appendChild(sub);

      row.appendChild(cb);
      row.appendChild(img);
      row.appendChild(info);

      row.addEventListener("click", () => {
        selectAndLoadPlaylist(pl.id);
      });

      listEl.appendChild(row);
    }

    el("selectedPlaylistsCount").textContent = `${state.selectedPlaylistIds.size} selected`;
  }

  function renderMainContent() {
    const welcome = el("welcomeState");
    const view = el("playlistView");

    if (!state.authenticated || !state.activePlaylistDetail) {
      welcome.classList.remove("hidden");
      view.classList.add("hidden");
      const titleEl = el("welcomeTitle");
      const leadEl = el("welcomeLead");
      const checklistEl = el("welcomeChecklist");
      if (state.authenticated) {
        const count = state.playlists.length;
        titleEl.textContent = "Choose a playlist to browse or sync";
        leadEl.textContent =
          count > 0
            ? `Click any of your ${count} playlists in the left sidebar to inspect tracks, or check multiple playlists to batch download & transfer to your Rockbox iPod.`
            : "Loading your YouTube Music playlists from the sidebar…";
        checklistEl.classList.add("hidden");
        el("heroConnectBtn").classList.add("hidden");
      } else {
        titleEl.textContent = "Put your YouTube Music playlists straight onto your Rockbox iPod";
        leadEl.innerHTML =
          `DewTube downloads your playlists in Rockbox-optimized <strong>MP3 (LAME V0)</strong> or ` +
          `<strong>M4A (Apple AAC)</strong>, embeds full <strong>ID3v2.3 / MP4 tags + 500×500 Baseline JPEG cover art</strong>, ` +
          `deduplicates tracks under <code>/Music/&lt;Artist&gt;/&lt;Album&gt;/</code>, and writes UTF-8 ` +
          `<code>/Playlists/*.m3u8</code> files without touching your existing iPod library.`;
        checklistEl.classList.remove("hidden");
        el("heroConnectBtn").classList.remove("hidden");
      }
      return;
    }

    welcome.classList.add("hidden");
    view.classList.remove("hidden");

    const detail = state.activePlaylistDetail;
    const coverEl = el("activePlaylistCover");
    const coverSrc = detail.thumbnail || FALLBACK_ART;
    coverEl.src = coverSrc;
    coverEl.onerror = () => {
      coverEl.src = FALLBACK_ART;
    };
    const ambientEl = el("ambientBackdrop");
    if (ambientEl) {
      if (detail.thumbnail) {
        ambientEl.src = detail.thumbnail;
        ambientEl.classList.add("visible");
      } else {
        ambientEl.classList.remove("visible");
      }
    }
    el("activePlaylistEyebrow").textContent =
      detail.id === "LM" ? "LIKED MUSIC" : "YOUTUBE MUSIC PLAYLIST";
    el("activePlaylistTitle").textContent = detail.title;

    const tracks = detail.tracks || [];
    const totalSec = tracks.reduce((acc, t) => acc + (t.duration_seconds || 0), 0);
    const totalMins = Math.round(totalSec / 60);
    const onMacCount = tracks.filter((t) => t.on_mac).length;
    const onIpodCount = tracks.filter((t) => t.on_ipod).length;
    el("activePlaylistStats").textContent =
      `${tracks.length} tracks · ~${totalMins} min · ${onMacCount} on Mac · ${onIpodCount} on iPod`;

    renderTracksTable();
  }

  function getFilteredTracks() {
    if (!state.activePlaylistDetail) return [];
    const tracks = state.activePlaylistDetail.tracks || [];
    const q = state.trackFilter.trim().toLowerCase();
    if (!q) return tracks;
    return tracks.filter(
      (t) =>
        (t.title || "").toLowerCase().includes(q) ||
        (t.artist || "").toLowerCase().includes(q) ||
        (t.album || "").toLowerCase().includes(q)
    );
  }

  function syncSelectAllTracksCheckbox() {
    const headerCb = el("selectAllTracksCheckbox");
    if (!headerCb) return;
    const available = getFilteredTracks().filter((t) => t.is_available && t.video_id);
    if (available.length === 0) {
      headerCb.checked = false;
      headerCb.indeterminate = false;
      return;
    }
    let selectedInFiltered = 0;
    for (const t of available) {
      if (state.selectedVideoIds.has(t.video_id)) selectedInFiltered++;
    }
    headerCb.checked = selectedInFiltered === available.length;
    headerCb.indeterminate = selectedInFiltered > 0 && selectedInFiltered < available.length;
  }

  function setTrackSelected(videoId, checked) {
    if (!videoId) return;
    if (checked) {
      state.selectedVideoIds.add(videoId);
    } else {
      state.selectedVideoIds.delete(videoId);
    }
    const rows = document.querySelectorAll("#trackTableBody tr");
    for (const r of rows) {
      if (r.dataset.videoId === videoId) {
        r.classList.toggle("selected-row", checked);
        const input = r.querySelector(".col-check input[type='checkbox']");
        if (input && !input.disabled) {
          input.checked = checked;
        }
      }
    }
    syncSelectAllTracksCheckbox();
    renderActionBar();
    updateMiniPlayerSelectionState();
  }

  function setTrackArtButtonIcon(btn, iconKind) {
    if (!btn || btn.dataset.iconKind === iconKind) return;
    btn.dataset.iconKind = iconKind;
    btn.textContent = "";
    if (iconKind === "loading") {
      const sp = document.createElement("span");
      sp.className = "track-btn-spinner";
      sp.setAttribute("aria-hidden", "true");
      btn.appendChild(sp);
      return;
    }
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", "13");
    svg.setAttribute("height", "13");
    svg.setAttribute("fill", "currentColor");
    svg.setAttribute("aria-hidden", "true");
    if (iconKind === "pause") {
      const r1 = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      r1.setAttribute("x", "6");
      r1.setAttribute("y", "5");
      r1.setAttribute("width", "4");
      r1.setAttribute("height", "14");
      r1.setAttribute("rx", "1.2");
      const r2 = document.createElementNS("http://www.w3.org/2000/svg", "rect");
      r2.setAttribute("x", "14");
      r2.setAttribute("y", "5");
      r2.setAttribute("width", "4");
      r2.setAttribute("height", "14");
      r2.setAttribute("rx", "1.2");
      svg.appendChild(r1);
      svg.appendChild(r2);
    } else {
      svg.classList.add("icon-play-tri");
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute(
        "d",
        "M8 5.14v13.72a1 1 0 0 0 1.52.85l11.02-6.86a1 1 0 0 0 0-1.7L9.52 4.29A1 1 0 0 0 8 5.14z"
      );
      svg.appendChild(path);
    }
    btn.appendChild(svg);
  }

  function syncPreviewRowIndicators() {
    const rows = document.querySelectorAll("#trackTableBody tr");
    for (const row of rows) {
      const vid = row.dataset.videoId;
      const isActive = Boolean(state.preview.open && vid && vid === state.preview.videoId);
      const isLoading = Boolean(isActive && state.preview.loading);
      const isPlaying = Boolean(isActive && state.preview.playing && !state.preview.loading);
      row.classList.toggle("playing-row", isActive);
      const wrap = row.querySelector(".track-art-wrap");
      if (wrap) {
        wrap.classList.toggle("is-active", isActive);
        wrap.classList.toggle("is-playing", isPlaying || isLoading);
      }
      const btn = row.querySelector(".track-art-play-btn");
      if (btn) {
        const iconKind = isLoading ? "loading" : isPlaying ? "pause" : "play";
        setTrackArtButtonIcon(btn, iconKind);
        const trackTitle = btn.dataset.trackTitle || "track";
        const label = isPlaying
          ? `Pause "${trackTitle}"`
          : isActive && !state.preview.error
            ? `Resume "${trackTitle}"`
            : `Preview "${trackTitle}"`;
        btn.title = label;
        btn.setAttribute("aria-label", label);
      }
    }
    updateMiniPlayerPrevNextState();
  }

  function renderTracksTable() {
    const tbody = el("trackTableBody");
    tbody.textContent = "";
    const tracks = getFilteredTracks();

    for (const tr of tracks) {
      const row = document.createElement("tr");
      if (tr.video_id) {
        row.dataset.videoId = tr.video_id;
      }
      if (!tr.is_available) {
        row.classList.add("unavailable");
      }
      const isSelected = Boolean(tr.video_id && state.selectedVideoIds.has(tr.video_id));
      if (isSelected) {
        row.classList.add("selected-row");
      }

      // Checkbox
      const tdCheck = document.createElement("td");
      tdCheck.className = "col-check";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.disabled = !tr.is_available;
      cb.checked = isSelected;
      cb.addEventListener("click", (ev) => ev.stopPropagation());
      cb.addEventListener("change", () => setTrackSelected(tr.video_id, cb.checked));
      tdCheck.appendChild(cb);

      row.addEventListener("click", (ev) => {
        if (!tr.is_available || !tr.video_id) return;
        if (ev.target.closest("button, a, input")) return;
        setTrackSelected(tr.video_id, !state.selectedVideoIds.has(tr.video_id));
      });

      // Index / Track #
      const tdNum = document.createElement("td");
      tdNum.className = "col-num";
      const hasExplicitTrackOverride = Boolean(
        tr.has_custom_metadata &&
          tr.metadata_overrides &&
          Object.prototype.hasOwnProperty.call(tr.metadata_overrides, "track_number")
      );
      tdNum.textContent =
        tr.track_number != null && tr.track_number > 0
          ? String(tr.track_number)
          : hasExplicitTrackOverride
            ? "—"
            : String(tr.playlist_index || "");

      // Art + Hover Play Button
      const tdArt = document.createElement("td");
      tdArt.className = "col-art";
      const artWrap = document.createElement("div");
      artWrap.className = "track-art-wrap";

      const img = document.createElement("img");
      img.className = "track-art";
      img.src = tr.cover_url || FALLBACK_ART;
      img.alt = "";
      img.addEventListener("error", () => {
        img.src = FALLBACK_ART;
      });
      artWrap.appendChild(img);

      if (tr.is_available && tr.video_id) {
        artWrap.classList.add("has-preview");
        const playBtn = document.createElement("button");
        playBtn.type = "button";
        playBtn.className = "track-art-play-btn";
        playBtn.dataset.trackTitle = tr.title || "Untitled";
        setTrackArtButtonIcon(playBtn, "play");
        const initLabel = `Preview "${tr.title || "Untitled"}"`;
        playBtn.title = initLabel;
        playBtn.setAttribute("aria-label", initLabel);
        playBtn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          handleTrackPreviewClick(tr);
        });
        artWrap.appendChild(playBtn);
      }
      tdArt.appendChild(artWrap);

      // Title + Artist
      const tdTitle = document.createElement("td");
      tdTitle.className = "col-title";
      const divT = document.createElement("div");
      divT.className = "track-title-primary";
      divT.textContent = tr.title || "Untitled";
      const divA = document.createElement("div");
      divA.className = "track-artist-sub";
      divA.textContent = tr.artist || "Unknown Artist";
      tdTitle.appendChild(divT);
      tdTitle.appendChild(divA);

      // Album
      const tdAlbum = document.createElement("td");
      tdAlbum.className = "col-album track-album-cell";
      tdAlbum.textContent = tr.album || "—";

      // Year
      const tdYear = document.createElement("td");
      tdYear.className = "col-year";
      tdYear.textContent = tr.year || "—";

      // Duration
      const tdDur = document.createElement("td");
      tdDur.className = "col-dur";
      tdDur.textContent = formatDuration(tr.duration_seconds);

      // Status Pills
      const tdStatus = document.createElement("td");
      tdStatus.className = "col-status";
      if (tr.video_id) {
        tdStatus.id = `track-status-${tr.video_id}`;
      }
      populateTrackStatusCell(tdStatus, tr);

      // Edit Metadata Action
      const tdActions = document.createElement("td");
      tdActions.className = "col-actions";
      if (tr.is_available && tr.video_id) {
        const editBtn = document.createElement("button");
        editBtn.type = "button";
        editBtn.className =
          "track-edit-btn" + (tr.has_custom_metadata ? " is-edited" : "");
        const editTitle = tr.has_custom_metadata
          ? `Edit custom metadata for "${tr.title || "Untitled"}"`
          : `Edit metadata before download for "${tr.title || "Untitled"}"`;
        editBtn.title = editTitle;
        editBtn.setAttribute("aria-label", editTitle);
        editBtn.appendChild(createEditPencilSvgIcon());
        editBtn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          openMetadataModal(tr);
        });
        tdActions.appendChild(editBtn);
      }

      row.appendChild(tdCheck);
      row.appendChild(tdNum);
      row.appendChild(tdArt);
      row.appendChild(tdTitle);
      row.appendChild(tdAlbum);
      row.appendChild(tdYear);
      row.appendChild(tdDur);
      row.appendChild(tdStatus);
      row.appendChild(tdActions);
      tbody.appendChild(row);
    }

    syncSelectAllTracksCheckbox();
    syncPreviewRowIndicators();
  }

  function makePill(label, cls, titleText = "") {
    const span = document.createElement("span");
    span.className = `pill ${cls}`;
    span.textContent = label;
    if (titleText) span.title = titleText;
    return span;
  }

  function populateTrackStatusCell(cell, tr) {
    cell.textContent = "";
    if (!tr.is_available) {
      cell.appendChild(makePill("Unavailable", "pill-muted"));
      return;
    }

    const live = tr.video_id ? state.trackStates.get(tr.video_id) : null;
    if (live && live.state && live.state !== "done") {
      if (live.state === "failed") {
        cell.appendChild(makePill("Failed", "pill-failed", live.error || ""));
        return;
      }
      if (live.state === "cancelled") {
        cell.appendChild(makePill("Cancelled", "pill-muted"));
        return;
      }
      const pct = live.progress ? ` ${Math.round(live.progress * 100)}%` : "";
      cell.appendChild(
        makePill(`${stepLabelForState(live.state)}${pct}`, "pill-active")
      );
      return;
    }

    if (tr.has_custom_metadata) {
      cell.appendChild(
        makePill(
          "Edited",
          "pill-edited",
          "Custom metadata saved — will be embedded when downloaded"
        )
      );
    }

    let anyBadge = false;
    if (tr.on_ipod) {
      cell.appendChild(makePill("On iPod", "pill-ipod"));
      anyBadge = true;
    }
    if (tr.on_mac) {
      cell.appendChild(makePill("On Mac", "pill-mac"));
      anyBadge = true;
    }
    if (!anyBadge && live && live.state === "done") {
      cell.appendChild(makePill("Synced", "pill-ipod"));
      anyBadge = true;
    }
    if (!anyBadge) {
      cell.appendChild(makePill("Not Downloaded", "pill-muted"));
    }
  }

  function updateSingleTrackRowStatus(videoId) {
    if (!state.activePlaylistDetail) return;
    const tr = (state.activePlaylistDetail.tracks || []).find((t) => t.video_id === videoId);
    if (!tr) return;
    const cell = document.getElementById(`track-status-${videoId}`);
    if (cell) populateTrackStatusCell(cell, tr);
  }

  function getTargetPlaylistIds() {
    if (state.selectedPlaylistIds.size > 0) {
      return Array.from(state.selectedPlaylistIds);
    }
    if (state.activePlaylistId) {
      return [state.activePlaylistId];
    }
    return [];
  }

  function updateBottomSheetVisibility() {
    const sheet = el("bottomSheet");
    const jobDrawerOpen = !el("jobDrawer").classList.contains("hidden");
    const hasSelection =
      state.authenticated &&
      (Boolean(state.activePlaylistId) ||
        state.selectedPlaylistIds.size > 0 ||
        state.selectedVideoIds.size > 0);
    const shouldShow = hasSelection || jobDrawerOpen;
    sheet.classList.toggle("hidden", !shouldShow);
    if (!shouldShow && state.jobDetailsExpanded) {
      setJobDetailsExpanded(false);
    }
  }

  function renderActionBar() {
    const targetPlaylists = getTargetPlaylistIds();
    const specificTracksCount = state.selectedVideoIds.size;
    const fmt = (state.settings.audio_format || "mp3").toUpperCase();
    const summaryEl = el("selectionSummary");
    const dlBtn = el("downloadMacBtn");
    const syncBtn = el("syncIpodBtn");

    const busy = Boolean(state.activeJobId);
    updateBottomSheetVisibility();

    if (!state.authenticated) {
      summaryEl.textContent = "Connect YouTube Music to start downloading playlists.";
      dlBtn.disabled = true;
      syncBtn.disabled = true;
      return;
    }

    if (targetPlaylists.length === 0) {
      summaryEl.textContent = "Select a playlist in the sidebar to download or sync.";
      dlBtn.disabled = true;
      syncBtn.disabled = true;
      return;
    }

    if (specificTracksCount > 0 && state.activePlaylistId) {
      summaryEl.textContent = `${specificTracksCount} selected track(s) in current playlist · Output: ${fmt} + 500×500 Cover Art`;
    } else if (state.selectedPlaylistIds.size > 0) {
      summaryEl.textContent = `${state.selectedPlaylistIds.size} playlist(s) checked for batch sync · Output: ${fmt} + 500×500 Cover Art`;
    } else if (state.activePlaylistDetail) {
      summaryEl.textContent = `Current playlist: "${state.activePlaylistDetail.title}" (${state.activePlaylistDetail.track_count} tracks) · Output: ${fmt}`;
    }

    dlBtn.disabled = busy;
    const ipodReady = Boolean(state.ipod && state.ipod.connected && !state.ipod.permission_error);
    syncBtn.disabled = busy || !ipodReady;
    syncBtn.title = ipodReady
      ? "Download missing tracks & transfer songs + .m3u8 playlist directly to your Rockbox iPod"
      : "Plug in your Rockbox iPod to enable direct iPod transfer (or use Download Offline to Mac)";
  }

  // --- API Workflows ---

  async function refreshStatus() {
    try {
      const data = await api("/api/status");
      const wasAuth = state.authenticated;
      state.authenticated = Boolean(data.authenticated);
      state.account = data.account || null;
      state.ffmpegReady = Boolean(data.ffmpeg_ready);
      state.denoReady = Boolean(data.deno_ready);
      state.ipod = data.ipod || { connected: false };
      state.settings = data.settings || state.settings;
      state.activeJobId = data.active_job_id || null;
      if (data.active_job_id) {
        state.sessionJobIds.add(data.active_job_id);
      }

      // Only display jobs active right now or started during this browser session — never reopen old history
      if (
        data.latest_job &&
        state.sessionJobIds.has(data.latest_job.job_id) &&
        !state.dismissedJobIds.has(data.latest_job.job_id)
      ) {
        const shouldHydrate =
          Boolean(data.active_job_id) ||
          !state.lastJob ||
          state.lastJob.job_id !== data.latest_job.job_id ||
          state.lastJob.status !== data.latest_job.status;
        if (shouldHydrate) {
          hydrateJobDrawer(data.latest_job);
        }
      }

      renderTopBar();
      if (!state.authenticated || !state.activePlaylistDetail || wasAuth !== state.authenticated) {
        renderMainContent();
      }

      if (state.authenticated && (!wasAuth || state.playlists.length === 0)) {
        await loadPlaylists();
      }
    } catch (err) {
      console.error("Status check failed:", err);
    }
  }

  async function loadPlaylists() {
    if (!state.authenticated) return;
    try {
      const data = await api("/api/playlists");
      state.playlists = data.playlists || [];
      renderPlaylistsSidebar();
      renderMainContent();
      renderActionBar();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function selectAndLoadPlaylist(playlistId, enrichAlbums = false) {
    state.activePlaylistId = playlistId;
    state.selectedVideoIds.clear();
    el("selectAllTracksCheckbox").checked = false;
    el("selectAllTracksCheckbox").indeterminate = false;
    updateMiniPlayerSelectionState();
    renderPlaylistsSidebar();
    try {
      const url = `/api/playlists/${encodeURIComponent(playlistId)}?enrich_albums=${enrichAlbums ? "true" : "false"}`;
      const detail = await api(url);
      state.activePlaylistDetail = detail;
      if (
        state.preview.open &&
        state.preview.playlistId === detail.id &&
        Array.isArray(detail.tracks)
      ) {
        const refreshedTrack = detail.tracks.find(
          (t) => t.video_id === state.preview.videoId
        );
        if (refreshedTrack) {
          state.preview.track = { ...state.preview.track, ...refreshedTrack };
          renderMiniPlayerState();
        }
      }
      renderMainContent();
      renderActionBar();
      updateMiniPlayerSelectionState();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  async function updateSettingsPatch(patch) {
    try {
      const res = await api("/api/settings", {
        method: "POST",
        body: JSON.stringify(patch),
      });
      state.settings = res.settings;
      state.ipod = res.ipod || state.ipod;
      renderTopBar();
      if (state.activePlaylistId && ("audio_format" in patch || "ipod_mount_override" in patch)) {
        await selectAndLoadPlaylist(state.activePlaylistId, false);
      }
      return true;
    } catch (err) {
      showToast(err.message, "error");
      return false;
    }
  }

  async function startJob(mode, overrideVideoIds = null, overridePlaylistIds = null) {
    const playlistIds =
      overridePlaylistIds && overridePlaylistIds.length > 0
        ? overridePlaylistIds
        : state.selectedVideoIds.size > 0 && state.activePlaylistId
          ? [state.activePlaylistId]
          : getTargetPlaylistIds();
    if (playlistIds.length === 0) return;

    const videoIds =
      overrideVideoIds ||
      (state.selectedVideoIds.size > 0 ? Array.from(state.selectedVideoIds) : null);

    state.lastJobMode = mode;
    state.failedVideoIds.clear();
    updateRetryButtons(false);

    try {
      const res = await api("/api/jobs/start", {
        method: "POST",
        body: JSON.stringify({
          mode,
          playlist_ids: playlistIds,
          video_ids: videoIds,
        }),
      });
      state.activeJobId = res.job.job_id;
      state.sessionJobIds.add(res.job.job_id);
      state.dismissedJobIds.delete(res.job.job_id);
      hydrateJobDrawer(res.job);
      renderTopBar();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  function updateRetryButtons(show) {
    const count = state.failedVideoIds.size;
    const label = count > 1 ? `Retry Failed (${count})` : "Retry Failed";
    el("retryFailedBtn").classList.toggle("hidden", !show);
    el("retryFailedBtnText").textContent = label;
    el("retryFailedPanelBtn").classList.toggle("hidden", !show);
    el("retryFailedPanelBtnText").textContent = label;
  }

  function createRetrySvgIcon() {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", "12");
    svg.setAttribute("height", "12");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2.4");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "M21 12a9 9 0 1 1-2.64-6.36");
    const poly = document.createElementNS("http://www.w3.org/2000/svg", "polyline");
    poly.setAttribute("points", "21 3 21 9 15 9");
    svg.appendChild(path);
    svg.appendChild(poly);
    return svg;
  }

  function setJobDetailsExpanded(expanded) {
    state.jobDetailsExpanded = Boolean(expanded);
    const sheet = el("bottomSheet");
    const backdrop = el("sheetBackdrop");
    const panel = el("jobDetailsPanel");
    const btn = el("toggleJobDetailsBtn");
    const lbl = el("toggleJobDetailsLabel");
    panel.classList.toggle("hidden", !state.jobDetailsExpanded);
    sheet.classList.toggle("details-open", state.jobDetailsExpanded);
    backdrop.classList.toggle("hidden", !state.jobDetailsExpanded);
    btn.setAttribute("aria-expanded", state.jobDetailsExpanded ? "true" : "false");
    lbl.textContent = state.jobDetailsExpanded ? "Hide" : "Details";
    btn.title = state.jobDetailsExpanded ? "Hide synced songs list" : "Show synced songs list";
    if (state.jobDetailsExpanded && state.lastJob) {
      renderJobDetailsPanel(state.lastJob);
    }
  }

  function dismissJobDrawer() {
    if (state.activeJobId) return;
    if (state.lastJob && state.lastJob.job_id) {
      state.dismissedJobIds.add(state.lastJob.job_id);
    }
    setJobDetailsExpanded(false);
    el("jobDrawer").classList.add("hidden");
    updateBottomSheetVisibility();
  }

  function retrySingleJobItem(item) {
    if (!item || !item.video_id || state.activeJobId) return;
    const mode = (state.lastJob && state.lastJob.mode) || state.lastJobMode;
    const fallbackPlaylists =
      state.lastJob && Array.isArray(state.lastJob.playlists)
        ? state.lastJob.playlists.map((p) => p.id).filter(Boolean)
        : [];
    const playlistIds = item.playlist_id ? [item.playlist_id] : fallbackPlaylists;
    startJob(mode, [item.video_id], playlistIds);
  }

  function retryFailedBatch() {
    if (!state.lastJob || state.activeJobId) return;
    const failedItems = (state.lastJob.items || []).filter((i) => i.state === "failed");
    const videoIds =
      failedItems.length > 0
        ? failedItems.map((i) => i.video_id)
        : Array.from(state.failedVideoIds);
    if (videoIds.length === 0) return;

    const playlistIdsSet = new Set();
    for (const item of failedItems) {
      if (item.playlist_id) playlistIdsSet.add(item.playlist_id);
    }
    if (playlistIdsSet.size === 0 && Array.isArray(state.lastJob.playlists)) {
      for (const pl of state.lastJob.playlists) {
        if (pl && pl.id) playlistIdsSet.add(pl.id);
      }
    }
    const mode = state.lastJob.mode || state.lastJobMode;
    startJob(mode, videoIds, Array.from(playlistIdsSet));
  }

  function renderJobDetailsPanel(job) {
    const summaryEl = el("jobDetailsSummary");
    const listEl = el("jobItemsList");
    if (!summaryEl || !listEl || !job) return;

    const items = job.items || [];
    const total = job.total_items || items.length;
    const succeeded = items.length > 0
      ? items.filter((i) => i.state === "done").length
      : (job.completed_items || 0);
    const failed = items.length > 0
      ? items.filter((i) => i.state === "failed").length
      : (job.failed_items || 0);
    const pct = total > 0 ? Math.round((succeeded / total) * 100) : 0;

    summaryEl.textContent = "";
    const addChip = (text, cls) => {
      const chip = document.createElement("span");
      chip.className = `summary-chip ${cls}`;
      chip.textContent = text;
      summaryEl.appendChild(chip);
    };
    addChip(`${total} song${total === 1 ? "" : "s"}`, "total");
    addChip(`${succeeded} succeed`, "succeed");
    if (failed > 0) addChip(`${failed} failed`, "failed");
    addChip(`${pct}% synced`, "pct");

    const isRunning = job.status === "running" || Boolean(state.activeJobId);
    el("retryFailedPanelBtn").classList.toggle("hidden", failed === 0 || isRunning);
    el("retryFailedPanelBtnText").textContent =
      failed > 1 ? `Retry Failed (${failed})` : "Retry Failed";

    listEl.textContent = "";
    if (items.length === 0) {
      const empty = document.createElement("div");
      empty.className = "muted-xs";
      empty.style.padding = "8px 4px";
      empty.textContent = "No songs recorded for this sync job.";
      listEl.appendChild(empty);
      return;
    }

    for (const item of items) {
      const row = document.createElement("div");
      row.className = "job-item-row" + (item.state === "failed" ? " failed" : "");

      const img = document.createElement("img");
      img.className = "job-item-cover";
      img.src = item.cover_url || FALLBACK_ART;
      img.alt = "";
      img.addEventListener("error", () => {
        img.src = FALLBACK_ART;
      });

      const meta = document.createElement("div");
      meta.className = "job-item-meta";
      const title = document.createElement("div");
      title.className = "job-item-title";
      title.textContent = item.title || "Untitled";
      const sub = document.createElement("div");
      sub.className = "job-item-sub";
      sub.textContent = item.artist || "Unknown Artist";
      meta.appendChild(title);
      meta.appendChild(sub);

      if (item.state === "failed" && item.error_message) {
        const errLine = document.createElement("div");
        errLine.className = "job-item-error";
        errLine.textContent = item.error_message;
        errLine.title = item.error_message;
        meta.appendChild(errLine);
      }

      const actions = document.createElement("div");
      actions.className = "job-item-actions";
      if (item.state === "done") {
        actions.appendChild(makePill("Succeed", "pill-ipod"));
      } else if (item.state === "failed") {
        actions.appendChild(makePill("Failed", "pill-failed", item.error_message || ""));
        const retryBtn = document.createElement("button");
        retryBtn.type = "button";
        retryBtn.className = "btn-icon-retry";
        retryBtn.disabled = isRunning;
        retryBtn.title = `Retry "${item.title || "song"}"`;
        retryBtn.setAttribute("aria-label", `Retry ${item.title || "song"}`);
        retryBtn.appendChild(createRetrySvgIcon());
        retryBtn.addEventListener("click", () => retrySingleJobItem(item));
        actions.appendChild(retryBtn);
      } else if (item.state === "cancelled") {
        actions.appendChild(makePill("Cancelled", "pill-muted"));
      } else {
        const itemPct = item.progress ? ` ${Math.round(item.progress * 100)}%` : "";
        actions.appendChild(
          makePill(`${stepLabelForState(item.state, job.audio_format)}${itemPct}`, "pill-active")
        );
      }

      row.appendChild(img);
      row.appendChild(meta);
      row.appendChild(actions);
      listEl.appendChild(row);
    }
  }

  function hydrateJobDrawer(job) {
    if (!job) return;
    state.lastJob = job;
    state.lastJobMode = job.mode || state.lastJobMode;

    const drawer = el("jobDrawer");
    drawer.classList.remove("hidden");

    const items = job.items || [];
    const total = job.total_items || items.length;
    const done = job.completed_items != null
      ? job.completed_items
      : items.filter((i) => i.state === "done").length;
    const failed = job.failed_items != null
      ? job.failed_items
      : items.filter((i) => i.state === "failed").length;
    const pct = total > 0 ? Math.round((done / total) * 100) : 0;

    el("jobPercentText").textContent = `${pct}%`;
    el("jobCounterText").textContent = `${done} / ${total}`;
    el("jobProgressBar").style.width = `${pct}%`;

    const isRunning = job.status === "running";
    el("cancelJobBtn").classList.toggle("hidden", !isRunning);
    el("dismissJobBtn").classList.toggle("hidden", isRunning);

    if (isRunning) {
      el("jobStepBadge").textContent = "Syncing";
    } else if (job.status === "completed") {
      el("jobStepBadge").textContent = "Complete";
      el("jobTrackTitle").textContent =
        job.mode === "sync_ipod"
          ? `Synced ${done} track(s) to Rockbox iPod`
          : `Downloaded ${done} track(s) to Mac library`;
      el("jobTrackArtist").textContent = "";
    } else if (job.status === "cancelled") {
      el("jobStepBadge").textContent = "Cancelled";
      el("jobTrackTitle").textContent = `${done} succeeded, ${total - done} stopped`;
      el("jobTrackArtist").textContent = "";
    } else {
      el("jobStepBadge").textContent = "Finished with errors";
      el("jobTrackTitle").textContent = `${done} succeeded, ${failed} failed`;
      el("jobTrackArtist").textContent = "";
    }

    const firstCover = items.find((i) => i.cover_url);
    if (firstCover && !isRunning) {
      const cover = el("jobTrackCover");
      cover.src = firstCover.cover_url;
      cover.onerror = () => {
        cover.src = FALLBACK_ART;
      };
    }

    state.failedVideoIds.clear();
    for (const item of items) {
      state.trackStates.set(item.video_id, {
        state: item.state,
        progress: item.progress,
        error: item.error_message,
      });
      if (item.state === "failed") {
        state.failedVideoIds.add(item.video_id);
      }
    }
    updateRetryButtons(state.failedVideoIds.size > 0 && !isRunning);

    if (state.jobDetailsExpanded) {
      renderJobDetailsPanel(job);
    }
    updateBottomSheetVisibility();
  }

  // --- SSE Real-Time Event Stream ---

  function connectSSE() {
    if (state.eventSource) {
      state.eventSource.close();
    }
    const es = new EventSource("/api/events");
    state.eventSource = es;

    es.addEventListener("job_started", async (ev) => {
      const d = JSON.parse(ev.data);
      state.activeJobId = d.job_id;
      state.sessionJobIds.add(d.job_id);
      state.dismissedJobIds.delete(d.job_id);
      state.failedVideoIds.clear();
      el("jobDrawer").classList.remove("hidden");
      el("cancelJobBtn").classList.remove("hidden");
      el("dismissJobBtn").classList.add("hidden");
      updateBottomSheetVisibility();
      updateRetryButtons(false);
      el("jobStepBadge").textContent = "Starting";
      el("jobTrackTitle").textContent =
        d.mode === "sync_ipod" ? "Syncing to Rockbox iPod…" : "Downloading to Mac library…";
      el("jobTrackArtist").textContent = "";
      el("jobPercentText").textContent = "0%";
      el("jobCounterText").textContent = `0 / ${d.total_items}`;
      el("jobProgressBar").style.width = "2%";
      renderTopBar();
      try {
        const res = await api(`/api/jobs/${encodeURIComponent(d.job_id)}`);
        if (res && res.job && state.activeJobId === d.job_id) {
          state.lastJob = res.job;
          if (state.jobDetailsExpanded) {
            renderJobDetailsPanel(res.job);
          }
        }
      } catch (_) {
        // Non-fatal; track_progress / job_finished will sync state
      }
    });

    es.addEventListener("track_progress", (ev) => {
      const d = JSON.parse(ev.data);
      state.trackStates.set(d.video_id, {
        state: d.state,
        progress: d.progress,
      });
      el("jobDrawer").classList.remove("hidden");
      const cover = el("jobTrackCover");
      cover.src = d.cover_url || FALLBACK_ART;
      cover.onerror = () => {
        cover.src = FALLBACK_ART;
      };
      el("jobStepBadge").textContent = stepLabelForState(d.state);
      el("jobTrackTitle").textContent = d.title || "Track";
      el("jobTrackArtist").textContent = d.artist ? `— ${d.artist}` : "";

      const overall =
        d.total_items > 0
          ? (((d.item_index - 1) + (d.progress || 0)) / d.total_items) * 100
          : 0;
      const clampedPct = Math.min(100, Math.max(0, overall));
      el("jobPercentText").textContent = `${Math.round(clampedPct)}%`;
      el("jobProgressBar").style.width = `${Math.max(2, clampedPct).toFixed(1)}%`;
      el("jobCounterText").textContent = `${d.item_index} / ${d.total_items}`;

      if (state.lastJob && Array.isArray(state.lastJob.items)) {
        const item = state.lastJob.items.find((i) => i.video_id === d.video_id);
        if (item) {
          item.state = d.state;
          item.progress = d.progress;
          if (d.state === "done") item.error_message = null;
        }
        if (state.jobDetailsExpanded) {
          renderJobDetailsPanel(state.lastJob);
        }
      }

      if (d.state === "done" && state.activePlaylistDetail) {
        const tr = (state.activePlaylistDetail.tracks || []).find(
          (t) => t.video_id === d.video_id
        );
        if (tr) {
          if (state.lastJobMode === "sync_ipod") {
            tr.on_ipod = true;
            tr.on_mac = state.settings.storage_mode === "keep_mac_copy";
          } else {
            tr.on_mac = true;
          }
        }
      }
      updateSingleTrackRowStatus(d.video_id);
    });

    es.addEventListener("track_failed", (ev) => {
      const d = JSON.parse(ev.data);
      state.failedVideoIds.add(d.video_id);
      state.trackStates.set(d.video_id, {
        state: "failed",
        progress: 0,
        error: d.error,
      });
      if (state.lastJob && Array.isArray(state.lastJob.items)) {
        const item = state.lastJob.items.find((i) => i.video_id === d.video_id);
        if (item) {
          item.state = "failed";
          item.progress = 0;
          item.error_message = d.error;
        }
        if (state.jobDetailsExpanded) {
          renderJobDetailsPanel(state.lastJob);
        }
      }
      updateSingleTrackRowStatus(d.video_id);
      showToast(`Failed "${d.title}": ${d.error}`, "error");
    });

    es.addEventListener("job_finished", async (ev) => {
      const d = JSON.parse(ev.data);
      state.activeJobId = null;
      el("cancelJobBtn").classList.add("hidden");
      const total = d.total_items || 0;
      const done = d.completed_items || 0;
      const pct = total > 0 ? Math.round((done / total) * 100) : 0;
      el("jobPercentText").textContent = `${pct}%`;
      el("jobProgressBar").style.width = `${pct}%`;
      el("jobCounterText").textContent = `${done} / ${total}`;

      if (d.status === "completed") {
        el("jobStepBadge").textContent = "Complete";
        const plNote =
          d.playlists_written && d.playlists_written.length > 0
            ? ` (${d.playlists_written.join(", ")})`
            : "";
        el("jobTrackTitle").textContent =
          d.mode === "sync_ipod"
            ? `Synced ${done} track(s) to Rockbox iPod${plNote}`
            : `Downloaded ${done} track(s) to Mac library`;
        el("jobTrackArtist").textContent = "";
        showToast(el("jobTrackTitle").textContent, "success");
      } else if (d.status === "cancelled") {
        el("jobStepBadge").textContent = "Cancelled";
        el("jobTrackTitle").textContent = "Job cancelled by user";
        showToast("Job cancelled.", "info");
      } else {
        el("jobStepBadge").textContent = "Finished with errors";
        el("jobTrackTitle").textContent = `${done} succeeded, ${d.failed_items} failed`;
      }

      try {
        const res = await api(`/api/jobs/${encodeURIComponent(d.job_id)}`);
        if (res && res.job) {
          hydrateJobDrawer(res.job);
        }
      } catch (_) {
        updateRetryButtons(state.failedVideoIds.size > 0);
      }

      await refreshStatus();
      if (state.activePlaylistId) {
        await selectAndLoadPlaylist(state.activePlaylistId, false);
      }
    });
  }

  // --- Mini Audio Preview Player ---

  const PREVIEW_VOLUME_KEY = "dewtube_preview_volume";
  let ytApiPromise = null;
  let ytPlayerInstance = null;
  let ytPlayerReady = false;
  let ytPollTimer = null;

  function initPreviewVolumeFromStorage() {
    try {
      const saved = window.localStorage.getItem(PREVIEW_VOLUME_KEY);
      if (saved != null) {
        const parsed = parseFloat(saved);
        if (Number.isFinite(parsed) && parsed >= 0 && parsed <= 1) {
          state.preview.volume = parsed;
          if (parsed > 0) state.preview.lastNonZeroVolume = parsed;
          state.preview.muted = parsed === 0;
        }
      }
    } catch (_) {
      // localStorage may be unavailable in restricted contexts
    }
    applyPreviewVolume();
  }

  function persistPreviewVolume(vol) {
    try {
      window.localStorage.setItem(PREVIEW_VOLUME_KEY, String(vol));
    } catch (_) {
      // non-fatal
    }
  }

  function applyPreviewVolume() {
    const effectiveVol = state.preview.muted ? 0 : state.preview.volume;
    const audio = el("previewAudio");
    if (audio) {
      audio.volume = Math.min(1, Math.max(0, state.preview.volume));
      audio.muted = Boolean(state.preview.muted);
    }
    if (ytPlayerInstance && ytPlayerReady) {
      try {
        ytPlayerInstance.setVolume(Math.round(state.preview.volume * 100));
        if (state.preview.muted || state.preview.volume === 0) {
          ytPlayerInstance.mute();
        } else {
          ytPlayerInstance.unMute();
        }
      } catch (_) {}
    }

    const slider = el("miniVolumeSlider");
    if (slider) {
      slider.value = String(effectiveVol);
      slider.style.setProperty("--vol-pct", `${(effectiveVol * 100).toFixed(1)}%`);
    }
    const muteBtn = el("miniMuteBtn");
    if (muteBtn) {
      const isMuted = state.preview.muted || state.preview.volume === 0;
      const volIcon = muteBtn.querySelector(".mini-icon-vol");
      const mutedIcon = muteBtn.querySelector(".mini-icon-muted");
      if (volIcon) volIcon.classList.toggle("hidden", isMuted);
      if (mutedIcon) mutedIcon.classList.toggle("hidden", !isMuted);
      muteBtn.title = isMuted ? "Unmute" : "Mute";
    }
  }

  function getPreviewNavigableList() {
    if (!state.preview.open || !state.preview.videoId) {
      return { list: [], index: -1 };
    }
    const findIdx = (arr) => {
      if (state.preview.track && state.preview.track.playlist_index != null) {
        const exact = arr.findIndex(
          (t) =>
            t.video_id === state.preview.videoId &&
            t.playlist_index === state.preview.track.playlist_index
        );
        if (exact !== -1) return exact;
      }
      return arr.findIndex((t) => t.video_id === state.preview.videoId);
    };

    if (state.activePlaylistId && state.preview.playlistId === state.activePlaylistId) {
      const filtered = getFilteredTracks().filter((t) => t.is_available && t.video_id);
      const fIdx = findIdx(filtered);
      if (fIdx !== -1) {
        return { list: filtered, index: fIdx };
      }
      const allTracks = (
        (state.activePlaylistDetail && state.activePlaylistDetail.tracks) ||
        []
      ).filter((t) => t.is_available && t.video_id);
      const aIdx = findIdx(allTracks);
      if (aIdx !== -1) {
        return { list: allTracks, index: aIdx };
      }
    }
    return { list: [], index: -1 };
  }

  function updateMiniPlayerPrevNextState() {
    const prevBtn = el("miniPrevBtn");
    const nextBtn = el("miniNextBtn");
    if (!prevBtn || !nextBtn) return;
    if (!state.preview.open) {
      prevBtn.disabled = true;
      nextBtn.disabled = true;
      return;
    }
    const { list, index } = getPreviewNavigableList();
    prevBtn.disabled = index <= 0;
    nextBtn.disabled = index === -1 || index >= list.length - 1;
  }

  function updateMiniPlayerSelectionState() {
    const btn = el("miniSelectTrackBtn");
    const txt = el("miniSelectTrackText");
    if (!btn || !txt) return;
    if (!state.preview.open || !state.preview.videoId) {
      btn.classList.add("hidden");
      return;
    }
    const inActivePlaylist =
      Boolean(state.activePlaylistId) &&
      state.preview.playlistId === state.activePlaylistId &&
      Boolean(
        state.activePlaylistDetail &&
          Array.isArray(state.activePlaylistDetail.tracks) &&
          state.activePlaylistDetail.tracks.some(
            (t) => t.is_available && t.video_id === state.preview.videoId
          )
      );
    if (!inActivePlaylist) {
      btn.classList.add("hidden");
      return;
    }
    btn.classList.remove("hidden");
    const selected = state.selectedVideoIds.has(state.preview.videoId);
    btn.classList.toggle("is-selected", selected);
    txt.textContent = selected ? "✓ Selected" : "+ Select";
    btn.title = selected
      ? "Selected for download / iPod sync (click to unselect)"
      : "Select this track for download or iPod sync";
  }

  function renderMiniPlayerScrubber() {
    const curEl = el("miniCurrentTime");
    const durEl = el("miniDuration");
    const slider = el("miniSeekSlider");
    if (!curEl || !durEl || !slider) return;

    const dur = state.preview.duration > 0 ? state.preview.duration : 0;
    const cur = Math.max(0, dur > 0 ? Math.min(state.preview.currentTime, dur) : state.preview.currentTime);
    curEl.textContent = formatPlayerTime(cur, false);
    durEl.textContent = formatPlayerTime(dur, true);

    const pct = dur > 0 ? Math.min(100, Math.max(0, (cur / dur) * 100)) : 0;
    slider.value = String(pct);
    slider.style.setProperty("--seek-pct", `${pct.toFixed(2)}%`);
    slider.disabled = Boolean(state.preview.error) || dur <= 0;
  }

  function renderMiniPlayerState() {
    const playerEl = el("miniPlayer");
    const mainEl = el("mainContent");
    if (!playerEl) return;

    if (!state.preview.open || !state.preview.track) {
      playerEl.classList.add("hidden");
      if (mainEl) mainEl.classList.remove("has-mini-player");
      return;
    }

    playerEl.classList.remove("hidden");
    if (mainEl) mainEl.classList.add("has-mini-player");

    const tr = state.preview.track;
    const coverEl = el("miniPlayerCover");
    const desiredCover = tr.cover_url || FALLBACK_ART;
    if (coverEl.dataset.currentSrc !== desiredCover) {
      coverEl.dataset.currentSrc = desiredCover;
      coverEl.src = desiredCover;
      coverEl.onerror = () => {
        coverEl.src = FALLBACK_ART;
      };
    }

    const titleEl = el("miniPlayerTitle");
    titleEl.textContent = tr.title || "Untitled";
    titleEl.title = tr.title || "Untitled";

    const badgeEl = el("miniPlayerStatusBadge");
    const subEl = el("miniPlayerSub");
    if (state.preview.error) {
      badgeEl.textContent = "Error";
      badgeEl.classList.add("is-error");
      badgeEl.classList.remove("hidden");
      subEl.textContent = state.preview.error;
      subEl.title = state.preview.error;
      subEl.classList.add("is-error");
    } else {
      subEl.classList.remove("is-error");
      const artist = tr.artist || "Unknown Artist";
      const album = tr.album ? ` · ${tr.album}` : "";
      subEl.textContent = `${artist}${album}`;
      subEl.title = `${artist}${album}`;
      if (state.preview.loading) {
        badgeEl.textContent = "Loading…";
        badgeEl.classList.remove("is-error", "hidden");
      } else {
        badgeEl.classList.add("hidden");
        badgeEl.classList.remove("is-error");
      }
    }

    const playBtn = el("miniPlayPauseBtn");
    const iconPlay = playBtn.querySelector(".mini-icon-play");
    const iconPause = playBtn.querySelector(".mini-icon-pause");
    const spinner = playBtn.querySelector(".mini-spinner");
    if (state.preview.loading) {
      iconPlay.classList.add("hidden");
      iconPause.classList.add("hidden");
      spinner.classList.remove("hidden");
      playBtn.title = "Loading audio stream…";
    } else if (state.preview.playing) {
      iconPlay.classList.add("hidden");
      iconPause.classList.remove("hidden");
      spinner.classList.add("hidden");
      playBtn.title = "Pause (Space)";
    } else {
      iconPlay.classList.remove("hidden");
      iconPause.classList.add("hidden");
      spinner.classList.add("hidden");
      playBtn.title = state.preview.error ? "Retry preview" : "Play (Space)";
    }

    const miniEditBtn = el("miniEditMetaBtn");
    if (miniEditBtn) {
      const canEdit = Boolean(tr.video_id && tr.is_available !== false);
      miniEditBtn.classList.toggle("hidden", !canEdit);
      miniEditBtn.classList.toggle("is-edited", Boolean(tr.has_custom_metadata));
      miniEditBtn.title = tr.has_custom_metadata
        ? "Edit custom metadata (saved)"
        : "Edit track metadata before download";
    }

    updateMiniPlayerSelectionState();
    updateMiniPlayerPrevNextState();
  }

  function clearYtPollTimer() {
    if (ytPollTimer) {
      clearInterval(ytPollTimer);
      ytPollTimer = null;
    }
  }

  function stopYtFallback() {
    clearYtPollTimer();
    if (ytPlayerInstance && ytPlayerReady) {
      try {
        ytPlayerInstance.stopVideo();
      } catch (_) {}
    }
  }

  function ensureYtIframeApi() {
    if (window.YT && window.YT.Player) {
      return Promise.resolve(window.YT);
    }
    if (ytApiPromise) return ytApiPromise;
    ytApiPromise = new Promise((resolve, reject) => {
      const prevReady = window.onYouTubeIframeAPIReady;
      const timeoutId = setTimeout(() => {
        ytApiPromise = null;
        reject(new Error("YouTube player API timed out."));
      }, 12000);
      window.onYouTubeIframeAPIReady = () => {
        clearTimeout(timeoutId);
        if (typeof prevReady === "function") prevReady();
        resolve(window.YT);
      };
      const script = document.createElement("script");
      script.src = "https://www.youtube.com/iframe_api";
      script.async = true;
      script.onerror = () => {
        clearTimeout(timeoutId);
        ytApiPromise = null;
        reject(new Error("Could not load YouTube fallback player."));
      };
      document.head.appendChild(script);
    });
    return ytApiPromise;
  }

  function startYtPollTimer() {
    clearYtPollTimer();
    ytPollTimer = setInterval(() => {
      if (!state.preview.open || state.preview.mode !== "yt" || !ytPlayerInstance || !ytPlayerReady) {
        clearYtPollTimer();
        return;
      }
      try {
        const cur = ytPlayerInstance.getCurrentTime();
        const dur = ytPlayerInstance.getDuration();
        if (Number.isFinite(cur) && cur >= 0) {
          state.preview.currentTime = cur;
        }
        if (Number.isFinite(dur) && dur > 0) {
          state.preview.duration = dur;
        }
        if (!state.preview.isScrubbing) {
          renderMiniPlayerScrubber();
        }
      } catch (_) {}
    }, 250);
  }

  async function startYtFallbackPreview(videoId, reqSeq) {
    state.preview.mode = "yt";
    const audio = el("previewAudio");
    if (audio) {
      audio.pause();
      audio.removeAttribute("src");
      audio.load();
    }
    try {
      const YT = await ensureYtIframeApi();
      if (reqSeq !== state.preview.seq || !state.preview.open) return;

      if (ytPlayerInstance && ytPlayerReady) {
        applyPreviewVolume();
        ytPlayerInstance.loadVideoById(videoId);
        startYtPollTimer();
        return;
      }

      const host = el("ytFallbackHost");
      host.textContent = "";
      const mount = document.createElement("div");
      host.appendChild(mount);
      ytPlayerReady = false;
      ytPlayerInstance = new YT.Player(mount, {
        width: "1",
        height: "1",
        videoId,
        playerVars: {
          autoplay: 1,
          controls: 0,
          disablekb: 1,
          playsinline: 1,
          rel: 0,
          origin: window.location.origin,
        },
        events: {
          onReady: () => {
            ytPlayerReady = true;
            applyPreviewVolume();
            if (state.preview.open && state.preview.mode === "yt" && state.preview.videoId) {
              if (state.preview.videoId !== videoId) {
                ytPlayerInstance.loadVideoById(state.preview.videoId);
              } else {
                ytPlayerInstance.playVideo();
              }
              startYtPollTimer();
            }
          },
          onStateChange: (ev) => {
            if (!state.preview.open || state.preview.mode !== "yt") return;
            const st = ev.data;
            if (st === YT.PlayerState.PLAYING) {
              state.preview.loading = false;
              state.preview.playing = true;
              state.preview.error = null;
              const dur = ytPlayerInstance.getDuration();
              if (Number.isFinite(dur) && dur > 0) state.preview.duration = dur;
              if (state.preview.pendingSeekTime != null) {
                const target = state.preview.pendingSeekTime;
                state.preview.pendingSeekTime = null;
                ytPlayerInstance.seekTo(target, true);
              }
              startYtPollTimer();
            } else if (st === YT.PlayerState.BUFFERING) {
              state.preview.loading = true;
            } else if (st === YT.PlayerState.PAUSED) {
              state.preview.loading = false;
              state.preview.playing = false;
            } else if (st === YT.PlayerState.ENDED) {
              state.preview.loading = false;
              state.preview.playing = false;
              state.preview.currentTime = 0;
              clearYtPollTimer();
              renderMiniPlayerScrubber();
            }
            renderMiniPlayerState();
            syncPreviewRowIndicators();
          },
          onError: () => {
            if (!state.preview.open || state.preview.mode !== "yt") return;
            clearYtPollTimer();
            state.preview.loading = false;
            state.preview.playing = false;
            state.preview.error = "Preview unavailable for this track (restart DewTube server for direct stream).";
            renderMiniPlayerState();
            syncPreviewRowIndicators();
          },
        },
      });
    } catch (err) {
      if (reqSeq !== state.preview.seq) return;
      state.preview.loading = false;
      state.preview.playing = false;
      state.preview.error = err.message || "Could not play preview.";
      renderMiniPlayerState();
      syncPreviewRowIndicators();
    }
  }

  function startTrackPreview(track, playlistId = null) {
    if (!track || !track.is_available || !track.video_id) return;

    const reqSeq = ++state.preview.seq;
    const resolvedPlaylistId =
      playlistId || track.playlist_id || state.activePlaylistId || null;

    state.preview.open = true;
    state.preview.videoId = track.video_id;
    state.preview.playlistId = resolvedPlaylistId;
    state.preview.track = { ...track };
    state.preview.loading = true;
    state.preview.playing = false;
    state.preview.error = null;
    state.preview.currentTime = 0;
    state.preview.duration =
      Number(track.duration_seconds) > 0 ? Number(track.duration_seconds) : 0;
    state.preview.isScrubbing = false;
    state.preview.pendingSeekTime = null;

    renderMiniPlayerState();
    renderMiniPlayerScrubber();
    syncPreviewRowIndicators();

    if (state.preview.backendUnsupported) {
      startYtFallbackPreview(track.video_id, reqSeq);
      return;
    }

    stopYtFallback();
    state.preview.mode = "audio";
    const audio = el("previewAudio");
    applyPreviewVolume();
    audio.src = `/api/preview/${encodeURIComponent(track.video_id)}`;
    audio.load();
    const playPromise = audio.play();
    if (playPromise && typeof playPromise.catch === "function") {
      playPromise.catch((err) => {
        if (reqSeq !== state.preview.seq) return;
        if (err && err.name === "AbortError") return;
        if (err && err.name === "NotAllowedError") {
          state.preview.loading = false;
          state.preview.playing = false;
          renderMiniPlayerState();
          syncPreviewRowIndicators();
        }
      });
    }
  }

  function togglePreviewPlayPause() {
    if (!state.preview.open || !state.preview.track) return;
    if (state.preview.error) {
      startTrackPreview(state.preview.track, state.preview.playlistId);
      return;
    }

    if (state.preview.mode === "yt") {
      if (!ytPlayerInstance || !ytPlayerReady) return;
      if (state.preview.playing) {
        ytPlayerInstance.pauseVideo();
      } else {
        ytPlayerInstance.playVideo();
      }
      return;
    }

    const audio = el("previewAudio");
    if (!audio) return;
    if (state.preview.playing || (!audio.paused && state.preview.loading)) {
      audio.pause();
      state.preview.playing = false;
      state.preview.loading = false;
      renderMiniPlayerState();
      syncPreviewRowIndicators();
    } else {
      const reqSeq = state.preview.seq;
      const p = audio.play();
      if (p && typeof p.catch === "function") {
        p.catch((err) => {
          if (reqSeq !== state.preview.seq) return;
          if (err && err.name === "AbortError") return;
          state.preview.loading = false;
          state.preview.playing = false;
          renderMiniPlayerState();
          syncPreviewRowIndicators();
        });
      }
    }
  }

  function handleTrackPreviewClick(track) {
    if (!track || !track.is_available || !track.video_id) return;
    if (state.preview.open && state.preview.videoId === track.video_id) {
      togglePreviewPlayPause();
      return;
    }
    startTrackPreview(track, state.activePlaylistId);
  }

  function seekPreviewToFraction(fraction) {
    if (!state.preview.open || state.preview.error) return;
    const clamped = Math.min(1, Math.max(0, Number(fraction) || 0));
    const dur = state.preview.duration > 0 ? state.preview.duration : 0;
    if (dur <= 0) return;
    const targetSec = clamped * dur;
    state.preview.currentTime = targetSec;
    renderMiniPlayerScrubber();

    if (state.preview.mode === "yt") {
      if (ytPlayerInstance && ytPlayerReady) {
        try {
          ytPlayerInstance.seekTo(targetSec, true);
        } catch (_) {}
      } else {
        state.preview.pendingSeekTime = targetSec;
      }
      return;
    }

    const audio = el("previewAudio");
    if (!audio) return;
    if (audio.readyState >= 1) {
      try {
        audio.currentTime = targetSec;
      } catch (_) {}
    } else {
      state.preview.pendingSeekTime = targetSec;
    }
  }

  function skipPreviewTrack(delta) {
    if (!state.preview.open) return;
    const { list, index } = getPreviewNavigableList();
    if (index === -1) return;
    const nextTrack = list[index + delta];
    if (nextTrack) {
      startTrackPreview(nextTrack, state.activePlaylistId);
    }
  }

  function closeMiniPlayer() {
    state.preview.seq += 1;
    state.preview.open = false;
    state.preview.videoId = null;
    state.preview.playlistId = null;
    state.preview.track = null;
    state.preview.playing = false;
    state.preview.loading = false;
    state.preview.error = null;
    state.preview.currentTime = 0;
    state.preview.duration = 0;
    state.preview.isScrubbing = false;
    state.preview.pendingSeekTime = null;
    const audio = el("previewAudio");
    if (audio) {
      audio.pause();
      audio.removeAttribute("src");
      audio.load();
    }
    stopYtFallback();
    renderMiniPlayerState();
    syncPreviewRowIndicators();
  }

  function bindPreviewAudioEvents() {
    const audio = el("previewAudio");
    if (!audio) return;

    audio.addEventListener("loadedmetadata", () => {
      if (!state.preview.open || state.preview.mode !== "audio") return;
      if (Number.isFinite(audio.duration) && audio.duration > 0) {
        state.preview.duration = audio.duration;
      }
      if (state.preview.pendingSeekTime != null && audio.readyState >= 1) {
        const target = Math.min(
          Math.max(0, state.preview.pendingSeekTime),
          state.preview.duration || Infinity
        );
        state.preview.pendingSeekTime = null;
        try {
          audio.currentTime = target;
        } catch (_) {}
      }
      renderMiniPlayerScrubber();
    });

    audio.addEventListener("durationchange", () => {
      if (!state.preview.open || state.preview.mode !== "audio") return;
      if (Number.isFinite(audio.duration) && audio.duration > 0) {
        state.preview.duration = audio.duration;
        if (!state.preview.isScrubbing) {
          renderMiniPlayerScrubber();
        }
      }
    });

    audio.addEventListener("canplay", () => {
      if (!state.preview.open || state.preview.mode !== "audio") return;
      if (!audio.paused) {
        state.preview.loading = false;
        state.preview.playing = true;
      }
      renderMiniPlayerState();
      syncPreviewRowIndicators();
    });

    audio.addEventListener("playing", () => {
      if (!state.preview.open || state.preview.mode !== "audio") return;
      state.preview.loading = false;
      state.preview.playing = true;
      state.preview.error = null;
      renderMiniPlayerState();
      syncPreviewRowIndicators();
    });

    audio.addEventListener("waiting", () => {
      if (!state.preview.open || state.preview.mode !== "audio") return;
      if (!audio.paused) {
        state.preview.loading = true;
        renderMiniPlayerState();
        syncPreviewRowIndicators();
      }
    });

    audio.addEventListener("pause", () => {
      if (!state.preview.open || state.preview.mode !== "audio") return;
      if (!audio.paused) return;
      state.preview.playing = false;
      renderMiniPlayerState();
      syncPreviewRowIndicators();
    });

    audio.addEventListener("timeupdate", () => {
      if (!state.preview.open || state.preview.mode !== "audio") return;
      state.preview.currentTime = audio.currentTime || 0;
      if (Number.isFinite(audio.duration) && audio.duration > 0) {
        state.preview.duration = audio.duration;
      }
      if (!state.preview.isScrubbing) {
        renderMiniPlayerScrubber();
      }
    });

    audio.addEventListener("ended", () => {
      if (!state.preview.open || state.preview.mode !== "audio") return;
      state.preview.playing = false;
      state.preview.loading = false;
      state.preview.currentTime = 0;
      try {
        audio.currentTime = 0;
      } catch (_) {}
      renderMiniPlayerState();
      renderMiniPlayerScrubber();
      syncPreviewRowIndicators();
    });

    audio.addEventListener("error", async () => {
      if (!state.preview.open || state.preview.mode !== "audio" || !state.preview.videoId) {
        return;
      }
      const attrSrc = audio.getAttribute("src") || "";
      const expectedPath = `/api/preview/${encodeURIComponent(state.preview.videoId)}`;
      if (!attrSrc || !attrSrc.endsWith(expectedPath)) {
        return;
      }
      const failedVid = state.preview.videoId;
      const errSeq = state.preview.seq;
      let detailMsg = "Could not load audio preview for this track.";

      try {
        const probe = await fetch(`/api/preview/${encodeURIComponent(failedVid)}`, {
          headers: { Range: "bytes=0-0" },
        });
        if (errSeq !== state.preview.seq) return;
        const previewHdr = probe.headers.get("x-dewtube-preview");
        if (probe.status === 404 && !previewHdr) {
          // Live server process predates /api/preview route; switch transparently to YT IFrame fallback
          state.preview.backendUnsupported = true;
          startYtFallbackPreview(failedVid, errSeq);
          return;
        }
        if (!probe.ok) {
          const errJson = await probe.json().catch(() => null);
          if (errJson && errJson.detail) {
            detailMsg = errJson.detail;
          }
        }
      } catch (_) {
        // Network error
      }

      if (errSeq !== state.preview.seq) return;
      state.preview.loading = false;
      state.preview.playing = false;
      state.preview.error = detailMsg;
      renderMiniPlayerState();
      syncPreviewRowIndicators();
    });

    // Mini Player Controls
    el("miniPlayPauseBtn").addEventListener("click", () => togglePreviewPlayPause());
    el("miniPrevBtn").addEventListener("click", () => skipPreviewTrack(-1));
    el("miniNextBtn").addEventListener("click", () => skipPreviewTrack(1));
    el("miniCloseBtn").addEventListener("click", () => closeMiniPlayer());

    el("miniSelectTrackBtn").addEventListener("click", () => {
      if (!state.preview.open || !state.preview.videoId) return;
      if (state.preview.playlistId !== state.activePlaylistId) return;
      const nextChecked = !state.selectedVideoIds.has(state.preview.videoId);
      setTrackSelected(state.preview.videoId, nextChecked);
    });

    const miniEditBtn = el("miniEditMetaBtn");
    if (miniEditBtn) {
      miniEditBtn.addEventListener("click", () => {
        if (!state.preview.open || !state.preview.track) return;
        openMetadataModal(state.preview.track);
      });
    }

    const seekSlider = el("miniSeekSlider");
    seekSlider.addEventListener("pointerdown", () => {
      state.preview.isScrubbing = true;
    });
    seekSlider.addEventListener("input", () => {
      state.preview.isScrubbing = true;
      const pct = Number(seekSlider.value) || 0;
      seekSlider.style.setProperty("--seek-pct", `${pct.toFixed(2)}%`);
      if (state.preview.duration > 0) {
        el("miniCurrentTime").textContent = formatPlayerTime(
          (pct / 100) * state.preview.duration,
          false
        );
      }
    });
    seekSlider.addEventListener("change", () => {
      const pct = Number(seekSlider.value) || 0;
      state.preview.isScrubbing = false;
      seekPreviewToFraction(pct / 100);
    });
    window.addEventListener("pointerup", () => {
      if (state.preview.isScrubbing) {
        state.preview.isScrubbing = false;
      }
    });

    const volSlider = el("miniVolumeSlider");
    volSlider.addEventListener("input", () => {
      const val = Math.min(1, Math.max(0, Number(volSlider.value) || 0));
      state.preview.volume = val;
      if (val > 0) {
        state.preview.lastNonZeroVolume = val;
        state.preview.muted = false;
        persistPreviewVolume(val);
      } else {
        state.preview.muted = true;
        persistPreviewVolume(0);
      }
      applyPreviewVolume();
    });

    el("miniMuteBtn").addEventListener("click", () => {
      if (state.preview.muted || state.preview.volume === 0) {
        state.preview.muted = false;
        if (state.preview.volume === 0) {
          state.preview.volume = state.preview.lastNonZeroVolume || 0.85;
        }
        persistPreviewVolume(state.preview.volume);
      } else {
        state.preview.lastNonZeroVolume = state.preview.volume;
        state.preview.muted = true;
      }
      applyPreviewVolume();
    });
  }

  // --- Pre-Download Track Metadata Editor ---

  const RESERVED_FAT32_NAMES = new Set([
    "CON",
    "PRN",
    "AUX",
    "NUL",
    "COM1",
    "COM2",
    "COM3",
    "COM4",
    "COM5",
    "COM6",
    "COM7",
    "COM8",
    "COM9",
    "LPT1",
    "LPT2",
    "LPT3",
    "LPT4",
    "LPT5",
    "LPT6",
    "LPT7",
    "LPT8",
    "LPT9",
  ]);
  const utf8Encoder = new TextEncoder();

  function truncateUtf8Str(text, maxBytes) {
    if (!text || maxBytes <= 0) return "";
    if (utf8Encoder.encode(text).length <= maxBytes) return text;
    let out = "";
    let used = 0;
    for (const ch of text) {
      const chBytes = utf8Encoder.encode(ch).length;
      if (used + chBytes > maxBytes) break;
      out += ch;
      used += chBytes;
    }
    return out;
  }

  function sanitizePathComponent(value, fallback, maxBytes) {
    const raw = value ? String(value).normalize("NFC") : "";
    let cleaned = raw
      .replace(/[\x00-\x1f\x7f]/g, "")
      .replace(/[:/\\|]+/g, " - ")
      .replace(/[*?"<>]/g, "")
      .replace(/\s+/g, " ")
      .replace(/^[. ]+|[. ]+$/g, "");
    if (maxBytes > 0) {
      cleaned = truncateUtf8Str(cleaned, maxBytes).replace(/^[. ]+|[. ]+$/g, "");
    }
    if (!cleaned) cleaned = fallback;
    const stemUpper = cleaned.split(".", 1)[0].trim().toUpperCase();
    if (RESERVED_FAT32_NAMES.has(stemUpper)) {
      cleaned = `_${cleaned}`;
      if (maxBytes > 0) {
        cleaned = truncateUtf8Str(cleaned, maxBytes).replace(/[. ]+$/g, "");
      }
    }
    return cleaned.normalize("NFC");
  }

  function buildRockboxTrackRelpathPreview({
    folderArtist,
    album,
    title,
    trackNumber,
    discNumber,
    totalDiscs,
    audioFormat,
  }) {
    const safeArtist = sanitizePathComponent(folderArtist, "Unknown Artist", 60);
    const safeAlbum = sanitizePathComponent(album, "Unknown Album", 60);
    const safeTitle = sanitizePathComponent(title, "Untitled", 80);
    const ext = String(audioFormat || "mp3").toLowerCase() === "m4a" ? "m4a" : "mp3";
    let prefix = "";
    if (Number.isInteger(trackNumber) && trackNumber > 0) {
      const numStr =
        trackNumber < 100 ? String(trackNumber).padStart(2, "0") : String(trackNumber);
      if (
        Number.isInteger(discNumber) &&
        discNumber > 0 &&
        Number.isInteger(totalDiscs) &&
        totalDiscs > 1
      ) {
        prefix = `${discNumber}-${numStr} - `;
      } else {
        prefix = `${numStr} - `;
      }
    }
    return `/Music/${safeArtist}/${safeAlbum}/${prefix}${safeTitle}.${ext}`;
  }

  function createEditPencilSvgIcon() {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("width", "13");
    svg.setAttribute("height", "13");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "2.1");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");
    const p1 = document.createElementNS("http://www.w3.org/2000/svg", "path");
    p1.setAttribute("d", "M12 20h9");
    const p2 = document.createElementNS("http://www.w3.org/2000/svg", "path");
    p2.setAttribute("d", "M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z");
    svg.appendChild(p1);
    svg.appendChild(p2);
    return svg;
  }

  const YT_NOISE_TAG_RE =
    /\s*[\(\[\{]\s*(?:official\s+(?:(?:hd|4k)\s+)?(?:music\s+)?video|official\s+mv|m\/v|mv|official\s+audio|audio|official\s+lyric(?:s)?(?:\s+video)?|lyric(?:s)?(?:\s+video)?|official\s+visualizer|visualizer|hd|4k|hq|full\s+hd|1080p|remastered(?:\s+video)?)\s*[\)\]\}]\s*/gi;

  function cleanYoutubeTitleText(rawTitle) {
    if (!rawTitle) return "";
    let cleaned = String(rawTitle)
      .replace(YT_NOISE_TAG_RE, " ")
      .replace(/\s+\|\s+.*$/, "")
      .replace(/\s+/g, " ")
      .trim();
    cleaned = cleaned.replace(/\s*[-–—]\s*$/, "").trim();
    return cleaned || String(rawTitle).trim();
  }

  function extractArtistTitleSplit(rawTitle) {
    const str = String(rawTitle || "").trim();
    const match = str.match(/^(.+?)\s+[-–—]\s+(.+)$/);
    if (!match) return null;
    const left = cleanYoutubeTitleText(match[1].trim());
    const right = cleanYoutubeTitleText(match[2].trim());
    if (!left || !right) return null;
    return { artist: left, title: right };
  }

  function getTrackOriginalBaseline(track) {
    if (track && track.original_metadata && typeof track.original_metadata === "object") {
      return { ...track.original_metadata };
    }
    return {
      title: (track && track.title) || "Untitled",
      artist: (track && track.artist) || "Unknown Artist",
      album_artist:
        (track && (track.album_artist || track.artist)) || "Unknown Artist",
      album: (track && track.album) || "Unknown Album",
      track_number: track && track.track_number != null ? track.track_number : null,
      total_tracks: track && track.total_tracks != null ? track.total_tracks : null,
      disc_number: track && track.disc_number != null ? track.disc_number : 1,
      total_discs: track && track.total_discs != null ? track.total_discs : 1,
      year: (track && track.year) || null,
      cover_url: (track && track.cover_url) || null,
    };
  }

  function applyOverridesToTrackObject(track, overrides) {
    const orig = getTrackOriginalBaseline(track);
    const updated = {
      ...track,
      ...orig,
      original_metadata: orig,
    };
    const cleanOverrides =
      overrides && typeof overrides === "object" ? { ...overrides } : {};
    const keys = Object.keys(cleanOverrides);
    if (keys.length === 0) {
      updated.has_custom_metadata = false;
      updated.metadata_overrides = {};
      return updated;
    }

    const baseArtist = String(orig.artist || "").trim();
    const baseAlbumArtist = String(orig.album_artist || "").trim();

    if ("title" in cleanOverrides && cleanOverrides.title) {
      updated.title = String(cleanOverrides.title).trim();
    }
    if ("artist" in cleanOverrides && cleanOverrides.artist) {
      const newArtist = String(cleanOverrides.artist).trim();
      updated.artist = newArtist;
      updated.primary_artist = newArtist;
      if (
        !("album_artist" in cleanOverrides) &&
        (!baseAlbumArtist ||
          baseAlbumArtist === baseArtist ||
          baseAlbumArtist === "Unknown Artist")
      ) {
        updated.album_artist = newArtist;
      }
    }
    if ("album_artist" in cleanOverrides) {
      const rawAa = cleanOverrides.album_artist;
      updated.album_artist =
        rawAa != null && String(rawAa).trim()
          ? String(rawAa).trim()
          : String(updated.artist || "Unknown Artist").trim();
    }
    if ("album" in cleanOverrides) {
      const rawAlb = cleanOverrides.album;
      updated.album =
        rawAlb != null && String(rawAlb).trim()
          ? String(rawAlb).trim()
          : "Unknown Album";
    }
    for (const intKey of ["track_number", "total_tracks", "disc_number", "total_discs"]) {
      if (intKey in cleanOverrides) {
        const v = cleanOverrides[intKey];
        updated[intKey] = v == null ? null : Number(v);
      }
    }
    if (
      !updated.album_id &&
      ("album" in cleanOverrides || "track_number" in cleanOverrides) &&
      !("total_tracks" in cleanOverrides)
    ) {
      updated.total_tracks = null;
    }
    if (
      Number.isInteger(updated.track_number) &&
      Number.isInteger(updated.total_tracks) &&
      updated.total_tracks < updated.track_number
    ) {
      if (!("total_tracks" in cleanOverrides)) {
        updated.total_tracks = null;
      } else if (!("track_number" in cleanOverrides)) {
        updated.track_number = null;
      }
    }
    if (
      Number.isInteger(updated.disc_number) &&
      updated.disc_number > 1 &&
      !("total_discs" in cleanOverrides) &&
      (!Number.isInteger(updated.total_discs) ||
        updated.total_discs < updated.disc_number)
    ) {
      updated.total_discs = updated.disc_number;
    } else if (
      Number.isInteger(updated.disc_number) &&
      Number.isInteger(updated.total_discs) &&
      updated.total_discs < updated.disc_number &&
      "total_discs" in cleanOverrides &&
      !("disc_number" in cleanOverrides)
    ) {
      updated.disc_number = updated.total_discs;
    }
    if ("year" in cleanOverrides) {
      const yr = cleanOverrides.year;
      updated.year = yr != null && String(yr).trim() ? String(yr).trim() : null;
    }
    if ("cover_url" in cleanOverrides) {
      const cov = cleanOverrides.cover_url;
      updated.cover_url =
        cov != null && String(cov).trim() ? String(cov).trim() : null;
    }
    updated.has_custom_metadata = true;
    updated.metadata_overrides = cleanOverrides;
    return updated;
  }

  function propagateTrackMetadataInUi(videoId, overrides) {
    if (!videoId) return;
    if (
      state.activePlaylistDetail &&
      Array.isArray(state.activePlaylistDetail.tracks)
    ) {
      state.activePlaylistDetail.tracks = state.activePlaylistDetail.tracks.map((t) =>
        t.video_id === videoId ? applyOverridesToTrackObject(t, overrides) : t
      );
      renderTracksTable();
    }
    if (
      state.preview.open &&
      state.preview.videoId === videoId &&
      state.preview.track
    ) {
      state.preview.track = applyOverridesToTrackObject(
        state.preview.track,
        overrides
      );
      renderMiniPlayerState();
    }
  }

  function parseOptionalIntInput(rawVal) {
    const str = String(rawVal == null ? "" : rawVal).trim();
    if (!str) return { ok: true, value: null };
    if (!/^\+?\d+$/.test(str)) return { ok: false, value: null };
    return { ok: true, value: parseInt(str, 10) };
  }

  function isAnyModalOpen() {
    const authOpen = !el("authModal").classList.contains("hidden");
    const settingsOpen = !el("settingsModal").classList.contains("hidden");
    const metaModal = el("metadataModal");
    const metaOpen = Boolean(metaModal && !metaModal.classList.contains("hidden"));
    return authOpen || settingsOpen || metaOpen;
  }

  function updateMetadataModalLivePreview() {
    if (!state.metadataEditor.open) return;
    const titleVal = el("metaTitleInput").value.trim();
    const artistVal = el("metaArtistInput").value.trim();
    const albumArtistVal = el("metaAlbumArtistInput").value.trim();
    const albumVal = el("metaAlbumInput").value.trim();
    const tnParsed = parseOptionalIntInput(el("metaTrackNumberInput").value);
    const dnParsed = parseOptionalIntInput(el("metaDiscNumberInput").value);
    const tdParsed = parseOptionalIntInput(el("metaTotalDiscsInput").value);
    const coverVal = el("metaCoverUrlInput").value.trim();

    const effDiscNum = dnParsed.ok ? dnParsed.value : 1;
    let effTotalDiscs = tdParsed.ok ? tdParsed.value : 1;
    if (
      effDiscNum != null &&
      effDiscNum > 1 &&
      !state.metadataEditor.dirtyFields.has("total_discs") &&
      (effTotalDiscs == null || effTotalDiscs < effDiscNum)
    ) {
      effTotalDiscs = effDiscNum;
    }

    const folderArtist = albumArtistVal || artistVal || "Unknown Artist";
    const relpath = buildRockboxTrackRelpathPreview({
      folderArtist,
      album: albumVal || "Unknown Album",
      title: titleVal || "Untitled",
      trackNumber: tnParsed.ok ? tnParsed.value : null,
      discNumber: effDiscNum,
      totalDiscs: effTotalDiscs,
      audioFormat: state.settings.audio_format,
    });
    el("metaPathPreview").textContent = relpath;

    const coverImg = el("metaCoverPreview");
    const isSafePreviewUrl =
      coverVal.startsWith("https://") ||
      coverVal.startsWith("http://") ||
      /^\/api\/artwork\/[0-9a-f]{64}\.jpg$/.test(coverVal);
    const desiredSrc = isSafePreviewUrl ? coverVal : FALLBACK_ART;
    if (coverImg.dataset.currentSrc !== desiredSrc) {
      coverImg.dataset.currentSrc = desiredSrc;
      coverImg.src = desiredSrc;
      coverImg.onerror = () => {
        coverImg.src = FALLBACK_ART;
      };
    }

    const splitCandidate = extractArtistTitleSplit(titleVal);
    el("metaSplitArtistTitleBtn").classList.toggle("hidden", !splitCandidate);

    const hasPriorEdits = Boolean(
      state.metadataEditor.track && state.metadataEditor.track.has_custom_metadata
    );
    const hasDirty = state.metadataEditor.dirtyFields.size > 0;
    el("resetMetadataBtn").classList.toggle("hidden", !(hasPriorEdits || hasDirty));
  }

  function openMetadataModal(track) {
    if (!track || !track.video_id || track.is_available === false) return;

    const orig = getTrackOriginalBaseline(track);
    const existingOverrides =
      track.metadata_overrides && typeof track.metadata_overrides === "object"
        ? track.metadata_overrides
        : {};

    state.metadataEditor.open = true;
    state.metadataEditor.videoId = track.video_id;
    state.metadataEditor.track = { ...track, original_metadata: orig };
    state.metadataEditor.original = orig;
    state.metadataEditor.dirtyFields = new Set();
    state.metadataEditor.saving = false;
    state.metadataEditor.uploadingCover = false;

    const curTitle = track.title || "";
    const curArtist = track.artist || "";
    const curAlbumArtist = track.album_artist || curArtist || "";
    const curAlbum = track.album || "";
    const hasExplicitTrackNull =
      Object.prototype.hasOwnProperty.call(existingOverrides, "track_number") &&
      existingOverrides.track_number == null;
    const curTrackNum = hasExplicitTrackNull
      ? ""
      : track.track_number != null
        ? String(track.track_number)
        : "";
    const curTotalTracks =
      track.total_tracks != null ? String(track.total_tracks) : "";
    const hasExplicitDiscNull =
      Object.prototype.hasOwnProperty.call(existingOverrides, "disc_number") &&
      existingOverrides.disc_number == null;
    const hasExplicitTotalDiscsNull =
      Object.prototype.hasOwnProperty.call(existingOverrides, "total_discs") &&
      existingOverrides.total_discs == null;
    const curDiscNum = hasExplicitDiscNull
      ? ""
      : track.disc_number != null
        ? String(track.disc_number)
        : "1";
    const curTotalDiscs = hasExplicitTotalDiscsNull
      ? ""
      : track.total_discs != null
        ? String(track.total_discs)
        : "1";
    const curYear = track.year != null ? String(track.year) : "";
    const curCover = track.cover_url != null ? String(track.cover_url) : "";

    state.metadataEditor.albumArtistAutoSync =
      !curAlbumArtist || curAlbumArtist === curArtist;

    el("metaTitleInput").value = curTitle;
    el("metaArtistInput").value = curArtist;
    el("metaAlbumArtistInput").value = curAlbumArtist;
    el("metaAlbumInput").value = curAlbum;
    el("metaTrackNumberInput").value = curTrackNum;
    el("metaTotalTracksInput").value = curTotalTracks;
    el("metaDiscNumberInput").value = curDiscNum;
    el("metaTotalDiscsInput").value = curTotalDiscs;
    el("metaYearInput").value = curYear;
    el("metaCoverUrlInput").value = curCover;

    const origLine = `YouTube Music: ${orig.title || "Untitled"} · ${orig.artist || "Unknown Artist"}`;
    const origEl = el("metaOriginalSummary");
    origEl.textContent = origLine;
    origEl.title = origLine;

    el("metaEditedBadge").classList.toggle("hidden", !track.has_custom_metadata);
    el("metaErrorBox").classList.add("hidden");
    el("metaErrorBox").textContent = "";
    el("saveMetadataBtn").disabled = false;
    el("saveMetadataBtn").textContent = "Save Metadata";
    el("metaUploadCoverBtn").disabled = false;
    el("metaUploadCoverBtn").textContent = "↑ Upload Cover…";

    el("metadataModal").classList.remove("hidden");
    updateMetadataModalLivePreview();
    if (typeof el("metaTitleInput").focus === "function") {
      el("metaTitleInput").focus();
    }
  }

  function closeMetadataModal() {
    if (state.metadataEditor.saving) return;
    state.metadataEditor.open = false;
    state.metadataEditor.videoId = null;
    state.metadataEditor.track = null;
    state.metadataEditor.original = null;
    state.metadataEditor.dirtyFields.clear();
    el("metadataModal").classList.add("hidden");
    el("metaErrorBox").classList.add("hidden");
  }

  function showMetadataError(message) {
    const errBox = el("metaErrorBox");
    errBox.textContent = message;
    errBox.classList.remove("hidden");
  }

  async function submitMetadataModalForm(ev) {
    if (ev) ev.preventDefault();
    if (!state.metadataEditor.open || !state.metadataEditor.videoId || state.metadataEditor.saving) {
      return;
    }

    const errBox = el("metaErrorBox");
    errBox.classList.add("hidden");

    const title = el("metaTitleInput").value.trim();
    const artist = el("metaArtistInput").value.trim();
    const albumArtistRaw = el("metaAlbumArtistInput").value.trim();
    const album = el("metaAlbumInput").value.trim();
    const yearRaw = el("metaYearInput").value.trim();
    const coverRaw = el("metaCoverUrlInput").value.trim();

    if (!title) {
      showMetadataError("Track title cannot be empty.");
      return;
    }
    if (!artist) {
      showMetadataError("Artist cannot be empty.");
      return;
    }
    if (!album) {
      showMetadataError("Album cannot be empty.");
      return;
    }

    const tnRes = parseOptionalIntInput(el("metaTrackNumberInput").value);
    if (!tnRes.ok || (tnRes.value != null && (tnRes.value < 1 || tnRes.value > 9999))) {
      showMetadataError("Track number must be between 1 and 9999 (or blank).");
      return;
    }
    const ttRes = parseOptionalIntInput(el("metaTotalTracksInput").value);
    if (!ttRes.ok || (ttRes.value != null && (ttRes.value < 1 || ttRes.value > 9999))) {
      showMetadataError("Total tracks must be between 1 and 9999 (or blank).");
      return;
    }
    const dnRes = parseOptionalIntInput(el("metaDiscNumberInput").value);
    if (!dnRes.ok || (dnRes.value != null && (dnRes.value < 1 || dnRes.value > 99))) {
      showMetadataError("Disc number must be between 1 and 99 (or blank).");
      return;
    }
    const tdRes = parseOptionalIntInput(el("metaTotalDiscsInput").value);
    if (!tdRes.ok || (tdRes.value != null && (tdRes.value < 1 || tdRes.value > 99))) {
      showMetadataError("Total discs must be between 1 and 99 (or blank).");
      return;
    }

    let totalTracks = ttRes.value;
    const hasAlbumId = Boolean(
      state.metadataEditor.track && state.metadataEditor.track.album_id
    );
    const existingOverrides =
      (state.metadataEditor.track &&
        state.metadataEditor.track.metadata_overrides &&
        typeof state.metadataEditor.track.metadata_overrides === "object" &&
        state.metadataEditor.track.metadata_overrides) ||
      {};
    const hadExplicitCustomTotalTracks =
      Object.prototype.hasOwnProperty.call(existingOverrides, "total_tracks") &&
      existingOverrides.total_tracks != null;
    if (
      !hasAlbumId &&
      !hadExplicitCustomTotalTracks &&
      !state.metadataEditor.dirtyFields.has("total_tracks") &&
      (state.metadataEditor.dirtyFields.has("album") ||
        state.metadataEditor.dirtyFields.has("track_number"))
    ) {
      totalTracks = null;
    }

    if (tnRes.value != null && totalTracks != null && totalTracks < tnRes.value) {
      showMetadataError("Total tracks cannot be less than track number.");
      return;
    }

    let discNumber = dnRes.value;
    let totalDiscs = tdRes.value;
    if (
      discNumber != null &&
      discNumber > 1 &&
      !state.metadataEditor.dirtyFields.has("total_discs") &&
      (totalDiscs == null || totalDiscs < discNumber)
    ) {
      totalDiscs = discNumber;
    }
    if (discNumber != null && totalDiscs != null && totalDiscs < discNumber) {
      showMetadataError("Total discs cannot be less than disc number.");
      return;
    }

    let year = null;
    if (yearRaw) {
      if (!/^\d{4}$/.test(yearRaw)) {
        showMetadataError("Year must be a 4-digit year (e.g. 2001).");
        return;
      }
      const yrNum = parseInt(yearRaw, 10);
      if (yrNum < 1000 || yrNum > 2999) {
        showMetadataError("Year must be between 1000 and 2999.");
        return;
      }
      year = yearRaw;
    }

    let coverUrl = null;
    if (coverRaw) {
      const validHttp = /^https?:\/\/\S+$/.test(coverRaw);
      const validLocal = /^\/api\/artwork\/[0-9a-f]{64}\.jpg$/.test(coverRaw);
      if (!validHttp && !validLocal) {
        showMetadataError(
          "Cover art URL must start with https:// or http:// (or upload an image)."
        );
        return;
      }
      coverUrl = coverRaw;
    }

    const orig = state.metadataEditor.original || {};
    const formValues = {
      title,
      artist,
      album_artist: albumArtistRaw || null,
      album,
      track_number: tnRes.value,
      total_tracks: totalTracks,
      disc_number: discNumber,
      total_discs: totalDiscs,
      year,
      cover_url: coverUrl,
    };

    const origNormalized = {
      title: String(orig.title || "").trim(),
      artist: String(orig.artist || "").trim(),
      album_artist: orig.album_artist ? String(orig.album_artist).trim() : null,
      album: String(orig.album || "").trim(),
      track_number: orig.track_number != null ? Number(orig.track_number) : null,
      total_tracks: orig.total_tracks != null ? Number(orig.total_tracks) : null,
      disc_number: orig.disc_number != null ? Number(orig.disc_number) : 1,
      total_discs: orig.total_discs != null ? Number(orig.total_discs) : 1,
      year: orig.year != null && String(orig.year).trim() ? String(orig.year).trim() : null,
      cover_url:
        orig.cover_url != null && String(orig.cover_url).trim()
          ? String(orig.cover_url).trim()
          : null,
    };

    const payload = {};
    for (const key of Object.keys(formValues)) {
      if (formValues[key] !== origNormalized[key]) {
        payload[key] = formValues[key];
      }
    }
    if ("artist" in payload && !("album_artist" in payload) && formValues.album_artist) {
      payload.album_artist = formValues.album_artist;
    }

    const videoId = state.metadataEditor.videoId;
    const alreadyDownloaded = Boolean(
      state.metadataEditor.track &&
        (state.metadataEditor.track.on_mac || state.metadataEditor.track.on_ipod)
    );
    const saveBtn = el("saveMetadataBtn");
    state.metadataEditor.saving = true;
    saveBtn.disabled = true;
    saveBtn.textContent = "Saving…";

    try {
      let res;
      if (Object.keys(payload).length === 0) {
        res = await api(`/api/tracks/${encodeURIComponent(videoId)}/metadata`, {
          method: "DELETE",
        });
      } else {
        res = await api(`/api/tracks/${encodeURIComponent(videoId)}/metadata`, {
          method: "PUT",
          body: JSON.stringify(payload),
        });
      }
      propagateTrackMetadataInUi(videoId, res.overrides || {});
      state.metadataEditor.saving = false;
      closeMetadataModal();
      showToast(
        res.has_custom_metadata
          ? alreadyDownloaded
            ? "Metadata saved — run Download or Sync to re-tag existing files."
            : "Metadata saved — will be embedded when downloaded."
          : alreadyDownloaded
            ? "Metadata reset — run Download or Sync to re-tag existing files."
            : "Metadata matches YouTube Music defaults.",
        "success"
      );
    } catch (err) {
      showMetadataError(err.message || "Failed to save metadata.");
      state.metadataEditor.saving = false;
      saveBtn.disabled = false;
      saveBtn.textContent = "Save Metadata";
    }
  }

  async function resetCurrentTrackMetadata() {
    if (!state.metadataEditor.open || !state.metadataEditor.videoId || state.metadataEditor.saving) {
      return;
    }
    const videoId = state.metadataEditor.videoId;
    const hadSavedCustom = Boolean(
      state.metadataEditor.track && state.metadataEditor.track.has_custom_metadata
    );
    if (!hadSavedCustom) {
      openMetadataModal(
        applyOverridesToTrackObject(state.metadataEditor.track, {})
      );
      return;
    }

    const resetBtn = el("resetMetadataBtn");
    state.metadataEditor.saving = true;
    resetBtn.disabled = true;
    try {
      await api(`/api/tracks/${encodeURIComponent(videoId)}/metadata`, {
        method: "DELETE",
      });
      propagateTrackMetadataInUi(videoId, {});
      state.metadataEditor.saving = false;
      resetBtn.disabled = false;
      closeMetadataModal();
      showToast("Metadata restored to original YouTube Music values.", "info");
    } catch (err) {
      state.metadataEditor.saving = false;
      resetBtn.disabled = false;
      showMetadataError(err.message || "Could not reset metadata.");
    }
  }

  function bindMetadataModalEvents() {
    el("closeMetadataModalBtn").addEventListener("click", () => closeMetadataModal());
    el("cancelMetadataBtn").addEventListener("click", () => closeMetadataModal());
    el("metadataModal").addEventListener("click", (ev) => {
      if (ev.target === el("metadataModal")) {
        closeMetadataModal();
      }
    });

    el("metadataForm").addEventListener("submit", (ev) => submitMetadataModalForm(ev));
    el("resetMetadataBtn").addEventListener("click", () => resetCurrentTrackMetadata());

    const fieldMap = [
      ["metaTitleInput", "title"],
      ["metaArtistInput", "artist"],
      ["metaAlbumArtistInput", "album_artist"],
      ["metaAlbumInput", "album"],
      ["metaTrackNumberInput", "track_number"],
      ["metaTotalTracksInput", "total_tracks"],
      ["metaDiscNumberInput", "disc_number"],
      ["metaTotalDiscsInput", "total_discs"],
      ["metaYearInput", "year"],
      ["metaCoverUrlInput", "cover_url"],
    ];

    for (const [inputId, fieldKey] of fieldMap) {
      el(inputId).addEventListener("input", () => {
        state.metadataEditor.dirtyFields.add(fieldKey);
        if (fieldKey === "artist" && state.metadataEditor.albumArtistAutoSync) {
          el("metaAlbumArtistInput").value = el("metaArtistInput").value;
        } else if (fieldKey === "album_artist") {
          state.metadataEditor.albumArtistAutoSync =
            !el("metaAlbumArtistInput").value.trim() ||
            el("metaAlbumArtistInput").value === el("metaArtistInput").value;
        }
        updateMetadataModalLivePreview();
      });
    }

    el("metaCleanTitleBtn").addEventListener("click", () => {
      const cur = el("metaTitleInput").value;
      const cleaned = cleanYoutubeTitleText(cur);
      if (cleaned && cleaned !== cur) {
        el("metaTitleInput").value = cleaned;
        state.metadataEditor.dirtyFields.add("title");
        updateMetadataModalLivePreview();
      }
    });

    el("metaSplitArtistTitleBtn").addEventListener("click", () => {
      const split = extractArtistTitleSplit(el("metaTitleInput").value);
      if (!split) return;
      el("metaArtistInput").value = split.artist;
      el("metaTitleInput").value = split.title;
      state.metadataEditor.dirtyFields.add("artist");
      state.metadataEditor.dirtyFields.add("title");
      if (state.metadataEditor.albumArtistAutoSync) {
        el("metaAlbumArtistInput").value = split.artist;
        state.metadataEditor.dirtyFields.add("album_artist");
      }
      updateMetadataModalLivePreview();
    });

    el("metaUploadCoverBtn").addEventListener("click", () => {
      if (state.metadataEditor.uploadingCover) return;
      el("metaCoverFileInput").click();
    });

    el("metaCoverFileInput").addEventListener("change", () => {
      const input = el("metaCoverFileInput");
      const file = input.files && input.files[0];
      input.value = "";
      if (!file || typeof FileReader === "undefined") return;
      if (file.size > 12 * 1024 * 1024) {
        showMetadataError("Image file is too large (maximum 12 MB).");
        return;
      }

      const uploadBtn = el("metaUploadCoverBtn");
      state.metadataEditor.uploadingCover = true;
      uploadBtn.disabled = true;
      uploadBtn.textContent = "Processing…";
      el("metaErrorBox").classList.add("hidden");

      const reader = new FileReader();
      reader.onload = async () => {
        try {
          const dataUrl = String(reader.result || "");
          const res = await api("/api/artwork/upload", {
            method: "POST",
            body: JSON.stringify({ data_url: dataUrl }),
          });
          if (state.metadataEditor.open && res && res.cover_url) {
            el("metaCoverUrlInput").value = res.cover_url;
            state.metadataEditor.dirtyFields.add("cover_url");
            updateMetadataModalLivePreview();
          }
        } catch (err) {
          showMetadataError(err.message || "Could not upload cover image.");
        } finally {
          state.metadataEditor.uploadingCover = false;
          uploadBtn.disabled = false;
          uploadBtn.textContent = "↑ Upload Cover…";
        }
      };
      reader.onerror = () => {
        state.metadataEditor.uploadingCover = false;
        uploadBtn.disabled = false;
        uploadBtn.textContent = "↑ Upload Cover…";
        showMetadataError("Could not read selected image file.");
      };
      reader.readAsDataURL(file);
    });
  }

  // --- Event Listeners ---

  function bindEvents() {
    // Format toggle
    document.querySelectorAll("#formatToggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const fmt = btn.dataset.format;
        if (fmt && fmt !== state.settings.audio_format) {
          updateSettingsPatch({ audio_format: fmt });
        }
      });
    });

    // Storage mode toggle
    document.querySelectorAll("#storageToggle .seg-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const mode = btn.dataset.storage;
        if (mode && mode !== state.settings.storage_mode) {
          updateSettingsPatch({ storage_mode: mode });
        }
      });
    });

    // Refresh & Eject
    el("refreshStatusBtn").addEventListener("click", () => refreshStatus());
    el("reloadPlaylistsBtn").addEventListener("click", () => loadPlaylists());

    el("ejectIpodBtn").addEventListener("click", async () => {
      el("ejectIpodBtn").disabled = true;
      try {
        const res = await api("/api/ipod/eject", { method: "POST" });
        showToast(res.message || "Rockbox iPod safely ejected.", "success");
        await refreshStatus();
      } catch (err) {
        showToast(err.message, "error");
        el("ejectIpodBtn").disabled = false;
      }
    });

    // Playlist search & bulk selection
    el("playlistSearchInput").addEventListener("input", (ev) => {
      state.playlistFilter = ev.target.value || "";
      renderPlaylistsSidebar();
    });

    el("selectAllPlaylistsBtn").addEventListener("click", () => {
      for (const pl of getFilteredPlaylists()) {
        state.selectedPlaylistIds.add(pl.id);
      }
      renderPlaylistsSidebar();
      renderActionBar();
    });

    el("clearPlaylistsBtn").addEventListener("click", () => {
      state.selectedPlaylistIds.clear();
      state.selectedVideoIds.clear();
      state.activePlaylistId = null;
      state.activePlaylistDetail = null;
      const ambientEl = el("ambientBackdrop");
      if (ambientEl) ambientEl.classList.remove("visible");
      renderPlaylistsSidebar();
      renderMainContent();
      renderActionBar();
      updateMiniPlayerSelectionState();
      updateMiniPlayerPrevNextState();
    });

    // Track filter, enrich, select-all
    el("trackSearchInput").addEventListener("input", (ev) => {
      state.trackFilter = ev.target.value || "";
      renderTracksTable();
    });

    el("enrichPlaylistBtn").addEventListener("click", async () => {
      if (!state.activePlaylistId) return;
      const btn = el("enrichPlaylistBtn");
      btn.disabled = true;
      btn.textContent = "Enriching…";
      try {
        await selectAndLoadPlaylist(state.activePlaylistId, true);
        showToast("Album years, canonical track numbers & high-res covers updated.", "success");
      } finally {
        btn.disabled = false;
        btn.textContent = "✦ Enrich Album Metadata";
      }
    });

    el("selectAllTracksCheckbox").addEventListener("change", (ev) => {
      const checked = ev.target.checked;
      for (const tr of getFilteredTracks()) {
        if (!tr.is_available || !tr.video_id) continue;
        if (checked) state.selectedVideoIds.add(tr.video_id);
        else state.selectedVideoIds.delete(tr.video_id);
      }
      renderTracksTable();
      renderActionBar();
      updateMiniPlayerSelectionState();
    });

    // Primary Job Actions
    el("downloadMacBtn").addEventListener("click", () => startJob("download_mac"));
    el("syncIpodBtn").addEventListener("click", () => startJob("sync_ipod"));

    el("cancelJobBtn").addEventListener("click", async () => {
      try {
        await api("/api/jobs/cancel", { method: "POST" });
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    el("retryFailedBtn").addEventListener("click", () => retryFailedBatch());
    el("retryFailedPanelBtn").addEventListener("click", () => retryFailedBatch());
    el("toggleJobDetailsBtn").addEventListener("click", () => {
      setJobDetailsExpanded(!state.jobDetailsExpanded);
    });
    el("dismissJobBtn").addEventListener("click", () => dismissJobDrawer());
    el("sheetBackdrop").addEventListener("click", () => setJobDetailsExpanded(false));
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") {
        if (state.metadataEditor.open) {
          closeMetadataModal();
          return;
        }
        if (!el("authModal").classList.contains("hidden")) {
          el("authModal").classList.add("hidden");
          return;
        }
        if (!el("settingsModal").classList.contains("hidden")) {
          el("settingsModal").classList.add("hidden");
          return;
        }
        if (state.jobDetailsExpanded) {
          setJobDetailsExpanded(false);
          return;
        }
        if (state.preview.open) {
          closeMiniPlayer();
        }
        return;
      }
      if (ev.code === "Space" && state.preview.open) {
        const activeTag = document.activeElement && document.activeElement.tagName;
        const isInteractive =
          activeTag === "INPUT" ||
          activeTag === "TEXTAREA" ||
          activeTag === "SELECT" ||
          activeTag === "BUTTON" ||
          activeTag === "A" ||
          (document.activeElement && document.activeElement.isContentEditable);
        if (!isInteractive && !isAnyModalOpen()) {
          ev.preventDefault();
          togglePreviewPlayPause();
        }
      }
    });

    // Auth Modal
    const loadBrowserOptions = async () => {
      const sel = el("authBrowserSelect");
      if (!sel) return;
      try {
        const res = await api("/api/auth/browsers");
        const browsers = res.browsers || [];
        sel.textContent = "";
        let firstDetected = null;
        for (const b of browsers) {
          const opt = document.createElement("option");
          opt.value = b.id;
          opt.textContent = b.detected ? `${b.name} (detected)` : b.name;
          if (b.detected && !firstDetected) firstDetected = b.id;
          sel.appendChild(opt);
        }
        if (firstDetected) sel.value = firstDetected;
      } catch (err) {
        console.error("Failed to list browsers:", err);
      }
    };

    const loadAccountOptions = async () => {
      const card = el("accountSwitcherCard");
      const list = el("accountList");
      const hint = el("accountSwitcherHint");
      if (!card || !list || !hint) return;
      if (!state.authenticated) {
        card.classList.add("hidden");
        return;
      }
      card.classList.remove("hidden");
      hint.textContent = "Loading accounts…";
      list.textContent = "";
      try {
        const res = await api("/api/auth/accounts");
        const accounts = res.accounts || [];
        hint.textContent =
          accounts.length > 1
            ? `${accounts.length} Google accounts found`
            : "Active account";
        for (const acc of accounts) {
          const row = document.createElement("div");
          row.className = "account-row" + (acc.active ? " active" : "");

          const img = document.createElement("img");
          img.className = "account-row-avatar";
          img.src = acc.photo_url || FALLBACK_ART;
          img.alt = "";
          img.addEventListener("error", () => {
            img.src = FALLBACK_ART;
          });

          const meta = document.createElement("div");
          meta.className = "account-row-meta";
          const nameEl = document.createElement("div");
          nameEl.className = "account-row-name";
          nameEl.textContent = acc.name;
          const subEl = document.createElement("div");
          subEl.className = "account-row-sub";
          const handlePart = acc.handle ? `${acc.handle} · ` : "";
          subEl.textContent = `${handlePart}${acc.playlist_count} playlist${acc.playlist_count === 1 ? "" : "s"}`;
          meta.appendChild(nameEl);
          meta.appendChild(subEl);

          row.appendChild(img);
          row.appendChild(meta);

          if (acc.active) {
            row.appendChild(makePill("Active", "pill-ipod"));
          } else {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "btn btn-secondary btn-xs";
            btn.textContent = "Switch";
            btn.addEventListener("click", async () => {
              btn.disabled = true;
              btn.textContent = "Switching…";
              try {
                const sw = await api("/api/auth/account", {
                  method: "POST",
                  body: JSON.stringify({ authuser: acc.authuser }),
                });
                state.account = sw.account || null;
                state.activePlaylistId = null;
                state.activePlaylistDetail = null;
                state.selectedPlaylistIds.clear();
                state.selectedVideoIds.clear();
                closeMiniPlayer();
                showToast(
                  `Switched to ${acc.name} (${acc.playlist_count} playlists)`,
                  "success"
                );
                await refreshStatus();
                await loadPlaylists();
                await loadAccountOptions();
              } catch (err) {
                showToast(err.message, "error");
                btn.disabled = false;
                btn.textContent = "Switch";
              }
            });
            row.appendChild(btn);
          }

          list.appendChild(row);
        }
      } catch (err) {
        hint.textContent = "Could not list accounts";
        console.error("Failed to list accounts:", err);
      }
    };

    const openAuth = async () => {
      el("authErrorBox").classList.add("hidden");
      el("connectBrowserBtn").textContent = state.authenticated
        ? "↻ Refresh from Browser"
        : "↻ Connect from Browser";
      el("authModal").classList.remove("hidden");
      await Promise.all([loadBrowserOptions(), loadAccountOptions()]);
    };
    const closeAuth = () => el("authModal").classList.add("hidden");

    el("authBtn").addEventListener("click", openAuth);
    el("heroConnectBtn").addEventListener("click", openAuth);
    el("closeAuthModalBtn").addEventListener("click", closeAuth);
    el("cancelAuthModalBtn").addEventListener("click", closeAuth);

    el("connectBrowserBtn").addEventListener("click", async () => {
      const browser = el("authBrowserSelect").value;
      const errBox = el("authErrorBox");
      if (!browser) {
        errBox.textContent = "Please choose a browser first.";
        errBox.classList.remove("hidden");
        return;
      }
      const btn = el("connectBrowserBtn");
      const prevText = btn.textContent;
      btn.disabled = true;
      btn.textContent = "Connecting…";
      errBox.classList.add("hidden");
      try {
        const res = await api("/api/auth/browser", {
          method: "POST",
          body: JSON.stringify({ browser, verify_remote: true }),
        });
        closeAuth();
        const who = res.account && res.account.name ? ` as ${res.account.name}` : "";
        showToast(
          `Connected from ${res.browser}${who}! (${res.sample_playlists_found || 0}+ playlists found)`,
          "success"
        );
        state.activePlaylistId = null;
        state.activePlaylistDetail = null;
        await refreshStatus();
        if (state.authenticated) {
          await loadPlaylists();
        }
      } catch (err) {
        errBox.textContent = err.message;
        errBox.classList.remove("hidden");
      } finally {
        btn.disabled = false;
        btn.textContent = prevText;
      }
    });

    el("saveAuthBtn").addEventListener("click", async () => {
      const raw = el("authHeadersTextarea").value.trim();
      const errBox = el("authErrorBox");
      if (!raw) {
        errBox.textContent = "Paste your 'Copy as cURL' or Request Headers first.";
        errBox.classList.remove("hidden");
        return;
      }
      const btn = el("saveAuthBtn");
      btn.disabled = true;
      btn.textContent = "Verifying…";
      errBox.classList.add("hidden");
      try {
        await api("/api/auth/headers", {
          method: "POST",
          body: JSON.stringify({ headers_raw: raw, verify_remote: true }),
        });
        el("authHeadersTextarea").value = "";
        closeAuth();
        showToast("Connected to YouTube Music!", "success");
        await refreshStatus();
      } catch (err) {
        errBox.textContent = err.message;
        errBox.classList.remove("hidden");
      } finally {
        btn.disabled = false;
        btn.textContent = "Verify & Save Headers";
      }
    });

    el("disconnectAuthBtn").addEventListener("click", async () => {
      try {
        await api("/api/auth", { method: "DELETE" });
        state.authenticated = false;
        state.account = null;
        state.playlists = [];
        state.activePlaylistId = null;
        state.activePlaylistDetail = null;
        state.selectedPlaylistIds.clear();
        state.selectedVideoIds.clear();
        closeMiniPlayer();
        closeAuth();
        renderTopBar();
        renderPlaylistsSidebar();
        renderMainContent();
        showToast("Disconnected YouTube Music.", "info");
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    // Settings Modal
    const openSettings = () => {
      el("settingMp3Quality").value = state.settings.mp3_quality || "v0";
      el("settingCropMode").value = state.settings.thumbnail_crop_mode || "center_crop";
      el("settingMacLibraryDir").value = state.settings.mac_library_dir || "";
      el("settingIpodOverride").value = state.settings.ipod_mount_override || "";
      el("settingsModal").classList.remove("hidden");
    };
    const closeSettings = () => el("settingsModal").classList.add("hidden");

    el("openSettingsBtn").addEventListener("click", openSettings);
    el("closeSettingsModalBtn").addEventListener("click", closeSettings);
    el("cancelSettingsBtn").addEventListener("click", closeSettings);

    el("saveSettingsBtn").addEventListener("click", async () => {
      const ok = await updateSettingsPatch({
        mp3_quality: el("settingMp3Quality").value,
        thumbnail_crop_mode: el("settingCropMode").value,
        mac_library_dir: el("settingMacLibraryDir").value.trim(),
        ipod_mount_override: el("settingIpodOverride").value.trim() || null,
      });
      if (ok) {
        closeSettings();
        showToast("Settings saved.", "success");
      }
    });
  }

  // Cursor-tracking radial spotlight on hovered surfaces & table rows
  function initCursorSpotlight() {
    let rafId = 0;
    let lastEvent = null;
    const SPOT_SELECTOR =
      ".playlist-item, .job-item-row, .account-row, .btn:not(:disabled), .auth-pill, .ipod-status-card, .mini-player";

    const updateSpot = () => {
      rafId = 0;
      const ev = lastEvent;
      if (!ev || !(ev.target instanceof Element)) return;

      const tr = ev.target.closest(".track-table tbody tr:not(.unavailable)");
      if (tr) {
        const cells = tr.cells;
        for (let i = 0; i < cells.length; i++) {
          const rect = cells[i].getBoundingClientRect();
          cells[i].style.setProperty("--spot-x", `${(ev.clientX - rect.left).toFixed(1)}px`);
          cells[i].style.setProperty("--spot-y", `${(ev.clientY - rect.top).toFixed(1)}px`);
        }
      }

      const card = ev.target.closest(SPOT_SELECTOR);
      if (card) {
        const rect = card.getBoundingClientRect();
        card.style.setProperty("--spot-x", `${(ev.clientX - rect.left).toFixed(1)}px`);
        card.style.setProperty("--spot-y", `${(ev.clientY - rect.top).toFixed(1)}px`);
      }
    };

    document.addEventListener(
      "pointermove",
      (ev) => {
        lastEvent = ev;
        if (!rafId) {
          rafId = requestAnimationFrame(updateSpot);
        }
      },
      { passive: true }
    );
  }

  // Init
  document.addEventListener("DOMContentLoaded", async () => {
    initPreviewVolumeFromStorage();
    bindPreviewAudioEvents();
    bindMetadataModalEvents();
    bindEvents();
    initCursorSpotlight();
    connectSSE();
    await refreshStatus();
    // Poll volume mount status gently every 6s so plugging/unplugging iPod updates live
    setInterval(refreshStatus, 6000);
  });
})();
