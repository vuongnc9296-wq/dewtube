import AppKit
import SwiftUI
import UniformTypeIdentifiers

// MARK: - Auth Sheet (Browser 1-Click + Google Account Switcher + Advanced cURL)

struct AuthSheet: View {
    @Environment(DewTubeStore.self) private var store
    @Environment(\.dismiss) private var dismiss

    @State private var selectedBrowser = "dia"
    @State private var rawHeaders = ""
    @State private var isConnecting = false
    @State private var errorText: String?

    var body: some View {
        VStack(spacing: 0) {
            // Header
            HStack {
                Text("Connect YouTube Music")
                    .font(.system(size: 18, weight: .bold))
                Spacer()
                Button { dismiss() } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 12, weight: .semibold))
                }
                .buttonStyle(.glass)
            }
            .padding(20)

            Divider().opacity(0.4)

            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    if store.authenticated && !store.accounts.isEmpty {
                        VStack(alignment: .leading, spacing: 10) {
                            HStack {
                                Text("Connected Google Account")
                                    .font(.system(size: 13.5, weight: .semibold))
                                Spacer()
                                Text("\(store.accounts.count) found")
                                    .font(.caption)
                                    .foregroundStyle(.secondary)
                            }
                            ForEach(store.accounts) { acc in
                                HStack(spacing: 10) {
                                    CachedCoverImage(
                                        url: Formatters.resolvedCoverURL(acc.photoUrl, baseURL: store.api.baseURL),
                                        cornerRadius: 16,
                                        size: 32
                                    )
                                    VStack(alignment: .leading, spacing: 1) {
                                        Text(acc.name)
                                            .font(.system(size: 13, weight: .semibold))
                                        Text("\(acc.handle.map { "\($0) · " } ?? "")\(acc.playlistCount ?? 0) playlists")
                                            .font(.caption)
                                            .foregroundStyle(.secondary)
                                    }
                                    Spacer()
                                    if acc.active == true {
                                        StatusPill("Active", color: .green)
                                    } else {
                                        Button("Switch") {
                                            Task { await store.switchAccount(acc.authuser) }
                                        }
                                        .buttonStyle(.glass)
                                        .controlSize(.small)
                                    }
                                }
                                .padding(8)
                                .background(.quaternary.opacity(0.45), in: RoundedRectangle(cornerRadius: 12))
                            }
                        }
                        .padding(14)
                        .glassEffect(.regular, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                    }

                    // 1-Click Browser Connect
                    VStack(alignment: .leading, spacing: 10) {
                        Text("Quick Connect from Browser")
                            .font(.system(size: 13.5, weight: .semibold))
                        Text("1-click login using your browser's active YouTube Music session. No DevTools required.")
                            .font(.caption)
                            .foregroundStyle(.secondary)

                        HStack(spacing: 10) {
                            Picker("Browser", selection: $selectedBrowser) {
                                if store.browsers.isEmpty {
                                    Text("Dia").tag("dia")
                                    Text("Arc").tag("arc")
                                    Text("Google Chrome").tag("chrome")
                                    Text("Brave").tag("brave")
                                    Text("Safari").tag("safari")
                                } else {
                                    ForEach(store.browsers) { b in
                                        Text(b.detected ? "\(b.name) (detected)" : b.name).tag(b.id)
                                    }
                                }
                            }
                            .labelsHidden()

                            Button {
                                Task {
                                    errorText = nil
                                    isConnecting = true
                                    defer { isConnecting = false }
                                    do {
                                        try await store.connectFromBrowser(selectedBrowser)
                                        dismiss()
                                    } catch {
                                        errorText = error.localizedDescription
                                    }
                                }
                            } label: {
                                Label(
                                    isConnecting ? "Connecting…" : (store.authenticated ? "Refresh from Browser" : "Connect from Browser"),
                                    systemImage: "arrow.clockwise"
                                )
                            }
                            .buttonStyle(.glassProminent)
                            .disabled(isConnecting)
                        }

                        Text("macOS may ask for Keychain access once so DewTube can read your music.youtube.com cookie. Audio downloads stay cookie-free.")
                            .font(.caption2)
                            .foregroundStyle(.secondary)
                    }
                    .padding(14)
                    .glassEffect(.regular, in: RoundedRectangle(cornerRadius: 16, style: .continuous))

                    // Advanced cURL fallback
                    DisclosureGroup("Advanced: Paste cURL / Request Headers manually") {
                        VStack(alignment: .leading, spacing: 10) {
                            Text("Paste a POST browse request copied as cURL from music.youtube.com DevTools.")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                            TextEditor(text: $rawHeaders)
                                .font(.system(size: 11.5, design: .monospaced))
                                .frame(height: 110)
                                .padding(6)
                                .background(.black.opacity(0.22), in: RoundedRectangle(cornerRadius: 10))
                            HStack {
                                Spacer()
                                Button("Verify & Save Headers") {
                                    Task {
                                        errorText = nil
                                        isConnecting = true
                                        defer { isConnecting = false }
                                        do {
                                            try await store.connectWithHeaders(rawHeaders)
                                            rawHeaders = ""
                                            dismiss()
                                        } catch {
                                            errorText = error.localizedDescription
                                        }
                                    }
                                }
                                .buttonStyle(.glass)
                                .disabled(isConnecting || rawHeaders.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                            }
                        }
                        .padding(.top, 8)
                    }
                    .padding(12)
                    .background(.quaternary.opacity(0.3), in: RoundedRectangle(cornerRadius: 14))

                    if let errorText {
                        Text(errorText)
                            .font(.caption)
                            .foregroundStyle(.red)
                            .padding(10)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(Color.red.opacity(0.14), in: RoundedRectangle(cornerRadius: 10))
                    }
                }
                .padding(20)
            }

            Divider().opacity(0.4)

            HStack {
                if store.authenticated {
                    Button("Disconnect Account", role: .destructive) {
                        Task { await store.disconnectAccount() }
                    }
                    .buttonStyle(.glass)
                }
                Spacer()
                Button("Close") { dismiss() }
                    .buttonStyle(.glass)
            }
            .padding(16)
        }
        .frame(width: 540, height: 540)
        .task {
            await store.prepareAuthSheet()
            if let first = store.browsers.first(where: \.detected)?.id {
                selectedBrowser = first
            }
        }
    }
}

