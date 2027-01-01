import Foundation
import Observation
import SwiftUI

@MainActor
@Observable
final class DewTubeStore {
    let backend = BackendManager()
    let api: APIClient
    let preview: AudioPreviewPlayer

    var backendReady = false
    var startupError: String?

    // Auth & environment
    var authenticated = false
    var account: AccountInfo?
    var ffmpegReady = false
    var denoReady = false
    var ipod: IpodStatus = .disconnected
    var settings: AppSettings = .defaults

    // Playlists & persistent cross-playlist track selection
    var playlists: [PlaylistSummary] = []
    var selectedPlaylistIds: Set<String> = []
    var selectedTracksByPlaylist: [String: [String: TrackItem]] = [:]
    var selectedPlaylistTitles: [String: String] = [:]
    var activePlaylistId: String?
    var activePlaylistDetail: PlaylistDetail?
    var playlistFilter = ""
    var trackFilter = ""
    var isLoadingPlaylist = false
    var isEnriching = false

    // Theme (persisted in UserDefaults)
    var theme: DewTubeTheme = DewTubeTheme(rawValue: UserDefaults.standard.string(forKey: "dewtube_theme") ?? "") ?? .obsidian {
        didSet {
            UserDefaults.standard.set(theme.rawValue, forKey: "dewtube_theme")
        }
    }

    // Jobs (ONLY current-session or currently running — never reopen stale history)
    var activeJobId: String?
    var lastJob: JobSnapshot?
    var finalizingMessage: String?
    var finalizingProgress: Double?
    var sessionJobIds: Set<String> = []
    var dismissedJobIds: Set<String> = []
    var trackStates: [String: TrackLiveState] = [:]
    var failedVideoIds: Set<String> = []
    var lastJobMode = "download_mac"

    // Sheets & UI state
    var showAuthSheet = false
    var showSettingsSheet = false
    var showJobDetailsSheet = false
    var showQueueSheet = false
    var showIpodInspectorSheet = false
    var editingTrack: TrackItem?
    var toasts: [ToastItem] = []

    // Browser / account picker caches
    var browsers: [BrowserInfo] = []
    var accounts: [AccountInfo] = []

    private var pollTask: Task<Void, Never>?
    private var sseTask: Task<Void, Never>?

    init() {
        let base = backend.baseURL
        self.api = APIClient(baseURL: base)
        self.preview = AudioPreviewPlayer(baseURL: base)
        self.preview.onTrackEnded = { [weak self] in
            self?.playAdjacentPreview(offset: 1)
        }
        self.preview.onError = { [weak self] msg in
            self?.showToast("Preview error: \(msg)", kind: .error)
        }
    }

    var filteredPlaylists: [PlaylistSummary] {
        let q = playlistFilter.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !q.isEmpty else { return playlists }
        return playlists.filter { $0.title.lowercased().contains(q) }
    }

    var filteredTracks: [TrackItem] {
        guard let tracks = activePlaylistDetail?.tracks else { return [] }
        let q = trackFilter.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        guard !q.isEmpty else { return tracks }
        return tracks.filter {
            $0.title.lowercased().contains(q)
                || $0.artist.lowercased().contains(q)
                || ($0.album ?? "").lowercased().contains(q)
        }
    }

    struct SelectedPlaylistGroup: Identifiable {
        let id: String
        let title: String
        let isWholePlaylist: Bool
        let tracks: [TrackItem]
    }

    var selectedGroups: [SelectedPlaylistGroup] {
        var ids = Array(selectedTracksByPlaylist.keys)
        for pid in selectedPlaylistIds where !ids.contains(pid) {
            ids.append(pid)
        }
        return ids.compactMap { pid in
            let title = selectedPlaylistTitles[pid]
                ?? playlists.first(where: { $0.id == pid })?.title
                ?? pid
            let isWhole = selectedPlaylistIds.contains(pid)
            let tracks = (selectedTracksByPlaylist[pid]?.values.sorted {
                ($0.trackNumber ?? $0.playlistIndex ?? 9999) < ($1.trackNumber ?? $1.playlistIndex ?? 9999)
            }) ?? []
            if !isWhole && tracks.isEmpty { return nil }
            return SelectedPlaylistGroup(id: pid, title: title, isWholePlaylist: isWhole, tracks: tracks)
        }
    }

