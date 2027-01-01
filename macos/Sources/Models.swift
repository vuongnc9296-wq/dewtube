import Foundation

struct StatusResponse: Decodable {
    let authenticated: Bool
    let account: AccountInfo?
    let ffmpegReady: Bool
    let denoReady: Bool
    let ipod: IpodStatus
    let settings: AppSettings
    let activeJobId: String?
    let latestJob: JobSnapshot?

    enum CodingKeys: String, CodingKey {
        case authenticated, account, ipod, settings
        case ffmpegReady = "ffmpeg_ready"
        case denoReady = "deno_ready"
        case activeJobId = "active_job_id"
        case latestJob = "latest_job"
    }
}

struct AccountInfo: Decodable, Identifiable, Equatable {
    var id: String { authuser }
    let authuser: String
    let name: String
    let handle: String?
    let photoUrl: String?
    let playlistCount: Int?
    let active: Bool?

    enum CodingKeys: String, CodingKey {
        case authuser, name, handle, active
        case photoUrl = "photo_url"
        case playlistCount = "playlist_count"
    }
}

struct BrowserInfo: Decodable, Identifiable, Equatable {
    let id: String
    let name: String
    let detected: Bool
}

struct IpodStatus: Decodable, Equatable {
    let connected: Bool
    let volumeName: String?
    let mountPath: String?
    let ipodId: String?
    let hasRockboxDir: Bool?
    let hasItunesDb: Bool?
    let totalBytes: Int64?
    let freeBytes: Int64?
    let permissionError: Bool?
    let message: String?

    enum CodingKeys: String, CodingKey {
        case connected, message
        case volumeName = "volume_name"
        case mountPath = "mount_path"
        case ipodId = "ipod_id"
        case hasRockboxDir = "has_rockbox_dir"
        case hasItunesDb = "has_itunes_db"
        case totalBytes = "total_bytes"
        case freeBytes = "free_bytes"
        case permissionError = "permission_error"
    }

    static let disconnected = IpodStatus(
        connected: false,
        volumeName: nil,
        mountPath: nil,
        ipodId: nil,
        hasRockboxDir: false,
        hasItunesDb: false,
        totalBytes: nil,
        freeBytes: nil,
        permissionError: false,
        message: "Plug in iPod anytime"
    )
}

struct AppSettings: Codable, Equatable {
    var audioFormat: String
    var mp3Quality: String
    var storageMode: String
    var thumbnailCropMode: String
    var syncTarget: String?
    var useBrowserCookiesForDownloads: Bool?
    var macLibraryDir: String
    var ipodMountOverride: String?

    enum CodingKeys: String, CodingKey {
        case audioFormat = "audio_format"
        case mp3Quality = "mp3_quality"
        case storageMode = "storage_mode"
        case thumbnailCropMode = "thumbnail_crop_mode"
        case syncTarget = "sync_target"
        case useBrowserCookiesForDownloads = "use_browser_cookies_for_downloads"
        case macLibraryDir = "mac_library_dir"
        case ipodMountOverride = "ipod_mount_override"
    }

    static let defaults = AppSettings(
        audioFormat: "mp3",
        mp3Quality: "v0",
        storageMode: "keep_mac_copy",
        thumbnailCropMode: "center_crop",
        syncTarget: "rockbox",
        useBrowserCookiesForDownloads: false,
        macLibraryDir: "~/Music/DewTube",
        ipodMountOverride: nil
    )
}

struct PlaylistSummary: Decodable, Identifiable, Equatable {
    let id: String
    let title: String
    let count: Int?
    let description: String?
    let thumbnail: String?
    let isLikedMusic: Bool?

    enum CodingKeys: String, CodingKey {
        case id, title, count, description, thumbnail
        case isLikedMusic = "is_liked_music"
    }
}

struct PlaylistDetail: Decodable, Identifiable, Equatable {
    let id: String
    let title: String
    let thumbnail: String?
    let trackCount: Int
    var tracks: [TrackItem]

    enum CodingKeys: String, CodingKey {
        case id, title, thumbnail, tracks
        case trackCount = "track_count"
    }
}

struct TrackItem: Decodable, Identifiable, Equatable {
    var id: String { videoId ?? "\(playlistIndex ?? 0)-\(title)" }
    let videoId: String?
    let playlistIndex: Int?
    var title: String
    var artist: String
    var albumArtist: String?
    var album: String?
    var trackNumber: Int?
    var totalTracks: Int?
    var discNumber: Int?
    var totalDiscs: Int?
    var year: String?
    let durationSeconds: Int?
    var coverUrl: String?
    let isAvailable: Bool
    var onMac: Bool
    var onIpod: Bool
    var hasCustomMetadata: Bool?
    var metadataOverrides: TrackMetadataOverrides?
    var originalMetadata: OriginalTrackMetadata?