// MARK: - Settings Sheet

struct SettingsSheet: View {
    @Environment(DewTubeStore.self) private var store
    @Environment(\.dismiss) private var dismiss

    @State private var mp3Quality = "v0"
    @State private var cropMode = "center_crop"
    @State private var syncTarget = "rockbox"
    @State private var useBrowserCookies = false
    @State private var macLibraryDir = ""
    @State private var ipodOverride = ""

    var body: some View {
        VStack(spacing: 0) {
            HStack {
                Text("DewTube Settings")
                    .font(.system(size: 18, weight: .bold))
                Spacer()
                Button { dismiss() } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 12, weight: .semibold))
                }
                .buttonStyle(.glass)
            }
            .padding(20)

            Divider().opacity(0.4)

            Form {
                Section("Appearance Theme") {
                    HStack(spacing: 10) {
                        ForEach(DewTubeTheme.allCases) { themeOption in
                            ThemeCardButton(
                                theme: themeOption,
                                isSelected: store.theme == themeOption
                            ) {
                                withAnimation(.easeInOut(duration: 0.3)) {
                                    store.theme = themeOption
                                }
                            }
                        }
                    }
                    .padding(.vertical, 4)
                }

                Section("iPod Sync & Audio") {
                    Picker("iPod Firmware Mode", selection: $syncTarget) {
                        Text("Rockbox (/Music + .m3u8)").tag("rockbox")
                        Text("Stock Apple OS (iTunesDB + ArtworkDB)").tag("apple_db")
                        Text("Both (Dual-Boot Rockbox + Stock OS)").tag("both")
                    }
                    .help("Stock Apple OS writes directly to iPod_Control/iTunes/iTunesDB with automatic backup — ideal for iPod Video 5G/5.5G!")

                    Picker("MP3 Encoding Quality", selection: $mp3Quality) {
                        Text("V0 VBR (~245 kbps — best for Rockbox battery)").tag("v0")
                        Text("320 kbps CBR").tag("320k")
                    }

                    Picker("Non-Square Cover Framing", selection: $cropMode) {
                        Text("Center Crop 1:1 (fills album frame)").tag("center_crop")
                        Text("Pad to 1:1 Square (letterbox)").tag("pad_square")
                    }

                    Toggle("Use Browser Cookies for Downloads & Previews", isOn: $useBrowserCookies)
                        .help("Enable when YouTube shows 'Sign in to confirm you're not a bot' or for Music Premium tracks. Uses your connected ~/.dewtube/browser.json session ephemerally.")

                    TextField("Mac Offline Library Folder", text: $macLibraryDir)
                    TextField("Custom iPod Mount Override", text: $ipodOverride)
                        .help("Leave blank to auto-detect /Volumes/<IPOD>")
                }
            }
            .formStyle(.grouped)
            .scrollContentBackground(.hidden)

            Divider().opacity(0.4)

            HStack {
                Spacer()
                Button("Cancel") { dismiss() }
                    .buttonStyle(.glass)
                Button("Save Settings") {
                    Task {
                        let ok = await store.updateSettings([
                            "sync_target": syncTarget,
                            "use_browser_cookies_for_downloads": useBrowserCookies,
                            "mp3_quality": mp3Quality,
                            "thumbnail_crop_mode": cropMode,
                            "mac_library_dir": macLibraryDir.trimmingCharacters(in: .whitespaces),
                            "ipod_mount_override": ipodOverride.trimmingCharacters(in: .whitespaces).isEmpty ? nil : ipodOverride.trimmingCharacters(in: .whitespaces),
                        ])
                        if ok {
                            store.showToast("Settings saved.", kind: .success)
                            dismiss()
                        }
                    }
                }
                .buttonStyle(.glassProminent)
            }
            .padding(16)
        }
        .frame(width: 540, height: 530)
        .onAppear {
            syncTarget = store.settings.syncTarget ?? "rockbox"
            useBrowserCookies = store.settings.useBrowserCookiesForDownloads ?? false
            mp3Quality = store.settings.mp3Quality
            cropMode = store.settings.thumbnailCropMode
            macLibraryDir = store.settings.macLibraryDir
            ipodOverride = store.settings.ipodMountOverride ?? ""
        }
    }
}

