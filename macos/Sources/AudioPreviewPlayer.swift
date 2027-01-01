import AVFoundation
import Foundation
import Observation

@MainActor
@Observable
final class AudioPreviewPlayer {
    private(set) var currentTrack: TrackItem?
    private(set) var isPlaying = false
    private(set) var isLoading = false
    private(set) var currentTime: Double = 0
    private(set) var duration: Double = 0
    private(set) var errorMessage: String?
    var volume: Float = 0.85 {
        didSet { player?.volume = isMuted ? 0 : volume }
    }
    var isMuted = false {
        didSet { player?.volume = isMuted ? 0 : volume }
    }

    private var player: AVPlayer?
    private var timeObserver: Any?
    private var statusObservation: NSKeyValueObservation?
    private var endObserver: NSObjectProtocol?
    private let baseURL: URL
    var onTrackEnded: (() -> Void)?
    var onError: ((String) -> Void)?

    init(baseURL: URL) {
        self.baseURL = baseURL
    }

    var isVisible: Bool { currentTrack != nil }

    func play(track: TrackItem) {
        guard let videoId = track.videoId, !videoId.isEmpty else { return }

        if currentTrack?.videoId == videoId, let player {
            if isPlaying {
                player.pause()
                isPlaying = false
            } else {
                player.play()
                isPlaying = true
            }
            return
        }

        teardownPlayer()
        currentTrack = track
        isLoading = true
        isPlaying = false
        errorMessage = nil
        currentTime = 0
        duration = Double(track.durationSeconds ?? 0)

        let url = baseURL.appendingPathComponent("api/preview/\(videoId).m4a")
        let asset = AVURLAsset(url: url, options: [AVURLAssetPreferPreciseDurationAndTimingKey: true])
        let item = AVPlayerItem(asset: asset)
        let newPlayer = AVPlayer(playerItem: item)
        newPlayer.automaticallyWaitsToMinimizeStalling = true
        newPlayer.volume = isMuted ? 0 : volume
        player = newPlayer

        statusObservation = item.observe(\.status, options: [.new]) { [weak self] avItem, _ in
            Task { @MainActor [weak self] in
                guard let self else { return }
                switch avItem.status {
                case .readyToPlay:
                    self.isLoading = false
                    let dur = CMTimeGetSeconds(avItem.duration)
                    if dur.isFinite && dur > 0 {
                        self.duration = dur
                    }
                case .failed:
                    self.isLoading = false
                    self.isPlaying = false
                    let fallbackMsg = avItem.error?.localizedDescription ?? "Could not play preview."
                    Task { @MainActor [weak self] in
                        guard let self else { return }
                        let friendly = await self.fetchFriendlyError(for: url) ?? fallbackMsg
                        self.errorMessage = friendly
                        self.onError?(friendly)
                    }
                default:
                    break
                }
            }
        }

        endObserver = NotificationCenter.default.addObserver(
            forName: .AVPlayerItemDidPlayToEndTime,
            object: item,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.isPlaying = false
                self?.currentTime = 0
                self?.onTrackEnded?()
            }
        }

        let interval = CMTime(seconds: 0.25, preferredTimescale: 600)
        timeObserver = newPlayer.addPeriodicTimeObserver(forInterval: interval, queue: .main) { [weak self] time in
            Task { @MainActor [weak self] in
                guard let self else { return }
                let sec = CMTimeGetSeconds(time)
                if sec.isFinite && sec >= 0 {
                    self.currentTime = sec
                }
                if let item = self.player?.currentItem {
                    let dur = CMTimeGetSeconds(item.duration)
                    if dur.isFinite && dur > 0 {
                        self.duration = dur
                    }
                }
            }
        }

        newPlayer.play()
        isPlaying = true
    }

    func togglePlayPause() {
        guard let player else { return }
        if isPlaying {
            player.pause()
            isPlaying = false
        } else {
            player.play()
            isPlaying = true
        }
    }

    func seek(to seconds: Double) {
        guard let player else { return }
        currentTime = seconds
        let target = CMTime(seconds: max(0, seconds), preferredTimescale: 600)
        player.seek(to: target, toleranceBefore: .zero, toleranceAfter: .zero)
    }

    func close() {
        teardownPlayer()
        currentTrack = nil
        isLoading = false
        isPlaying = false
        currentTime = 0
        duration = 0
        errorMessage = nil
    }

    private func teardownPlayer() {
        if let obs = timeObserver, let player {
            player.removeTimeObserver(obs)
        }
        timeObserver = nil
        statusObservation?.invalidate()
        statusObservation = nil
        if let endObs = endObserver {
            NotificationCenter.default.removeObserver(endObs)
        }
        endObserver = nil
        player?.pause()
        player = nil
    }

    private func fetchFriendlyError(for url: URL) async -> String? {
        var req = URLRequest(url: url, timeoutInterval: 4)
        req.httpMethod = "GET"
        req.setValue("bytes=0-1", forHTTPHeaderField: "Range")
        do {
            let (data, resp) = try await URLSession.shared.data(for: req)
            let code = (resp as? HTTPURLResponse)?.statusCode ?? 0
            if code >= 400,
               let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let detail = obj["detail"] as? String {
                let lower = detail.lowercased()
                if lower.contains("not a bot") {
                    return "YouTube bot check — enable 'Use Browser Cookies' in Settings"
                }
                if lower.contains("music premium") {
                    return "Music Premium only — enable 'Use Browser Cookies' in Settings"
                }
                return detail
            }
        } catch {
            return nil
        }
        return nil
    }
}