    var totalSelectedTrackCount: Int {
        selectedTracksByPlaylist.values.reduce(0) { $0 + $1.count }
    }

    var totalQueuedItemCount: Int {
        let specific = totalSelectedTrackCount
        let wholeOnly = selectedPlaylistIds.subtracting(selectedTracksByPlaylist.keys).count
        return specific + wholeOnly
    }

    func isTrackSelected(_ videoId: String, in playlistId: String? = nil) -> Bool {
        guard let pid = playlistId ?? activePlaylistId else { return false }
        return selectedTracksByPlaylist[pid]?[videoId] != nil
    }

    func selectedCount(in playlistId: String) -> Int {
        selectedTracksByPlaylist[playlistId]?.count ?? 0
    }

    var targetPlaylistIds: [String] {
        var set = selectedPlaylistIds
        set.formUnion(selectedTracksByPlaylist.keys)
        if !set.isEmpty {
            return Array(set)
        }
        if let activePlaylistId {
            return [activePlaylistId]
        }
        return []
    }

    var ipodReady: Bool {
        ipod.connected && ipod.permissionError != true
    }

    var showJobDrawer: Bool {
        guard let job = lastJob else { return false }
        if activeJobId != nil { return true }
        return sessionJobIds.contains(job.jobId) && !dismissedJobIds.contains(job.jobId)
    }

    var showBottomSheet: Bool {
        let hasSelection = authenticated && (
            activePlaylistId != nil
                || !selectedPlaylistIds.isEmpty
                || !selectedTracksByPlaylist.isEmpty
        )
        return hasSelection || showJobDrawer
    }

    var selectionSummaryText: String {
        let fmt = settings.audioFormat.uppercased()
        if !authenticated {
            return "Connect YouTube Music to start downloading playlists."
        }
        let groupCount = selectedGroups.count
        let trackCount = totalSelectedTrackCount
        if trackCount > 0 && !selectedPlaylistIds.isEmpty {
            return "\(trackCount) track(s) + \(selectedPlaylistIds.count) playlist(s) queued · \(fmt)"
        }
        if trackCount > 0 {
            return "\(trackCount) track(s) across \(groupCount) playlist(s) · \(fmt)"
        }
        if !selectedPlaylistIds.isEmpty {
            return "\(selectedPlaylistIds.count) playlist(s) checked · \(fmt) + 500×500 Cover Art"
        }
        if let detail = activePlaylistDetail {
            return "\"\(detail.title)\" (\(detail.trackCount) tracks) · \(fmt)"
        }
        return "Select a playlist in the sidebar to download or sync."
    }

    func bootstrap() async {
        let ok = await backend.ensureRunning()
        backendReady = ok
        if !ok {
            startupError = "Could not start the DewTube Python backend inside \(backend.projectDirectory.path)."
            return
        }
        startEventStream()
        await refreshStatus()
        startPolling()
    }

    func shutdown() {
        pollTask?.cancel()
        sseTask?.cancel()
        preview.close()
        backend.stopIfOwned()
    }