    enum CodingKeys: String, CodingKey {
        case title, artist, album, year
        case videoId = "video_id"
        case playlistIndex = "playlist_index"
        case albumArtist = "album_artist"
        case trackNumber = "track_number"
        case totalTracks = "total_tracks"
        case discNumber = "disc_number"
        case totalDiscs = "total_discs"
        case durationSeconds = "duration_seconds"
        case coverUrl = "cover_url"
        case isAvailable = "is_available"
        case onMac = "on_mac"
        case onIpod = "on_ipod"
        case hasCustomMetadata = "has_custom_metadata"
        case metadataOverrides = "metadata_overrides"
        case originalMetadata = "original_metadata"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        videoId = try c.decodeIfPresent(String.self, forKey: .videoId)
        playlistIndex = try c.decodeIfPresent(Int.self, forKey: .playlistIndex)
        title = (try c.decodeIfPresent(String.self, forKey: .title)) ?? "Untitled"
        artist = (try c.decodeIfPresent(String.self, forKey: .artist)) ?? "Unknown Artist"
        albumArtist = try c.decodeIfPresent(String.self, forKey: .albumArtist)
        album = try c.decodeIfPresent(String.self, forKey: .album)
        trackNumber = try c.decodeIfPresent(Int.self, forKey: .trackNumber)
        totalTracks = try c.decodeIfPresent(Int.self, forKey: .totalTracks)
        discNumber = try c.decodeIfPresent(Int.self, forKey: .discNumber)
        totalDiscs = try c.decodeIfPresent(Int.self, forKey: .totalDiscs)
        if let yrStr = try? c.decodeIfPresent(String.self, forKey: .year) {
            year = yrStr
        } else if let yrInt = try? c.decodeIfPresent(Int.self, forKey: .year) {
            year = String(yrInt)
        } else {
            year = nil
        }
        durationSeconds = try c.decodeIfPresent(Int.self, forKey: .durationSeconds)
        coverUrl = try c.decodeIfPresent(String.self, forKey: .coverUrl)
        isAvailable = (try c.decodeIfPresent(Bool.self, forKey: .isAvailable)) ?? true
        onMac = (try c.decodeIfPresent(Bool.self, forKey: .onMac)) ?? false
        onIpod = (try c.decodeIfPresent(Bool.self, forKey: .onIpod)) ?? false
        hasCustomMetadata = try c.decodeIfPresent(Bool.self, forKey: .hasCustomMetadata)
        metadataOverrides = try c.decodeIfPresent(TrackMetadataOverrides.self, forKey: .metadataOverrides)
        originalMetadata = try c.decodeIfPresent(OriginalTrackMetadata.self, forKey: .originalMetadata)
    }
}

struct TrackMetadataOverrides: Codable, Equatable {
    var title: String?
    var artist: String?
    var albumArtist: String?
    var album: String?
    var trackNumber: Int?
    var totalTracks: Int?
    var discNumber: Int?
    var totalDiscs: Int?
    var year: String?
    var coverUrl: String?

    enum CodingKeys: String, CodingKey {
        case title, artist, album, year
        case albumArtist = "album_artist"
        case trackNumber = "track_number"
        case totalTracks = "total_tracks"
        case discNumber = "disc_number"
        case totalDiscs = "total_discs"
        case coverUrl = "cover_url"
    }
}

struct OriginalTrackMetadata: Decodable, Equatable {
    let title: String?
    let artist: String?
    let albumArtist: String?
    let album: String?
    let trackNumber: Int?
    let totalTracks: Int?
    let discNumber: Int?
    let totalDiscs: Int?
    let year: String?
    let coverUrl: String?

    enum CodingKeys: String, CodingKey {
        case title, artist, album, year
        case albumArtist = "album_artist"
        case trackNumber = "track_number"
        case totalTracks = "total_tracks"
        case discNumber = "disc_number"
        case totalDiscs = "total_discs"
        case coverUrl = "cover_url"
    }
}

struct JobPlaylistRef: Decodable, Equatable {
    let id: String?
    let title: String?
}

struct JobItem: Decodable, Identifiable, Equatable {
    var id: String { "\(itemId ?? 0)-\(videoId)" }
    let itemId: Int?
    let videoId: String
    let playlistId: String?
    let playlistTitle: String?
    let title: String
    let artist: String
    let album: String?
    let coverUrl: String?
    var state: String
    var progress: Double
    var errorMessage: String?