// MARK: - Metadata Editor Sheet

struct MetadataEditorSheet: View {
    @Environment(DewTubeStore.self) private var store
    @Environment(\.dismiss) private var dismiss

    let track: TrackItem

    @State private var title = ""
    @State private var artist = ""
    @State private var albumArtist = ""
    @State private var album = ""
    @State private var trackNumber = ""
    @State private var totalTracks = ""
    @State private var discNumber = ""
    @State private var totalDiscs = ""
    @State private var year = ""
    @State private var coverUrl = ""
    @State private var isSaving = false
    @State private var errorText: String?

    private var pathPreview: String {
        let ext = store.settings.audioFormat == "m4a" ? "m4a" : "mp3"
        let folderArtist = albumArtist.trimmingCharacters(in: .whitespaces).isEmpty ? artist : albumArtist
        let safeArtist = sanitizePreview(folderArtist.isEmpty ? "Unknown Artist" : folderArtist)
        let safeAlbum = sanitizePreview(album.isEmpty ? "Unknown Album" : album)
        let safeTitle = sanitizePreview(title.isEmpty ? "Untitled" : title)
        let tn = Int(trackNumber)
        let prefix = tn.map { String(format: "%02d - ", $0) } ?? ""
        return "/Music/\(safeArtist)/\(safeAlbum)/\(prefix)\(safeTitle).\(ext)"
    }

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Text("Edit Track Metadata")
                    .font(.system(size: 18, weight: .bold))
                if track.hasCustomMetadata == true {
                    StatusPill("Edited", color: .accentColor)
                }
                Spacer()
                Button { dismiss() } label: {
                    Image(systemName: "xmark")
                        .font(.system(size: 12, weight: .semibold))
                }
                .buttonStyle(.glass)
            }
            .padding(20)

            Divider().opacity(0.4)

            ScrollView {
                VStack(alignment: .leading, spacing: 14) {
                    // Cover preview & quick actions
                    HStack(spacing: 14) {
                        CachedCoverImage(
                            url: Formatters.resolvedCoverURL(coverUrl, baseURL: store.api.baseURL),
                            cornerRadius: 12,
                            size: 84
                        )
                        VStack(alignment: .leading, spacing: 8) {
                            HStack(spacing: 6) {
                                Button("Clean Title") { cleanTitle() }
                                    .buttonStyle(.glass)
                                    .controlSize(.small)
                                if title.contains(" - ") {
                                    Button("Split Artist - Title") { splitArtistTitle() }
                                        .buttonStyle(.glass)
                                        .controlSize(.small)
                                }
                                Button("Upload Cover…") { uploadCoverImage() }
                                    .buttonStyle(.glass)
                                    .controlSize(.small)
                            }
                            Text(pathPreview)
                                .font(.system(size: 11, design: .monospaced))
                                .foregroundStyle(.secondary)
                                .lineLimit(2)
                        }
                    }
                    .padding(12)
                    .glassEffect(.regular, in: RoundedRectangle(cornerRadius: 14, style: .continuous))

                    Grid(alignment: .leading, horizontalSpacing: 12, verticalSpacing: 10) {
                        GridRow {
                            labeledField("Title", text: $title)
                                .gridCellColumns(2)
                        }
                        GridRow {
                            labeledField("Artist", text: $artist)
                            labeledField("Album Artist", text: $albumArtist, placeholder: "Same as Artist")
                        }
                        GridRow {
                            labeledField("Album", text: $album)
                                .gridCellColumns(2)
                        }
                        GridRow {
                            HStack(spacing: 8) {
                                labeledField("Track #", text: $trackNumber, placeholder: "—")
                                labeledField("Total", text: $totalTracks, placeholder: "—")
                                labeledField("Disc #", text: $discNumber, placeholder: "—")
                                labeledField("Discs", text: $totalDiscs, placeholder: "—")
                                labeledField("Year", text: $year, placeholder: "YYYY")
                            }
                            .gridCellColumns(2)
                        }
                        GridRow {
                            labeledField("Cover Art URL", text: $coverUrl, placeholder: "https://… or upload above")
                                .gridCellColumns(2)
                        }
                    }

                    if let errorText {
                        Text(errorText)
                            .font(.caption)
                            .foregroundStyle(.red)
                    }
                }
                .padding(20)
            }

            Divider().opacity(0.4)

            HStack {
                if track.hasCustomMetadata == true, let vid = track.videoId {
                    Button("Reset to Original", role: .destructive) {
                        Task {
                            do {
                                try await store.resetTrackMetadata(videoId: vid)
                                dismiss()
                            } catch {
                                errorText = error.localizedDescription
                            }
                        }
                    }
                    .buttonStyle(.glass)
                }
                Spacer()
                Button("Cancel") { dismiss() }
                    .buttonStyle(.glass)
                Button(isSaving ? "Saving…" : "Save Metadata") {
                    Task { await save() }
                }
                .buttonStyle(.glassProminent)
                .disabled(isSaving)
            }
            .padding(16)
        }
        .frame(width: 560, height: 500)
        .onAppear {
            title = track.title
            artist = track.artist
            albumArtist = track.albumArtist ?? ""
            album = track.album ?? ""
            trackNumber = track.trackNumber.map(String.init) ?? ""
            totalTracks = track.totalTracks.map(String.init) ?? ""
            discNumber = track.discNumber.map(String.init) ?? ""
            totalDiscs = track.totalDiscs.map(String.init) ?? ""
            year = track.year ?? ""
            coverUrl = track.coverUrl ?? ""
        }
    }

    private func labeledField(_ label: String, text: Binding<String>, placeholder: String = "") -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label)
                .font(.caption.weight(.medium))
                .foregroundStyle(.secondary)
            TextField(placeholder, text: text)
                .textFieldStyle(.roundedBorder)
        }
    }

    private func cleanTitle() {
        let pattern = #"\s*[\(\[](official(\s+(music\s+)?video|audio|hd|4k|lyric(s)?)|lyric(s)?(\s+video)?|mv|hd|4k|remastered)[\)\]]"#
        if let rx = try? NSRegularExpression(pattern: pattern, options: [.caseInsensitive]) {
            let range = NSRange(title.startIndex..., in: title)
            title = rx.stringByReplacingMatches(in: title, range: range, withTemplate: "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
        }
    }

    private func splitArtistTitle() {
        let parts = title.components(separatedBy: " - ")
        guard parts.count >= 2 else { return }
        artist = parts[0].trimmingCharacters(in: .whitespaces)
        title = parts.dropFirst().joined(separator: " - ").trimmingCharacters(in: .whitespaces)
    }

    private func uploadCoverImage() {
        let panel = NSOpenPanel()
        panel.allowedContentTypes = [.png, .jpeg, .webP, .gif]
        panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let url = panel.url,
              let data = try? Data(contentsOf: url) else { return }
        let mime = url.pathExtension.lowercased() == "png" ? "image/png" : "image/jpeg"
        let dataURL = "data:\(mime);base64,\(data.base64EncodedString())"
        Task {
            do {
                coverUrl = try await store.api.uploadArtwork(dataURL: dataURL)
            } catch {
                errorText = error.localizedDescription
            }
        }
    }

    private func save() async {
        guard let vid = track.videoId else { return }
        errorText = nil
        isSaving = true
        defer { isSaving = false }

        let patch: [String: Any?] = [
            "title": title.trimmingCharacters(in: .whitespaces),
            "artist": artist.trimmingCharacters(in: .whitespaces),
            "album_artist": albumArtist.trimmingCharacters(in: .whitespaces).isEmpty ? nil : albumArtist.trimmingCharacters(in: .whitespaces),
            "album": album.trimmingCharacters(in: .whitespaces),
            "track_number": Int(trackNumber.trimmingCharacters(in: .whitespaces)),
            "total_tracks": Int(totalTracks.trimmingCharacters(in: .whitespaces)),
            "disc_number": Int(discNumber.trimmingCharacters(in: .whitespaces)),
            "total_discs": Int(totalDiscs.trimmingCharacters(in: .whitespaces)),
            "year": year.trimmingCharacters(in: .whitespaces).isEmpty ? nil : year.trimmingCharacters(in: .whitespaces),
            "cover_url": coverUrl.trimmingCharacters(in: .whitespaces).isEmpty ? nil : coverUrl.trimmingCharacters(in: .whitespaces),
        ]
        do {
            try await store.saveTrackMetadata(videoId: vid, patch: patch)
            dismiss()
        } catch {
            errorText = error.localizedDescription
        }
    }

    private func sanitizePreview(_ value: String) -> String {
        let illegal = CharacterSet(charactersIn: "\\/:*?\"<>|")
        return value.components(separatedBy: illegal).joined(separator: "_")
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }
}

