import Foundation

struct APIError: LocalizedError {
    let statusCode: Int
    let message: String
    var errorDescription: String? { message }
}

final class APIClient: Sendable {
    let baseURL: URL
    private let session: URLSession

    init(baseURL: URL) {
        self.baseURL = baseURL
        let cfg = URLSessionConfiguration.default
        cfg.timeoutIntervalForRequest = 30
        cfg.timeoutIntervalForResource = 120
        self.session = URLSession(configuration: cfg)
    }

    private func request<T: Decodable>(
        _ path: String,
        method: String = "GET",
        queryItems: [URLQueryItem]? = nil,
        body: [String: Any?]? = nil
    ) async throws -> T {
        var components = URLComponents(url: baseURL.appendingPathComponent(path), resolvingAgainstBaseURL: false)!
        components.queryItems = queryItems
        guard let url = components.url else {
            throw APIError(statusCode: 0, message: "Invalid URL: \(path)")
        }

        var req = URLRequest(url: url)
        req.httpMethod = method
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            let cleaned = body.mapValues { $0 ?? NSNull() }
            req.httpBody = try JSONSerialization.data(withJSONObject: cleaned)
        }

        let (data, resp) = try await session.data(for: req)
        let status = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else {
            var detail = "Request failed (\(status))"
            if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
               let msg = obj["detail"] as? String {
                detail = msg
            }
            throw APIError(statusCode: status, message: detail)
        }
        return try JSONDecoder().decode(T.self, from: data)
    }

    private func requestRaw(
        _ path: String,
        method: String = "POST",
        body: [String: Any?]? = nil
    ) async throws -> [String: Any] {
        var req = URLRequest(url: baseURL.appendingPathComponent(path))
        req.httpMethod = method
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        if let body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            let cleaned = body.mapValues { $0 ?? NSNull() }
            req.httpBody = try JSONSerialization.data(withJSONObject: cleaned)
        }
        let (data, resp) = try await session.data(for: req)
        let status = (resp as? HTTPURLResponse)?.statusCode ?? 0
        let obj = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
        guard (200..<300).contains(status) else {
            let detail = (obj["detail"] as? String) ?? "Request failed (\(status))"
            throw APIError(statusCode: status, message: detail)
        }
        return obj
    }

    func fetchStatus() async throws -> StatusResponse {
        try await request("api/status")
    }

    func listBrowsers() async throws -> [BrowserInfo] {
        struct Wrap: Decodable { let browsers: [BrowserInfo] }
        let res: Wrap = try await request("api/auth/browsers")
        return res.browsers
    }

    func connectFromBrowser(_ browserId: String) async throws -> [String: Any] {
        try await requestRaw(
            "api/auth/browser",
            method: "POST",
            body: ["browser": browserId, "verify_remote": true]
        )
    }

    func connectWithHeaders(_ rawHeaders: String) async throws -> [String: Any] {
        try await requestRaw(
            "api/auth/headers",
            method: "POST",
            body: ["headers_raw": rawHeaders, "verify_remote": true]
        )
    }

    func listAccounts() async throws -> [AccountInfo] {
        struct Wrap: Decodable { let accounts: [AccountInfo] }
        let res: Wrap = try await request("api/auth/accounts")
        return res.accounts
    }

    func switchAccount(authuser: String) async throws -> [String: Any] {
        try await requestRaw(
            "api/auth/account",
            method: "POST",
            body: ["authuser": authuser]
        )
    }

    func disconnectAuth() async throws {
        _ = try await requestRaw("api/auth", method: "DELETE")
    }

    func listPlaylists() async throws -> [PlaylistSummary] {
        struct Wrap: Decodable { let playlists: [PlaylistSummary] }
        let res: Wrap = try await request("api/playlists")
        return res.playlists
    }

    func getPlaylistDetail(id: String, enrichAlbums: Bool = false) async throws -> PlaylistDetail {
        let encoded = id.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? id
        return try await request(
            "api/playlists/\(encoded)",
            queryItems: [URLQueryItem(name: "enrich_albums", value: enrichAlbums ? "true" : "false")]
        )
    }

    struct SettingsResponse: Decodable {
        let settings: AppSettings
        let ipod: IpodStatus
    }

    func updateSettings(_ patch: [String: Any?]) async throws -> SettingsResponse {
        var req = URLRequest(url: baseURL.appendingPathComponent("api/settings"))
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.httpBody = try JSONSerialization.data(withJSONObject: patch.mapValues { $0 ?? NSNull() })
        let (data, resp) = try await session.data(for: req)
        let status = (resp as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else {
            let obj = (try? JSONSerialization.jsonObject(with: data) as? [String: Any]) ?? [:]
            throw APIError(statusCode: status, message: (obj["detail"] as? String) ?? "Failed to update settings")
        }
        return try JSONDecoder().decode(SettingsResponse.self, from: data)
    }

    func saveTrackMetadata(videoId: String, patch: [String: Any?]) async throws -> [String: Any] {
        let encoded = videoId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? videoId
        return try await requestRaw("api/tracks/\(encoded)/metadata", method: "PUT", body: patch)
    }

    func resetTrackMetadata(videoId: String) async throws {
        let encoded = videoId.addingPercentEncoding(withAllowedCharacters: .urlPathAllowed) ?? videoId
        _ = try await requestRaw("api/tracks/\(encoded)/metadata", method: "DELETE")
    }

    func uploadArtwork(dataURL: String) async throws -> String {
        let res = try await requestRaw("api/artwork/upload", method: "POST", body: ["data_url": dataURL])
        guard let url = res["cover_url"] as? String else {
            throw APIError(statusCode: 500, message: "Server did not return cover URL")
        }
        return url
    }

    func startJob(
        mode: String,
        playlistIds: [String],
        videoIds: [String]?,
        playlistVideoIds: [String: [String]]? = nil
    ) async throws -> JobSnapshot {
        struct Wrap: Decodable { let job: JobSnapshot }
        var body: [String: Any?] = [
            "mode": mode,
            "playlist_ids": playlistIds,
        ]
        if let videoIds, !videoIds.isEmpty {
            body["video_ids"] = videoIds
        }
        if let playlistVideoIds, !playlistVideoIds.isEmpty {
            body["playlist_video_ids"] = playlistVideoIds
        }
        let res: Wrap = try await request("api/jobs/start", method: "POST", body: body)
        return res.job
    }

    func cancelJob() async throws {
        _ = try await requestRaw("api/jobs/cancel", method: "POST")
    }

    func getJob(jobId: String) async throws -> JobSnapshot {
        struct Wrap: Decodable { let job: JobSnapshot }
        let res: Wrap = try await request("api/jobs/\(jobId)")
        return res.job
    }

    func ejectIpod() async throws -> String {
        let res = try await requestRaw("api/ipod/eject", method: "POST")
        return (res["message"] as? String) ?? "Rockbox iPod safely ejected."
    }

    func inspectIpod() async throws -> IpodInspectResponse {
        try await request("api/ipod/inspect")
    }

    func streamEvents(onEvent: @escaping @Sendable (String, [String: Any]) -> Void) async {
        let url = baseURL.appendingPathComponent("api/events")
        let sseConfig = URLSessionConfiguration.default
        sseConfig.timeoutIntervalForRequest = 3600
        sseConfig.timeoutIntervalForResource = 0
        let sseSession = URLSession(configuration: sseConfig)

        while !Task.isCancelled {
            do {
                var req = URLRequest(url: url)
                req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
                let (bytes, resp) = try await sseSession.bytes(for: req)
                guard (resp as? HTTPURLResponse)?.statusCode == 200 else {
                    try? await Task.sleep(for: .seconds(2))
                    continue
                }

                var currentEvent = "message"
                var currentData = ""

                for try await line in bytes.lines {
                    if Task.isCancelled { break }
                    if line.isEmpty {
                        if !currentData.isEmpty {
                            if let data = currentData.data(using: .utf8),
                               let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any] {
                                onEvent(currentEvent, json)
                            }
                            currentEvent = "message"
                            currentData = ""
                        }
                    } else if line.hasPrefix("event:") {
                        currentEvent = line.dropFirst(6).trimmingCharacters(in: .whitespaces)
                    } else if line.hasPrefix("data:") {
                        let chunk = line.dropFirst(5).trimmingCharacters(in: .whitespaces)
                        currentData = currentData.isEmpty ? chunk : "\(currentData)\n\(chunk)"
                    }
                }
            } catch {
                if Task.isCancelled { break }
                try? await Task.sleep(for: .seconds(2))
            }
        }
        sseSession.invalidateAndCancel()
    }
}
