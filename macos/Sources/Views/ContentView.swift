import SwiftUI

struct ContentView: View {
    @Environment(DewTubeStore.self) private var store

    var body: some View {
        Group {
            if let startupError = store.startupError {
                ContentUnavailableView(
                    "Backend Unavailable",
                    systemImage: "exclamationmark.triangle",
                    description: Text(startupError)
                )
            } else {
                NavigationSplitView {
                    SidebarView()
                        .navigationSplitViewColumnWidth(min: 240, ideal: 272, max: 340)
                } detail: {
                    DetailView()
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background {
            // Vivid Aeri-inspired ambient theme + album-art color bleed behind real macOS Liquid Glass.
            // Placed in .background so it NEVER stretches layout height or blocks scrolling.
            DewTubeBackdropView(
                theme: store.theme,
                coverURL: Formatters.resolvedCoverURL(store.activePlaylistDetail?.thumbnail, baseURL: store.api.baseURL)
            )
        }
        .preferredColorScheme(store.theme.colorScheme)
        .overlay(alignment: .bottomTrailing) {
            VStack(alignment: .trailing, spacing: 8) {
                ForEach(store.toasts) { toast in
                    ToastPill(toast: toast)
                        .transition(.move(edge: .trailing).combined(with: .opacity))
                }
            }
            .padding(.trailing, 20)
            .padding(.bottom, (store.showBottomSheet ? 96 : 20) + (store.preview.isVisible ? 88 : 0))
            .allowsHitTesting(false)
        }
        .toolbar {
            ToolbarItem(placement: .navigation) {
                IpodStatusCapsule()
            }

            if store.preview.isVisible {
                ToolbarItem(placement: .principal) {
                    NowPlayingToolbarPill()
                }
            }

            ToolbarItem(placement: .primaryAction) {
                Picker("Format", selection: Binding(
                    get: { store.settings.audioFormat },
                    set: { fmt in Task { _ = await store.updateSettings(["audio_format": fmt]) } }
                )) {
                    Text("MP3").tag("mp3")
                    Text("M4A").tag("m4a")
                }
                .pickerStyle(.segmented)
                .fixedSize()
                .padding(.horizontal, 6)
                .help("Output audio format for Rockbox")
            }

            ToolbarSpacer(.fixed, placement: .primaryAction)

            ToolbarItem(placement: .primaryAction) {
                Picker("Mac Copy", selection: Binding(
                    get: { store.settings.storageMode },
                    set: { mode in Task { _ = await store.updateSettings(["storage_mode": mode]) } }
                )) {
                    Text("Keep").tag("keep_mac_copy")
                    Text("Clean").tag("cleanup_after_transfer")
                }
                .pickerStyle(.segmented)
                .fixedSize()
                .padding(.horizontal, 6)
                .help("Keep offline copy on Mac or clean up after iPod transfer")
            }

            ToolbarSpacer(.fixed, placement: .primaryAction)

            ToolbarItem(placement: .primaryAction) {
                Button {
                    store.showSettingsSheet = true
                } label: {
                    Image(systemName: "gearshape")
                }
                .help("Settings")
            }

            ToolbarItem(placement: .primaryAction) {
                AccountToolbarButton()
            }
        }
        .sheet(isPresented: Bindable(store).showAuthSheet) {
            AuthSheet()
        }
        .sheet(isPresented: Bindable(store).showSettingsSheet) {
            SettingsSheet()
        }
        .sheet(item: Bindable(store).editingTrack) { track in
            MetadataEditorSheet(track: track)
        }
        .sheet(isPresented: Bindable(store).showJobDetailsSheet) {
            SyncDetailsSheet()
        }
        .sheet(isPresented: Bindable(store).showQueueSheet) {
            SelectedQueueSheet()
        }
        .sheet(isPresented: Bindable(store).showIpodInspectorSheet) {
            IpodInspectorSheet()
        }
    }
}

// MARK: - Sidebar

private struct SidebarView: View {
    @Environment(DewTubeStore.self) private var store

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("YOUR PLAYLISTS")
                    .font(.system(size: 11, weight: .bold))
                    .foregroundStyle(.secondary)
                Spacer()
                Button {
                    Task { await store.loadPlaylists() }
                } label: {
                    Image(systemName: "arrow.clockwise")
                        .font(.system(size: 11, weight: .semibold))
                }
                .buttonStyle(.plain)
                .help("Reload playlists")
            }
            .padding(.horizontal, 14)
            .padding(.top, 10)
            .padding(.bottom, 6)

            HStack {
                Text("\(store.selectedPlaylistIds.count) selected")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
                Spacer()
                Button("Select all") { store.toggleSelectAllVisiblePlaylists() }
                    .buttonStyle(.link)
                    .font(.caption2)
                Text("·").foregroundStyle(.secondary)
                Button("Clear") { store.clearPlaylistSelection() }
                    .buttonStyle(.link)
                    .font(.caption2)
            }
            .padding(.horizontal, 14)
            .padding(.bottom, 6)

            List(selection: Binding(
                get: { store.activePlaylistId },
                set: { pid in
                    if let pid {
                        Task { await store.selectPlaylist(pid) }
                    }
                }
            )) {
                ForEach(store.filteredPlaylists) { pl in
                    let selCount = store.selectedCount(in: pl.id)
                    HStack(spacing: 9) {
                        Toggle("", isOn: Binding(
                            get: { store.selectedPlaylistIds.contains(pl.id) },
                            set: { on in
                                if on {
                                    store.selectedPlaylistIds.insert(pl.id)
                                    store.selectedPlaylistTitles[pl.id] = pl.title
                                } else {
                                    store.selectedPlaylistIds.remove(pl.id)
                                }
                            }
                        ))
                        .toggleStyle(.checkbox)
                        .labelsHidden()

                        CachedCoverImage(
                            url: Formatters.resolvedCoverURL(pl.thumbnail, baseURL: store.api.baseURL),
                            cornerRadius: 6,
                            size: 34
                        )

                        VStack(alignment: .leading, spacing: 1) {
                            Text(pl.isLikedMusic == true ? "♥ \(pl.title)" : pl.title)
                                .font(.system(size: 12.5, weight: .semibold))
                                .lineLimit(1)
                            Text(pl.count.map { "\($0) tracks" } ?? "Playlist")
                                .font(.caption2)
                                .foregroundStyle(.secondary)
                        }

                        Spacer(minLength: 2)

                        if selCount > 0 {
                            Text("\(selCount)")
                                .font(.system(size: 10, weight: .bold, design: .monospaced))
                                .foregroundStyle(.white)
                                .padding(.horizontal, 6)
                                .padding(.vertical, 2)
                                .background(Color.accentColor, in: Capsule())
                        }
                    }
                    .padding(.vertical, 2)
                    .tag(pl.id)
                }
            }
            .listStyle(.sidebar)
            .searchable(text: Bindable(store).playlistFilter, placement: .sidebar, prompt: "Filter playlists…")
        }
    }
}