// MARK: - Big Expandable Sync Details Sheet

struct SyncDetailsSheet: View {
    @Environment(DewTubeStore.self) private var store
    @Environment(\.dismiss) private var dismiss

    enum FilterMode: String {
        case all, succeed, failed
    }

    @State private var filter: FilterMode = .all

    var body: some View {
        let job = store.lastJob
        let allItems = job?.items ?? []
        let total = job?.totalItems ?? allItems.count
        let succeeded = allItems.filter { $0.state == "done" }.count
        let failed = allItems.filter { $0.state == "failed" }.count
        let pct = total > 0 ? Int((Double(succeeded) / Double(total) * 100).rounded()) : 0
        let isRunning = store.activeJobId != nil

        let items: [JobItem] = {
            switch filter {
            case .all:
                return allItems
            case .succeed:
                return allItems.filter { $0.state == "done" }
            case .failed:
                return allItems.filter { $0.state == "failed" }
            }
        }()

        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Text("Sync Details")
                    .font(.system(size: 18, weight: .bold))

                FilterPillButton(
                    text: "\(total) songs",
                    color: .secondary,
                    isActive: filter == .all
                ) {
                    filter = .all
                }

                FilterPillButton(
                    text: "\(succeeded) succeed",
                    color: .green,
                    isActive: filter == .succeed
                ) {
                    filter = (filter == .succeed) ? .all : .succeed
                }

                if failed > 0 || filter == .failed {
                    FilterPillButton(
                        text: "\(failed) failed",
                        color: .red,
                        isActive: filter == .failed
                    ) {
                        filter = (filter == .failed) ? .all : .failed
                    }
                }

                StatusPill("\(pct)% synced", color: .accentColor)
                Spacer()
                if failed > 0 && !isRunning {
                    Button {
                        Task { await store.retryFailedBatch() }
                    } label: {
                        Label("Retry Failed (\(failed))", systemImage: "arrow.clockwise")
                    }
                    .buttonStyle(.glassProminent)
                    .controlSize(.small)
                }
                Button("Hide") { dismiss() }
                    .buttonStyle(.glass)
                    .controlSize(.small)
            }
            .padding(20)

