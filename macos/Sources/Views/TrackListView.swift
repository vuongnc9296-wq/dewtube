import SwiftUI

struct TrackListView: View {
    @Environment(DewTubeStore.self) private var store

    var body: some View {
        let tracks = store.filteredTracks
        VStack(spacing: 0) {
            // Sticky table header
            HStack(spacing: 10) {
                Toggle("", isOn: Binding(
                    get: {
                        let avail = tracks.compactMap { $0.isAvailable ? $0.videoId : nil }
                        return !avail.isEmpty && avail.allSatisfy { store.isTrackSelected($0) }
                    },
                    set: { store.toggleSelectAllVisibleTracks($0) }
                ))
                .toggleStyle(.checkbox)
                .labelsHidden()
                .frame(width: 24)

                Text("#")
                    .frame(width: 28, alignment: .trailing)
                Color.clear.frame(width: 44, height: 1)
                Text("TITLE & ARTIST")
                    .frame(maxWidth: .infinity, alignment: .leading)
                Text("ALBUM")
                    .frame(width: 190, alignment: .leading)
                Text("YEAR")
                    .frame(width: 46, alignment: .leading)
                Text("TIME")
                    .frame(width: 48, alignment: .trailing)
                Text("STATUS")
                    .frame(width: 132, alignment: .leading)
                Color.clear.frame(width: 30, height: 1)
            }
            .font(.system(size: 10.5, weight: .semibold))
            .foregroundStyle(.secondary)
            .padding(.horizontal, 18)
            .padding(.vertical, 8)
            .background(.ultraThinMaterial)

            Divider().opacity(0.4)

            ScrollView {
                LazyVStack(spacing: 2) {
                    ForEach(tracks) { track in
                        TrackRowView(track: track)
                    }
                }
                .padding(.horizontal, 12)
                .padding(.vertical, 8)
                .padding(.bottom, 12)
            }
        }
    }
}

private struct TrackRowView: View {
    @Environment(DewTubeStore.self) private var store
    let track: TrackItem
    @State private var isHovered = false
    @State private var cursorLocation: CGPoint = .zero

    private var isSelected: Bool {
        guard let vid = track.videoId else { return false }
        return store.isTrackSelected(vid)
    }

    private var isCurrentPreview: Bool {
        guard let vid = track.videoId else { return false }
        return store.preview.currentTrack?.videoId == vid
    }