// MARK: - Detail View

private struct DetailView: View {
    @Environment(DewTubeStore.self) private var store

    var body: some View {
        VStack(spacing: 0) {
            if !store.authenticated {
                WelcomeView(isConnected: false)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let detail = store.activePlaylistDetail {
                PlaylistBannerView(detail: detail)
                if store.isLoadingPlaylist {
                    ProgressView("Loading playlist…")
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                } else {
                    TrackListView()
                        .frame(maxWidth: .infinity, maxHeight: .infinity)
                }
            } else {
                WelcomeView(isConnected: true)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .safeAreaInset(edge: .bottom, spacing: 0) {
            VStack(spacing: 10) {
                if store.preview.isVisible {
                    MiniPlayerBar()
                        .transition(.move(edge: .bottom).combined(with: .opacity))
                }
                if store.showBottomSheet {
                    BottomSyncDock()
                        .transition(.move(edge: .bottom).combined(with: .opacity))
                }
            }
            .padding(.horizontal, 14)
            .padding(.bottom, (store.preview.isVisible || store.showBottomSheet) ? 12 : 0)
        }
        .animation(.snappy(duration: 0.25), value: store.showBottomSheet)
        .animation(.snappy(duration: 0.25), value: store.preview.isVisible)
    }
}

private struct WelcomeView: View {
    @Environment(DewTubeStore.self) private var store
    let isConnected: Bool

    var body: some View {
        VStack(spacing: 16) {
            Image(systemName: isConnected ? "music.note.list" : "ipod")
                .font(.system(size: 46, weight: .light))
                .foregroundStyle(isConnected ? AnyShapeStyle(.secondary) : AnyShapeStyle(Color.accentColor))

            Text(isConnected ? "Choose a playlist to browse or sync" : "Put YouTube Music straight onto your Rockbox iPod")
                .font(.system(size: 22, weight: .bold))
                .multilineTextAlignment(.center)

            Text(isConnected
                 ? "Pick any playlist in the sidebar to inspect & preview tracks, edit metadata, or check multiple playlists to batch sync."
                 : "Downloads MP3 (LAME V0) or M4A (Apple AAC) with full ID3v2.3 / MP4 tags + 500×500 Baseline JPEG cover art.")
                .font(.system(size: 13.5))
                .foregroundStyle(.secondary)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 460)

            if !isConnected {
                Button("Connect YouTube Music") {
                    store.showAuthSheet = true
                }
                .buttonStyle(.glassProminent)
                .controlSize(.large)
            }
        }
        .padding(32)
        .glassEffect(.regular, in: RoundedRectangle(cornerRadius: 24, style: .continuous))
        .padding(40)
    }
}

private struct PlaylistBannerView: View {
    @Environment(DewTubeStore.self) private var store
    let detail: PlaylistDetail

    var body: some View {
        HStack(spacing: 18) {
            CachedCoverImage(
                url: Formatters.resolvedCoverURL(detail.thumbnail, baseURL: store.api.baseURL),
                cornerRadius: 12,
                size: 88
            )
            .shadow(color: .black.opacity(0.25), radius: 14, y: 6)

            VStack(alignment: .leading, spacing: 6) {
                Text(detail.id == "LM" ? "LIKED MUSIC" : "YOUTUBE MUSIC PLAYLIST")
                    .font(.system(size: 10, weight: .bold, design: .monospaced))
                    .foregroundStyle(.secondary)
                Text(detail.title)
                    .font(.system(size: 26, weight: .bold))
                    .lineLimit(1)
                let onMac = detail.tracks.filter(\.onMac).count
                let onIpod = detail.tracks.filter(\.onIpod).count
                Text("\(detail.tracks.count) tracks · \(onMac) on Mac · \(onIpod) on iPod")
                    .font(.caption)
                    .foregroundStyle(.secondary)

                HStack(spacing: 10) {
                    TextField("Filter tracks…", text: Bindable(store).trackFilter)
                        .textFieldStyle(.roundedBorder)
                        .frame(maxWidth: 240)
                    Button {
                        Task { await store.selectPlaylist(detail.id, enrichAlbums: true) }
                    } label: {
                        Label(store.isEnriching ? "Enriching…" : "Enrich Metadata", systemImage: "sparkles")
                    }
                    .buttonStyle(.glass)
                    .controlSize(.small)
                    .disabled(store.isEnriching)
                }
            }
            Spacer()
        }
        .padding(.horizontal, 20)
        .padding(.vertical, 16)
    }
}

// MARK: - Toolbar Capsules

private struct IpodStatusCapsule: View {
    @Environment(DewTubeStore.self) private var store

    var body: some View {
        HStack(spacing: 7) {
            Circle()
                .fill(store.ipodReady ? Color.green : (store.ipod.permissionError == true ? Color.orange : Color.secondary))
                .frame(width: 7, height: 7)
            Text(store.ipodReady ? (store.ipod.volumeName ?? "iPod") : "Offline Mac Mode")
                .font(.system(size: 12, weight: .semibold))
            if store.ipodReady {
                let hasRb = store.ipod.hasRockboxDir == true
                let hasDb = store.ipod.hasItunesDb == true
                let badgeText: String? = {
                    if hasRb && hasDb {
                        return store.settings.syncTarget == "both"
                            ? "DUAL"
                            : (store.settings.syncTarget == "apple_db" ? "APPLE DB" : "ROCKBOX")
                    } else if hasDb {
                        return "APPLE DB"
                    } else if hasRb {
                        return "ROCKBOX"
                    }
                    return nil
                }()
                if let badgeText {
                    Text(badgeText)
                        .font(.system(size: 9, weight: .bold, design: .monospaced))
                        .foregroundStyle(badgeText == "ROCKBOX" ? Color.orange : Color.accentColor)
                        .padding(.horizontal, 5)
                        .padding(.vertical, 1.5)
                        .background(Color.primary.opacity(0.08), in: Capsule())
                }
            }
            if store.ipodReady, let free = store.ipod.freeBytes {
                Text("\(Formatters.bytes(free)) free")
                    .font(.caption2)
                    .foregroundStyle(.secondary)
            }
            Button {
                Task { await store.refreshStatus() }
            } label: {
                Image(systemName: "arrow.clockwise")
                    .font(.system(size: 10.5, weight: .semibold))
            }
            .buttonStyle(.plain)
            .help("Re-scan mounted volumes")

            if store.ipodReady {
                Button {
                    store.showIpodInspectorSheet = true
                } label: {
                    Image(systemName: "info.circle")
                        .font(.system(size: 11))
                }
                .buttonStyle(.plain)
                .help("Inspect iPod storage & iTunesDB (⌘I)")

                Button {
                    Task { await store.ejectIpod() }
                } label: {
                    Image(systemName: "eject.fill")
                        .font(.system(size: 10.5))
                }
                .buttonStyle(.plain)
                .disabled(store.activeJobId != nil)
                .help("Run dot_clean & safely eject iPod")
            }
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 4)
    }
}

private struct NowPlayingToolbarPill: View {
    @Environment(DewTubeStore.self) private var store

    var body: some View {
        if let track = store.preview.currentTrack {
            Button {
                store.preview.togglePlayPause()
            } label: {
                HStack(spacing: 6) {
                    Image(systemName: store.preview.isLoading ? "ellipsis" : (store.preview.isPlaying ? "waveform" : "pause.fill"))
                        .font(.system(size: 11, weight: .bold))
                        .foregroundStyle(Color.accentColor)
                    Text(track.title)
                        .font(.system(size: 12, weight: .semibold))
                        .lineLimit(1)
                        .frame(maxWidth: 160, alignment: .leading)
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 3)
            }
            .buttonStyle(.plain)
            .help("Now playing: \(track.title) — \(track.artist) (click to Play/Pause)")
        }
    }
}

private struct AccountToolbarButton: View {
    @Environment(DewTubeStore.self) private var store

    var body: some View {
        Button {
            store.showAuthSheet = true
        } label: {
            HStack(spacing: 6) {
                if store.authenticated, let photo = store.account?.photoUrl,
                   let url = Formatters.resolvedCoverURL(photo, baseURL: store.api.baseURL) {
                    CachedCoverImage(url: url, cornerRadius: 10, size: 18)
                } else {
                    Circle()
                        .fill(store.authenticated ? Color.green : Color.red)
                        .frame(width: 7, height: 7)
                }
                Text(store.authenticated ? (store.account?.name ?? "Connected") : "Connect")
                    .font(.system(size: 12, weight: .semibold))
                    .lineLimit(1)
            }
        }
        .help("YouTube Music account & browser connection")
    }
}

// MARK: - Floating Liquid Glass Mini Audio Preview Player

private struct MiniPlayerBar: View {
    @Environment(DewTubeStore.self) private var store

    var body: some View {
        let preview = store.preview
        if let track = preview.currentTrack {
            let isSelected = track.videoId.map { store.isTrackSelected($0) } ?? false
            HStack(spacing: 12) {
                CachedCoverImage(
                    url: Formatters.resolvedCoverURL(track.coverUrl, baseURL: store.api.baseURL),
                    cornerRadius: 8,
                    size: 44
                )

                VStack(alignment: .leading, spacing: 2) {
                    Text(track.title)
                        .font(.system(size: 13, weight: .semibold))
                        .lineLimit(1)
                    Text(preview.errorMessage ?? track.artist)
                        .font(.caption)
                        .foregroundStyle(preview.errorMessage != nil ? .red : .secondary)
                        .lineLimit(1)
                    HStack(spacing: 6) {
                        Text(Formatters.durationDouble(preview.currentTime))
                            .font(.system(size: 10, design: .monospaced))
                            .foregroundStyle(.secondary)
                            .frame(width: 32, alignment: .leading)
                        Slider(
                            value: Binding(
                                get: { preview.currentTime },
                                set: { preview.seek(to: $0) }
                            ),
                            in: 0...max(1, preview.duration)
                        )
                        .controlSize(.mini)
                        Text(Formatters.durationDouble(preview.duration))
                            .font(.system(size: 10, design: .monospaced))
                            .foregroundStyle(.secondary)
                            .frame(width: 32, alignment: .trailing)
                    }
                }
                .frame(maxWidth: .infinity)

                HStack(spacing: 6) {
                    Button { store.playAdjacentPreview(offset: -1) } label: {
                        Image(systemName: "backward.fill")
                    }
                    .buttonStyle(.plain)

                    Button { preview.togglePlayPause() } label: {
                        if preview.isLoading {
                            ProgressView().controlSize(.small)
                        } else {
                            Image(systemName: preview.isPlaying ? "pause.fill" : "play.fill")
                                .font(.system(size: 14, weight: .bold))
                        }
                    }
                    .buttonStyle(.glassProminent)
                    .controlSize(.small)

                    Button { store.playAdjacentPreview(offset: 1) } label: {
                        Image(systemName: "forward.fill")
                    }
                    .buttonStyle(.plain)

                    if track.videoId != nil {
                        Button(isSelected ? "✓ Selected" : "+ Select") {
                            store.toggleTrackSelection(track)
                        }
                        .buttonStyle(.glass)
                        .controlSize(.small)
                    }

                    Button { store.editingTrack = track } label: {
                        Image(systemName: "pencil")
                    }
                    .buttonStyle(.plain)
                    .help("Edit track metadata")

                    Button { preview.close() } label: {
                        Image(systemName: "xmark")
                            .font(.system(size: 11, weight: .semibold))
                    }
                    .buttonStyle(.plain)
                    .help("Close mini player")
                }
            }
            .padding(.horizontal, 14)
            .padding(.vertical, 10)
            .glassEffect(.regular.interactive(), in: RoundedRectangle(cornerRadius: 20, style: .continuous))
            .shadow(color: .black.opacity(0.32), radius: 22, y: 8)
        }
    }
}

// MARK: - Conditional Bottom Sync Sheet

private struct BottomSyncDock: View {
    @Environment(DewTubeStore.self) private var store

    var body: some View {
        VStack(spacing: 10) {
            if store.showJobDrawer, let job = store.lastJob {
                let isRunning = store.activeJobId != nil
                let isFinalizing = isRunning && store.finalizingMessage != nil
                let total = max(1, job.totalItems)
                let pct = isFinalizing
                    ? Int(((store.finalizingProgress ?? 0) * 100).rounded())
                    : Int((Double(job.completedItems) / Double(total) * 100).rounded())
                let failedCount = store.failedVideoIds.count

                HStack(spacing: 12) {
                    StatusPill(
                        isFinalizing ? "Writing iPod DB" : (isRunning ? "Syncing" : (job.status == "completed" ? "Complete" : (job.status == "cancelled" ? "Cancelled" : "Errors"))),
                        color: isFinalizing ? .blue : (isRunning ? .orange : (job.status == "completed" ? .green : .red))
                    )
                    if let msg = store.finalizingMessage, isFinalizing {
                        Text(msg)
                            .font(.caption)
                            .foregroundStyle(.secondary)
                            .lineLimit(1)
                    }
                    ProgressView(
                        value: isFinalizing ? (store.finalizingProgress ?? 0) : Double(job.completedItems),
                        total: isFinalizing ? 1.0 : Double(total)
                    )
                    .frame(maxWidth: .infinity)
                    Text("\(pct)%")
                        .font(.system(size: 12, weight: .bold, design: .monospaced))
                    Text("\(job.completedItems)/\(job.totalItems)")
                        .font(.caption.monospaced())
                        .foregroundStyle(.secondary)

                    if failedCount > 0 && !isRunning {
                        Button {
                            Task { await store.retryFailedBatch() }
                        } label: {
                            Label("Retry (\(failedCount))", systemImage: "arrow.clockwise")
                        }
                        .buttonStyle(.glass)
                        .controlSize(.small)
                    }
                    if isRunning {
                        Button("Cancel", role: .destructive) {
                            Task { await store.cancelActiveJob() }
                        }
                        .buttonStyle(.glass)
                        .controlSize(.small)
                    }
                    Button {
                        store.showJobDetailsSheet = true
                    } label: {
                        Label("Details", systemImage: "list.bullet")
                    }
                    .buttonStyle(.glass)
                    .controlSize(.small)

                    if !isRunning {
                        Button { store.dismissJobDrawer() } label: {
                            Image(systemName: "xmark")
                                .font(.system(size: 10, weight: .bold))
                        }
                        .buttonStyle(.plain)
                        .help("Dismiss summary")
                    }
                }
                .padding(.bottom, 2)
                Divider().opacity(0.35)
            }

            HStack(spacing: 12) {
                Text(store.selectionSummaryText)
                    .font(.system(size: 12.5))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)

                if !store.selectedGroups.isEmpty {
                    Button {
                        store.showQueueSheet = true
                    } label: {
                        Label(
                            "Queue (\(store.selectedGroups.count) pl)",
                            systemImage: "list.bullet.rectangle"
                        )
                    }
                    .buttonStyle(.glass)
                    .controlSize(.small)
                    .help("View selected songs grouped by playlist")
                }

                Spacer()
                Button {
                    Task { await store.startJob(mode: "download_mac") }
                } label: {
                    Label("Download to Mac", systemImage: "arrow.down.circle")
                }
                .buttonStyle(.glass)
                .disabled(store.activeJobId != nil || store.targetPlaylistIds.isEmpty)

                Button {
                    Task { await store.startJob(mode: "sync_ipod") }
                } label: {
                    Label("Sync to iPod", systemImage: "bolt.fill")
                }
                .buttonStyle(.glassProminent)
                .disabled(store.activeJobId != nil || !store.ipodReady || store.targetPlaylistIds.isEmpty)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .glassEffect(.regular.interactive(), in: RoundedRectangle(cornerRadius: 20, style: .continuous))
        .shadow(color: .black.opacity(0.28), radius: 18, y: 6)
    }
}

private struct ToastPill: View {
    let toast: ToastItem

    var body: some View {
        HStack(spacing: 8) {
            Circle()
                .fill(toast.kind == .success ? Color.green : (toast.kind == .error ? Color.red : Color.accentColor))
                .frame(width: 7, height: 7)
            Text(toast.message)
                .font(.system(size: 12.5, weight: .medium))
                .lineLimit(2)
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .glassEffect(.regular, in: Capsule())
        .shadow(color: .black.opacity(0.28), radius: 14, y: 6)
    }
}