            Divider().opacity(0.4)

            if items.isEmpty {
                ContentUnavailableView(
                    filter == .failed ? "No Failed Songs" : "No Matching Songs",
                    systemImage: filter == .failed ? "checkmark.circle" : "music.note",
                    description: Text(
                        filter == .failed
                            ? "Every track in this batch succeeded."
                            : "Click another status filter above to see songs."
                    )
                )
            } else {
                ScrollView {
                    LazyVStack(spacing: 6) {
                        ForEach(items) { item in
                            HStack(spacing: 12) {
                                CachedCoverImage(
                                    url: Formatters.resolvedCoverURL(item.coverUrl, baseURL: store.api.baseURL),
                                    cornerRadius: 7,
                                    size: 38
                                )
                                VStack(alignment: .leading, spacing: 2) {
                                    Text(item.title)
                                        .font(.system(size: 13, weight: .semibold))
                                        .lineLimit(1)
                                    Text(item.artist)
                                        .font(.caption)
                                        .foregroundStyle(.secondary)
                                        .lineLimit(1)
                                    if item.state == "failed", let err = item.errorMessage {
                                        Text(err)
                                            .font(.caption2)
                                            .foregroundStyle(.red)
                                            .lineLimit(2)
                                    }
                                }
                                Spacer()
                                if item.state == "done" {
                                    StatusPill("Succeed", color: .green)
                                } else if item.state == "failed" {
                                    StatusPill("Failed", color: .red)
                                    Button {
                                        Task { await store.retrySingleJobItem(item) }
                                    } label: {
                                        Image(systemName: "arrow.clockwise")
                                            .font(.system(size: 12, weight: .bold))
                                            .frame(width: 26, height: 26)
                                    }
                                    .buttonStyle(.glass)
                                    .disabled(isRunning)
                                    .help("Retry this song")
                                } else if item.state == "cancelled" {
                                    StatusPill("Cancelled", color: .secondary)
                                } else {
                                    StatusPill(item.state.capitalized, color: .orange)
                                }
                            }
                            .padding(.horizontal, 12)
                            .padding(.vertical, 8)
                            .background(
                                RoundedRectangle(cornerRadius: 12, style: .continuous)
                                    .fill(item.state == "failed" ? Color.red.opacity(0.10) : Color.primary.opacity(0.04))
                            )
                        }
                    }
                    .padding(16)
                }
            }
        }
        .frame(width: 760, height: 560)
    }
}