    var body: some View {
        HStack(spacing: 10) {
            Toggle("", isOn: Binding(
                get: { isSelected },
                set: { _ in
                    if track.isAvailable {
                        store.toggleTrackSelection(track)
                    }
                }
            ))
            .toggleStyle(.checkbox)
            .labelsHidden()
            .disabled(!track.isAvailable)
            .frame(width: 24)

            Text("\(track.trackNumber ?? track.playlistIndex ?? 0)")
                .font(.system(size: 11.5, design: .monospaced))
                .foregroundStyle(.secondary)
                .frame(width: 28, alignment: .trailing)

            // Thumbnail with hover Play / Pause button
            ZStack {
                CachedCoverImage(
                    url: Formatters.resolvedCoverURL(track.coverUrl, baseURL: store.api.baseURL),
                    cornerRadius: 7,
                    size: 42
                )

                if track.isAvailable && (isHovered || isCurrentPreview) {
                    Button {
                        store.preview.play(track: track)
                    } label: {
                        ZStack {
                            RoundedRectangle(cornerRadius: 7, style: .continuous)
                                .fill(.black.opacity(0.55))
                            Image(systemName: (isCurrentPreview && store.preview.isPlaying) ? "pause.fill" : "play.fill")
                                .font(.system(size: 15, weight: .bold))
                                .foregroundStyle(.white)
                                .offset(x: (isCurrentPreview && store.preview.isPlaying) ? 0 : 1)
                        }
                        .frame(width: 42, height: 42)
                    }
                    .buttonStyle(.plain)
                    .help(isCurrentPreview && store.preview.isPlaying ? "Pause preview" : "Preview track")
                }
            }
            .frame(width: 42, height: 42)

            // Title & Artist
            VStack(alignment: .leading, spacing: 2) {
                HStack(spacing: 6) {
                    Text(track.title)
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(track.isAvailable ? .primary : .secondary)
                        .lineLimit(1)
                    if track.hasCustomMetadata == true {
                        Text("Edited")
                            .font(.system(size: 9.5, weight: .semibold))
                            .padding(.horizontal, 6)
                            .padding(.vertical, 1.5)
                            .background(Color.accentColor.opacity(0.20), in: Capsule())
                            .foregroundStyle(Color.accentColor)
                    }
                }
                Text(track.artist)
                    .font(.system(size: 11.5))
                    .foregroundStyle(.secondary)
                    .lineLimit(1)
            }
            .frame(maxWidth: .infinity, alignment: .leading)

            Text(track.album ?? "—")
                .font(.system(size: 12))
                .foregroundStyle(.secondary)
                .lineLimit(1)
                .frame(width: 190, alignment: .leading)

            Text(track.year ?? "—")
                .font(.system(size: 11.5, design: .monospaced))
                .foregroundStyle(.secondary)
                .frame(width: 46, alignment: .leading)

            Text(Formatters.duration(track.durationSeconds))
                .font(.system(size: 11.5, design: .monospaced))
                .foregroundStyle(.secondary)
                .frame(width: 48, alignment: .trailing)

            StatusPillsView(track: track)
                .frame(width: 132, alignment: .leading)

            Button {
                store.editingTrack = track
            } label: {
                Image(systemName: "pencil")
                    .font(.system(size: 12, weight: .medium))
                    .foregroundStyle(isHovered ? .primary : .secondary)
                    .frame(width: 26, height: 26)
            }
            .buttonStyle(.plain)
            .opacity(track.isAvailable ? (isHovered ? 1 : 0.45) : 0)
            .disabled(!track.isAvailable)
            .help("Edit metadata before download")
            .frame(width: 30)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 6)
        .background(
            CursorSpotlightBackground(
                isHovered: isHovered && track.isAvailable,
                isSelected: isSelected,
                cursorLocation: cursorLocation,
                theme: store.theme,
                cornerRadius: 10,
                spotRadius: 210
            )
        )
        .contentShape(Rectangle())
        .onContinuousHover { phase in
            switch phase {
            case .active(let loc):
                isHovered = true
                cursorLocation = loc
            case .ended:
                isHovered = false
            }
        }
        .onTapGesture {
            if track.isAvailable {
                store.toggleTrackSelection(track)
            }
        }
        .opacity(track.isAvailable ? 1 : 0.45)
    }
}

private struct StatusPillsView: View {
    @Environment(DewTubeStore.self) private var store
    let track: TrackItem

    var body: some View {
        HStack(spacing: 4) {
            if !track.isAvailable {
                StatusPill("Unavailable", color: .secondary)
            } else if let vid = track.videoId,
                      let live = store.trackStates[vid],
                      live.state != "done" {
                switch live.state {
                case "failed":
                    StatusPill("Failed", color: .red)
                        .help(live.error ?? "Download failed")
                case "cancelled":
                    StatusPill("Cancelled", color: .secondary)
                default:
                    let pct = live.progress > 0 ? " \(Int((live.progress * 100).rounded()))%" : ""
                    StatusPill("\(stepLabel(live.state))\(pct)", color: .orange)
                }
            } else {
                if track.onIpod {
                    StatusPill("On iPod", color: .green)
                }
                if track.onMac {
                    StatusPill("On Mac", color: .blue)
                }
                if !track.onIpod && !track.onMac {
                    StatusPill("Not synced", color: .secondary)
                }
            }
        }
    }

    private func stepLabel(_ st: String) -> String {
        switch st {
        case "queued": return "Queued"
        case "downloading": return "Downloading"
        case "transcoding": return "Encoding"
        case "tagging": return "Tagging"
        case "transferring": return "Copying"
        default: return st.capitalized
        }
    }
}

struct StatusPill: View {
    let text: String
    let color: Color

    init(_ text: String, color: Color) {
        self.text = text
        self.color = color
    }

    var body: some View {
        Text(text)
            .font(.system(size: 10.5, weight: .semibold))
            .foregroundStyle(color)
            .padding(.horizontal, 8)
            .padding(.vertical, 2.5)
            .background(color.opacity(0.15), in: Capsule())
    }
}