    enum CodingKeys: String, CodingKey {
        case title, artist, album, state, progress
        case itemId = "item_id"
        case videoId = "video_id"
        case playlistId = "playlist_id"
        case playlistTitle = "playlist_title"
        case coverUrl = "cover_url"
        case errorMessage = "error_message"
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        itemId = try c.decodeIfPresent(Int.self, forKey: .itemId)
        videoId = (try c.decodeIfPresent(String.self, forKey: .videoId)) ?? ""
        playlistId = try c.decodeIfPresent(String.self, forKey: .playlistId)
        playlistTitle = try c.decodeIfPresent(String.self, forKey: .playlistTitle)
        title = (try c.decodeIfPresent(String.self, forKey: .title)) ?? "Untitled"
        artist = (try c.decodeIfPresent(String.self, forKey: .artist)) ?? "Unknown Artist"
        album = try c.decodeIfPresent(String.self, forKey: .album)
        coverUrl = try c.decodeIfPresent(String.self, forKey: .coverUrl)
        state = (try c.decodeIfPresent(String.self, forKey: .state)) ?? "queued"
        progress = (try c.decodeIfPresent(Double.self, forKey: .progress)) ?? 0
        errorMessage = try c.decodeIfPresent(String.self, forKey: .errorMessage)
    }
}

struct JobSnapshot: Decodable, Equatable {
    let jobId: String
    let mode: String
    let audioFormat: String?
    let storageMode: String?
    var status: String
    let totalItems: Int
    var completedItems: Int
    var failedItems: Int
    let playlists: [JobPlaylistRef]?
    var items: [JobItem]

    enum CodingKeys: String, CodingKey {
        case mode, status, playlists, items
        case jobId = "job_id"
        case audioFormat = "audio_format"
        case storageMode = "storage_mode"
        case totalItems = "total_items"
        case completedItems = "completed_items"
        case failedItems = "failed_items"
    }
}

struct TrackLiveState: Equatable {
    var state: String
    var progress: Double
    var error: String?
}

struct ToastItem: Identifiable, Equatable {
    let id = UUID()
    let message: String
    let kind: ToastKind

    enum ToastKind {
        case info, success, error
    }
}

enum Formatters {
    static func bytes(_ bytes: Int64?) -> String {
        guard let b = bytes else { return "" }
        let gb = Double(b) / (1024 * 1024 * 1024)
        if gb >= 1 { return String(format: "%.1f GB", gb) }
        let mb = Double(b) / (1024 * 1024)
        return String(format: "%.0f MB", mb)
    }

    static func duration(_ seconds: Int?) -> String {
        guard let s = seconds, s > 0 else { return "—" }
        let m = s / 60
        let rem = s % 60
        return String(format: "%d:%02d", m, rem)
    }

    static func durationDouble(_ seconds: Double) -> String {
        guard seconds.isFinite && seconds > 0 else { return "0:00" }
        let total = Int(seconds.rounded(.down))
        return String(format: "%d:%02d", total / 60, total % 60)
    }

    static func resolvedCoverURL(_ raw: String?, baseURL: URL) -> URL? {
        guard let raw = raw?.trimmingCharacters(in: .whitespacesAndNewlines), !raw.isEmpty else {
            return nil
        }
        if raw.hasPrefix("/") {
            return URL(string: raw, relativeTo: baseURL)?.absoluteURL
        }
        return URL(string: raw)
    }
}

struct IpodInspectResponse: Decodable {
    let connected: Bool
    let activeJobId: String?
    let activeJobStatus: String?
    let activeJobCompleted: Int?
    let activeJobTotal: Int?
    let syncTarget: String?
    let deviceLabel: String?
    let sysinfoPresent: Bool?
    let sysinfoText: String?
    let ipodControlMusicFiles: Int?
    let rockboxMusicFiles: Int?
    let itunesDbSizeBytes: Int64?
    let itunesDbTracks: Int?
    let artworkDbSizeBytes: Int64?
    let ithmbFiles: [IthmbInfo]?
    let itunesDbPlaylists: [InspectPlaylistInfo]?

    enum CodingKeys: String, CodingKey {
        case connected
        case activeJobId = "active_job_id"
        case activeJobStatus = "active_job_status"
        case activeJobCompleted = "active_job_completed"
        case activeJobTotal = "active_job_total"
        case syncTarget = "sync_target"
        case deviceLabel = "device_label"
        case sysinfoPresent = "sysinfo_present"
        case sysinfoText = "sysinfo_text"
        case ipodControlMusicFiles = "ipod_control_music_files"
        case rockboxMusicFiles = "rockbox_music_files"
        case itunesDbSizeBytes = "itunes_db_size_bytes"
        case itunesDbTracks = "itunes_db_tracks"
        case artworkDbSizeBytes = "artwork_db_size_bytes"
        case ithmbFiles = "ithmb_files"
        case itunesDbPlaylists = "itunes_db_playlists"
    }

    struct IthmbInfo: Decodable, Identifiable {
        var id: String { name }
        let name: String
        let sizeBytes: Int64
        enum CodingKeys: String, CodingKey {
            case name
            case sizeBytes = "size_bytes"
        }
    }

    struct InspectPlaylistInfo: Decodable, Identifiable {
        var id: String { name }
        let name: String
        let tracks: Int
    }
}