private struct FilterPillButton: View {
    let text: String
    let color: Color
    let isActive: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text(text)
                .font(.system(size: 10.5, weight: .semibold))
                .foregroundStyle(isActive ? .white : color)
                .padding(.horizontal, 9)
                .padding(.vertical, 3)
                .background(isActive ? color : color.opacity(0.15), in: Capsule())
                .overlay(
                    Capsule()
                        .stroke(isActive ? Color.white.opacity(0.35) : color.opacity(0.28), lineWidth: isActive ? 1 : 0.7)
                )
        }
        .buttonStyle(.plain)
        .help("Filter by \(text)")
    }
}

// MARK: - Theme Swatch Card

private struct ThemeCardButton: View {
    let theme: DewTubeTheme
    let isSelected: Bool
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 4) {
                    ForEach(Array(theme.swatchColors.enumerated()), id: \.offset) { _, color in
                        Circle()
                            .fill(color)
                            .frame(width: 14, height: 14)
                            .overlay(Circle().stroke(Color.primary.opacity(0.18), lineWidth: 0.7))
                    }
                    Spacer()
                    if isSelected {
                        Image(systemName: "checkmark.circle.fill")
                            .font(.system(size: 13))
                            .foregroundStyle(Color.accentColor)
                    }
                }
                Text(theme.displayName)
                    .font(.system(size: 12.5, weight: .semibold))
                    .foregroundStyle(.primary)
                Text(theme.subtitle)
                    .font(.system(size: 10))
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
                    .multilineTextAlignment(.leading)
            }
            .padding(10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .background(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(isSelected ? Color.accentColor.opacity(0.14) : Color.primary.opacity(0.05))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .stroke(isSelected ? Color.accentColor : Color.primary.opacity(0.12), lineWidth: isSelected ? 1.5 : 0.8)
            )
        }
        .buttonStyle(.plain)
    }
}

// MARK: - Selected Songs Queue Sheet (Grouped by Playlist)