    private func startPolling() {
        pollTask?.cancel()
        pollTask = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(6))
                guard !Task.isCancelled else { break }
                await self?.refreshStatus(silent: true)
            }
        }
    }

    private func startEventStream() {
        sseTask?.cancel()
        sseTask = Task { [weak self] in
            guard let self else { return }
            await self.api.streamEvents { event, data in
                Task { @MainActor [weak self] in
                    self?.handleSSE(event: event, data: data)
                }
            }
        }
    }

    func showToast(_ message: String, kind: ToastItem.ToastKind = .info) {
        let item = ToastItem(message: message, kind: kind)
        withAnimation(.snappy(duration: 0.25)) {
            toasts.append(item)
        }
        Task { [weak self] in
            try? await Task.sleep(for: .seconds(4))
            await MainActor.run {
                withAnimation(.easeOut(duration: 0.22)) {
                    self?.toasts.removeAll { $0.id == item.id }
                }
            }
        }
    }

    func refreshStatus(silent: Bool = false) async {
        do {
            let status = try await api.fetchStatus()
            let wasAuth = authenticated
            authenticated = status.authenticated
            account = status.account
            ffmpegReady = status.ffmpegReady
            denoReady = status.denoReady
            ipod = status.ipod
            settings = status.settings
            activeJobId = status.activeJobId

            if let aid = status.activeJobId {
                sessionJobIds.insert(aid)
            }

            if let latest = status.latestJob,
               sessionJobIds.contains(latest.jobId),
               !dismissedJobIds.contains(latest.jobId) {
                hydrateJob(latest)
            }

            if authenticated && (!wasAuth || playlists.isEmpty) {
                await loadPlaylists()
            }
        } catch {
            if !silent {
                showToast(error.localizedDescription, kind: .error)
            }
        }
    }

    func loadPlaylists() async {
        guard authenticated else { return }
        do {
            playlists = try await api.listPlaylists()
        } catch {
            showToast(error.localizedDescription, kind: .error)
        }
    }

    func selectPlaylist(_ playlistId: String, enrichAlbums: Bool = false) async {
        activePlaylistId = playlistId
        isLoadingPlaylist = !enrichAlbums
        if enrichAlbums { isEnriching = true }
        defer {
            isLoadingPlaylist = false
            isEnriching = false
        }
        do {
            let detail = try await api.getPlaylistDetail(id: playlistId, enrichAlbums: enrichAlbums)
            activePlaylistDetail = detail
            selectedPlaylistTitles[playlistId] = detail.title
            if enrichAlbums {
                showToast("Album years, track numbers & covers updated.", kind: .success)
            }
        } catch {
            showToast(error.localizedDescription, kind: .error)
        }
    }

    func clearPlaylistSelection() {
        selectedPlaylistIds.removeAll()
        selectedTracksByPlaylist.removeAll()
        activePlaylistId = nil
        activePlaylistDetail = nil
        showQueueSheet = false
    }

    func clearQueuedSelections() {
        selectedPlaylistIds.removeAll()
        selectedTracksByPlaylist.removeAll()
        showQueueSheet = false
    }

    func removePlaylistFromQueue(_ playlistId: String) {
        selectedPlaylistIds.remove(playlistId)
        selectedTracksByPlaylist.removeValue(forKey: playlistId)
    }

    func removeTrackFromQueue(videoId: String, playlistId: String) {
        guard var map = selectedTracksByPlaylist[playlistId] else { return }
        map.removeValue(forKey: videoId)
        if map.isEmpty {
            selectedTracksByPlaylist.removeValue(forKey: playlistId)
        } else {
            selectedTracksByPlaylist[playlistId] = map
        }
    }

    func toggleSelectAllVisiblePlaylists() {
        for pl in filteredPlaylists {
            selectedPlaylistIds.insert(pl.id)
            selectedPlaylistTitles[pl.id] = pl.title
        }
    }

    func toggleTrackSelection(_ track: TrackItem, in playlistId: String? = nil) {
        guard let vid = track.videoId, let pid = playlistId ?? activePlaylistId else { return }
        var map = selectedTracksByPlaylist[pid] ?? [:]
        if map[vid] != nil {
            map.removeValue(forKey: vid)
        } else {
            map[vid] = track
            if let title = activePlaylistDetail?.title, activePlaylistId == pid {
                selectedPlaylistTitles[pid] = title
            }
        }
        if map.isEmpty {
            selectedTracksByPlaylist.removeValue(forKey: pid)
        } else {
            selectedTracksByPlaylist[pid] = map
        }
    }

    func toggleSelectAllVisibleTracks(_ selectAll: Bool) {
        guard let pid = activePlaylistId else { return }
        var map = selectedTracksByPlaylist[pid] ?? [:]
        for tr in filteredTracks where tr.isAvailable {
            guard let vid = tr.videoId else { continue }
            if selectAll {
                map[vid] = tr
            } else {
                map.removeValue(forKey: vid)
            }
        }
        if map.isEmpty {
            selectedTracksByPlaylist.removeValue(forKey: pid)
        } else {
            selectedTracksByPlaylist[pid] = map
            if let title = activePlaylistDetail?.title {
                selectedPlaylistTitles[pid] = title
            }
        }
    }

    func updateSettings(_ patch: [String: Any?]) async -> Bool {
        do {
            let res = try await api.updateSettings(patch)
            settings = res.settings
            ipod = res.ipod
            if let pid = activePlaylistId,
               patch.keys.contains("audio_format") || patch.keys.contains("ipod_mount_override") {
                await selectPlaylist(pid, enrichAlbums: false)
            }
            return true
        } catch {
            showToast(error.localizedDescription, kind: .error)
            return false
        }
    }

    func ejectIpod() async {
        do {
            let msg = try await api.ejectIpod()
            showToast(msg, kind: .success)
            await refreshStatus(silent: true)
        } catch {
            showToast(error.localizedDescription, kind: .error)
        }
    }

    // MARK: - Auth

    func prepareAuthSheet() async {
        do {
            async let browsersTask = api.listBrowsers()
            async let accountsTask = authenticated ? api.listAccounts() : []
            let (b, a) = try await (browsersTask, accountsTask)
            browsers = b
            accounts = a
        } catch {
            // Keep previously loaded values
        }
    }

    func connectFromBrowser(_ browserId: String) async throws {
        let res = try await api.connectFromBrowser(browserId)
        activePlaylistId = nil
        activePlaylistDetail = nil
        selectedPlaylistIds.removeAll()
        selectedTracksByPlaylist.removeAll()
        let count = (res["sample_playlists_found"] as? Int) ?? 0
        let who = (res["account"] as? [String: Any])?["name"] as? String
        selectedPlaylistIds.removeAll()
        selectedTracksByPlaylist.removeAll()
        showToast(
            "Connected from \(browserId)\(who.map { " as \($0)" } ?? "") (\(count)+ playlists)",
            kind: .success
        )
        await refreshStatus()
        await loadPlaylists()
    }

    func connectWithHeaders(_ raw: String) async throws {
        _ = try await api.connectWithHeaders(raw)
        showToast("Connected to YouTube Music!", kind: .success)
        await refreshStatus()
        await loadPlaylists()
    }

    func switchAccount(_ authuser: String) async {
        do {
            _ = try await api.switchAccount(authuser: authuser)
            activePlaylistId = nil
            activePlaylistDetail = nil
            selectedPlaylistIds.removeAll()
            selectedTracksByPlaylist.removeAll()
            showToast("Switched Google account.", kind: .success)
            await refreshStatus()
            await loadPlaylists()
            await prepareAuthSheet()
        } catch {
            showToast(error.localizedDescription, kind: .error)
        }
    }

    func disconnectAccount() async {
        do {
            try await api.disconnectAuth()
            authenticated = false
            account = nil
            playlists = []
            accounts = []
            clearPlaylistSelection()
            showAuthSheet = false
            showToast("Disconnected YouTube Music.", kind: .info)
        } catch {
            showToast(error.localizedDescription, kind: .error)
        }
    }

    // MARK: - Jobs

    func startJob(
        mode: String,
        overrideVideoIds: [String]? = nil,
        overridePlaylistIds: [String]? = nil
    ) async {
        let pIds: [String]
        let vIds: [String]?
        var perPlaylistMap: [String: [String]]? = nil

        if let overridePlaylistIds, !overridePlaylistIds.isEmpty {
            pIds = overridePlaylistIds
            vIds = overrideVideoIds
        } else if !selectedTracksByPlaylist.isEmpty || !selectedPlaylistIds.isEmpty {
            var allPlIds = Set(selectedPlaylistIds)
            var mapOut: [String: [String]] = [:]
            for (pid, trackMap) in selectedTracksByPlaylist {
                allPlIds.insert(pid)
                // If the user did NOT check the whole playlist, sync strictly ONLY the checked tracks!
                if !selectedPlaylistIds.contains(pid) {
                    mapOut[pid] = Array(trackMap.keys)
                }
            }
            pIds = Array(allPlIds)
            vIds = overrideVideoIds
            perPlaylistMap = mapOut.isEmpty ? nil : mapOut
        } else if let activePlaylistId {
            pIds = [activePlaylistId]
            vIds = overrideVideoIds
        } else {
            return
        }
        guard !pIds.isEmpty else { return }

        lastJobMode = mode
        failedVideoIds.removeAll()
        showQueueSheet = false

        do {
            let job = try await api.startJob(
                mode: mode,
                playlistIds: pIds,
                videoIds: vIds,
                playlistVideoIds: perPlaylistMap
            )
            activeJobId = job.jobId
            sessionJobIds.insert(job.jobId)
            dismissedJobIds.remove(job.jobId)
            hydrateJob(job)
        } catch {
            showToast(error.localizedDescription, kind: .error)
        }
    }

    func cancelActiveJob() async {
        do {
            try await api.cancelJob()
        } catch {
            showToast(error.localizedDescription, kind: .error)
        }
    }

    func retryFailedBatch() async {
        guard let job = lastJob, activeJobId == nil else { return }
        let failedItems = job.items.filter { $0.state == "failed" }
        let videoIds = failedItems.isEmpty ? Array(failedVideoIds) : failedItems.map(\.videoId)
        guard !videoIds.isEmpty else { return }

        var plSet = Set(failedItems.compactMap(\.playlistId))
        if plSet.isEmpty, let pls = job.playlists {
            plSet = Set(pls.compactMap(\.id))
        }
        await startJob(
            mode: job.mode,
            overrideVideoIds: videoIds,
            overridePlaylistIds: Array(plSet)
        )
    }

    func retrySingleJobItem(_ item: JobItem) async {
        guard activeJobId == nil else { return }
        let mode = lastJob?.mode ?? lastJobMode
        let fallbackPlaylists = (lastJob?.playlists ?? []).compactMap(\.id)
        let plIds = item.playlistId.map { [$0] } ?? fallbackPlaylists
        await startJob(mode: mode, overrideVideoIds: [item.videoId], overridePlaylistIds: plIds)
    }

    func dismissJobDrawer() {
        guard activeJobId == nil else { return }
        if let id = lastJob?.jobId {
            dismissedJobIds.insert(id)
        }
        showJobDetailsSheet = false
    }

    private func hydrateJob(_ job: JobSnapshot) {
        lastJob = job
        lastJobMode = job.mode
        failedVideoIds.removeAll()
        for item in job.items {
            trackStates[item.videoId] = TrackLiveState(
                state: item.state,
                progress: item.progress,
                error: item.errorMessage
            )
            if item.state == "failed" {
                failedVideoIds.insert(item.videoId)
            }
        }
    }

    private func handleSSE(event: String, data: [String: Any]) {
        switch event {
        case "job_started":
            guard let jobId = data["job_id"] as? String else { return }
            activeJobId = jobId
            sessionJobIds.insert(jobId)
            dismissedJobIds.remove(jobId)
            failedVideoIds.removeAll()
            Task { [weak self] in
                guard let self else { return }
                if let job = try? await self.api.getJob(jobId: jobId) {
                    self.hydrateJob(job)
                }
            }

        case "track_progress":
            guard let vid = data["video_id"] as? String,
                  let st = data["state"] as? String else { return }
            let prog = (data["progress"] as? Double) ?? 0
            trackStates[vid] = TrackLiveState(state: st, progress: prog, error: nil)
            if var job = lastJob, let idx = job.items.firstIndex(where: { $0.videoId == vid }) {
                job.items[idx].state = st
                job.items[idx].progress = prog
                if st == "done" {
                    job.items[idx].errorMessage = nil
                    job.completedItems = job.items.filter { $0.state == "done" }.count
                }
                lastJob = job
            }
            if st == "done", var detail = activePlaylistDetail,
               let idx = detail.tracks.firstIndex(where: { $0.videoId == vid }) {
                if lastJobMode == "sync_ipod" {
                    detail.tracks[idx].onIpod = true
                    detail.tracks[idx].onMac = settings.storageMode == "keep_mac_copy"
                } else {
                    detail.tracks[idx].onMac = true
                }
                activePlaylistDetail = detail
            }

        case "track_failed":
            guard let vid = data["video_id"] as? String else { return }
            let err = (data["error"] as? String) ?? "Failed"
            failedVideoIds.insert(vid)
            trackStates[vid] = TrackLiveState(state: "failed", progress: 0, error: err)
            if var job = lastJob, let idx = job.items.firstIndex(where: { $0.videoId == vid }) {
                job.items[idx].state = "failed"
                job.items[idx].progress = 0
                job.items[idx].errorMessage = err
                job.failedItems = job.items.filter { $0.state == "failed" }.count
                lastJob = job
            }
            let title = (data["title"] as? String) ?? "track"
            showToast("Failed \"\(title)\": \(err)", kind: .error)

        case "job_finalizing":
            let msg = (data["message"] as? String) ?? "Finalizing iPod database…"
            let cur = (data["current"] as? Int) ?? 0
            let tot = (data["total"] as? Int) ?? 0
            finalizingMessage = tot > 0 ? "\(msg) (\(cur)/\(tot))" : msg
            finalizingProgress = tot > 0 ? Double(cur) / Double(tot) : nil

        case "job_finished":
            activeJobId = nil
            finalizingMessage = nil
            finalizingProgress = nil
            let status = (data["status"] as? String) ?? "completed"
            let done = (data["completed_items"] as? Int) ?? 0
            let failed = (data["failed_items"] as? Int) ?? 0
            if status == "completed" {
                showToast("Finished! \(done) track(s) synced.", kind: .success)
            } else if status == "cancelled" {
                showToast("Sync cancelled.", kind: .info)
            } else {
                showToast("\(done) succeeded, \(failed) failed.", kind: .error)
            }
            if let jobId = data["job_id"] as? String {
                Task { [weak self] in
                    guard let self else { return }
                    if let job = try? await self.api.getJob(jobId: jobId) {
                        self.hydrateJob(job)
                    }
                    await self.refreshStatus(silent: true)
                    if let pid = self.activePlaylistId {
                        await self.selectPlaylist(pid, enrichAlbums: false)
                    }
                }
            }

        default:
            break
        }
    }

    // MARK: - Preview Navigation

    func playAdjacentPreview(offset: Int) {
        let playable = filteredTracks.filter { $0.isAvailable && $0.videoId != nil }
        guard !playable.isEmpty else { return }
        guard let currentId = preview.currentTrack?.videoId,
              let idx = playable.firstIndex(where: { $0.videoId == currentId }) else {
            preview.play(track: playable[0])
            return
        }
        let nextIdx = (idx + offset + playable.count) % playable.count
        preview.play(track: playable[nextIdx])
    }

    // MARK: - Metadata Editing

    func saveTrackMetadata(videoId: String, patch: [String: Any?]) async throws {
        _ = try await api.saveTrackMetadata(videoId: videoId, patch: patch)
        if let pid = activePlaylistId {
            await selectPlaylist(pid, enrichAlbums: false)
        }
        showToast("Track metadata saved.", kind: .success)
    }

    func resetTrackMetadata(videoId: String) async throws {
        try await api.resetTrackMetadata(videoId: videoId)
        if let pid = activePlaylistId {
            await selectPlaylist(pid, enrichAlbums: false)
        }
        showToast("Restored original YouTube Music metadata.", kind: .info)
    }
}