struct SelectedQueueSheet: View {
    @Environment(DewTubeStore.self) private var store
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        let groups = store.selectedGroups
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Text("Selected Queue")
                    .font(.system(size: 18, weight: .bold))
                StatusPill("\(groups.count) playlist\(groups.count == 1 ? "" : "s")", color: .secondary)
                if store.totalSelectedTrackCount > 0 {
                    StatusPill("\(store.totalSelectedTrackCount) track\(store.totalSelectedTrackCount == 1 ? "" : "s")", color: .accentColor)
                }
                Spacer()
                if !groups.isEmpty {
                    Button("Clear All", role: .destructive) {
                        store.clearQueuedSelections()
                    }
                    .buttonStyle(.glass)
                    .controlSize(.small)
                }
                Button("Close") { dismiss() }
                    .buttonStyle(.glass)
                    .controlSize(.small)
            }
            .padding(20)

            Divider().opacity(0.4)

            if groups.isEmpty {
                ContentUnavailableView(
                    "Queue is Empty",
                    systemImage: "music.note.list",
                    description: Text("Select tracks or check playlists across your library to queue them here.")
                )
            } else {
                ScrollView {
                    VStack(alignment: .leading, spacing: 14) {
                        ForEach(groups) { group in
                            VStack(alignment: .leading, spacing: 6) {
                                HStack(spacing: 8) {
                                    Image(systemName: "music.note.list")
                                        .font(.system(size: 12, weight: .semibold))
                                        .foregroundStyle(Color.accentColor)
                                    Text(group.title)
                                        .font(.system(size: 13.5, weight: .bold))
                                    if group.isWholePlaylist {
                                        StatusPill("Whole Playlist", color: .blue)
                                    } else {
                                        StatusPill("\(group.tracks.count) selected", color: .secondary)
                                    }
                                    Spacer()
                                    Button {
                                        store.removePlaylistFromQueue(group.id)
                                    } label: {
                                        Image(systemName: "trash")
                                            .font(.system(size: 11))
                                    }
                                    .buttonStyle(.plain)
                                    .foregroundStyle(.secondary)
                                    .help("Remove playlist from queue")
                                }
                                .padding(.horizontal, 4)

                                if !group.tracks.isEmpty {
                                    ForEach(group.tracks) { tr in
                                        HStack(spacing: 10) {
                                            CachedCoverImage(
                                                url: Formatters.resolvedCoverURL(tr.coverUrl, baseURL: store.api.baseURL),
                                                cornerRadius: 6,
                                                size: 32
                                            )
                                            VStack(alignment: .leading, spacing: 1) {
                                                Text(tr.title)
                                                    .font(.system(size: 12.5, weight: .semibold))
                                                    .lineLimit(1)
                                                Text(tr.artist)
                                                    .font(.caption2)
                                                    .foregroundStyle(.secondary)
                                                    .lineLimit(1)
                                            }
                                            Spacer()
                                            if tr.hasCustomMetadata == true {
                                                StatusPill("Edited", color: .accentColor)
                                            }
                                            Text(Formatters.duration(tr.durationSeconds))
                                                .font(.system(size: 11, design: .monospaced))
                                                .foregroundStyle(.secondary)
                                            if let vid = tr.videoId {
                                                Button {
                                                    store.removeTrackFromQueue(videoId: vid, playlistId: group.id)
                                                } label: {
                                                    Image(systemName: "xmark")
                                                        .font(.system(size: 10, weight: .bold))
                                                }
                                                .buttonStyle(.plain)
                                                .foregroundStyle(.secondary)
                                                .help("Remove from queue")
                                            }
                                        }
                                        .padding(.horizontal, 10)
                                        .padding(.vertical, 6)
                                        .background(Color.primary.opacity(0.045), in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                                    }
                                }
                            }
                            .padding(12)
                            .background(Color.primary.opacity(0.04), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                        }
                    }
                    .padding(18)
                }
            }

            Divider().opacity(0.4)

            HStack {
                Spacer()
                Button {
                    Task { await store.startJob(mode: "download_mac") }
                } label: {
                    Label("Download to Mac", systemImage: "arrow.down.circle")
                }
                .buttonStyle(.glass)
                .disabled(store.activeJobId != nil || groups.isEmpty)

                Button {
                    Task { await store.startJob(mode: "sync_ipod") }
                } label: {
                    Label("Sync to iPod", systemImage: "bolt.fill")
                }
                .buttonStyle(.glassProminent)
                .disabled(store.activeJobId != nil || !store.ipodReady || groups.isEmpty)
            }
            .padding(16)
        }
        .frame(width: 660, height: 500)
    }
}

// MARK: - Advanced iPod Storage & DB Inspector Sheet (⌘I)

struct IpodInspectorSheet: View {
    @Environment(DewTubeStore.self) private var store
    @Environment(\.dismiss) private var dismiss

    @State private var info: IpodInspectResponse?
    @State private var isLoading = false
    @State private var errorText: String?

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: 10) {
                Image(systemName: "stethoscope")
                    .foregroundStyle(Color.accentColor)
                Text("iPod Storage Inspector")
                    .font(.system(size: 18, weight: .bold))
                Spacer()
                Button {
                    Task { await scan() }
                } label: {
                    Label(isLoading ? "Scanning…" : "Re-scan", systemImage: "arrow.clockwise")
                }
                .buttonStyle(.glass)
                .controlSize(.small)
                .disabled(isLoading)

                Button("Close") { dismiss() }
                    .buttonStyle(.glass)
                    .controlSize(.small)
            }
            .padding(20)

            Divider().opacity(0.4)

            if isLoading && info == nil {
                ProgressView("Scanning iPod filesystem & iTunesDB…")
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if let errorText {
                ContentUnavailableView(
                    "Scan Failed",
                    systemImage: "exclamationmark.triangle",
                    description: Text(errorText)
                )
            } else if let info {
                if !info.connected {
                    ContentUnavailableView(
                        "No iPod Connected",
                        systemImage: "ipod",
                        description: Text("Connect your iPod and click Re-scan to inspect live sync progress and database health.")
                    )
                } else {
                    ScrollView {
                        VStack(alignment: .leading, spacing: 14) {
                            inspectorCard("Device & Sync Status") {
                                row("Detected Device", info.deviceLabel ?? "Unknown")
                                row("Sync Target", (info.syncTarget ?? "rockbox").uppercased())
                                row("SysInfo File", info.sysinfoPresent == true ? "Present" : "Missing / Empty")
                                if let jid = info.activeJobId {
                                    row("Active Job", "\(jid) · \(info.activeJobCompleted ?? 0)/\(info.activeJobTotal ?? 0) (\(info.activeJobStatus ?? "running"))")
                                } else {
                                    row("Active Job", "Idle")
                                }
                            }

                            inspectorCard("Files Written to iPod") {
                                row("iPod_Control/Music files", "\(info.ipodControlMusicFiles ?? 0)")
                                row("Rockbox /Music files", "\(info.rockboxMusicFiles ?? 0)")
                                row("iTunesDB Size", Formatters.bytes(info.itunesDbSizeBytes))
                                row("iTunesDB Tracks", info.itunesDbTracks.map(String.init) ?? "—")
                                row("ArtworkDB Size", Formatters.bytes(info.artworkDbSizeBytes))
                                if let ithmbs = info.ithmbFiles, !ithmbs.isEmpty {
                                    row("Artwork .ithmb", ithmbs.map { "\($0.name) (\(Formatters.bytes($0.sizeBytes)))" }.joined(separator: ", "))
                                }
                            }

                            if let pls = info.itunesDbPlaylists, !pls.isEmpty {
                                inspectorCard("iTunesDB Playlists (\(pls.count))") {
                                    ForEach(pls) { pl in
                                        row(pl.name, "\(pl.tracks) track\(pl.tracks == 1 ? "" : "s")")
                                    }
                                }
                            }
                        }
                        .padding(18)
                    }
                }
            }
        }
        .frame(width: 560, height: 500)
        .task { await scan() }
    }

    private func inspectorCard<Content: View>(_ title: String, @ViewBuilder content: () -> Content) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            Text(title)
                .font(.system(size: 12.5, weight: .bold))
                .foregroundStyle(.secondary)
            content()
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.primary.opacity(0.05), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    private func row(_ label: String, _ value: String) -> some View {
        HStack(alignment: .top) {
            Text(label)
                .font(.caption)
                .foregroundStyle(.secondary)
            Spacer()
            Text(value)
                .font(.system(size: 12, weight: .semibold, design: .monospaced))
                .multilineTextAlignment(.trailing)
        }
    }

    private func scan() async {
        isLoading = true
        errorText = nil
        defer { isLoading = false }
        do {
            info = try await store.api.inspectIpod()
        } catch {
            errorText = error.localizedDescription
        }
    }
}
