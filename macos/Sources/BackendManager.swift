import Foundation

@MainActor
final class BackendManager {
    static let defaultPort = 8765
    let baseURL: URL

    private var childProcess: Process?
    private var ownsProcess = false

    init() {
        self.baseURL = URL(string: "http://127.0.0.1:\(Self.defaultPort)")!
    }

    var projectDirectory: URL {
        if let configured = Bundle.main.object(forInfoDictionaryKey: "DewTubeProjectDir") as? String,
           !configured.isEmpty {
            return URL(fileURLWithPath: configured)
        }
        // Fallback: if DewTube.app lives inside the project folder or run from repo root
        let parent = Bundle.main.bundleURL.deletingLastPathComponent()
        if FileManager.default.fileExists(atPath: parent.appendingPathComponent("dewtube/main.py").path) {
            return parent
        }
        return URL(fileURLWithPath: FileManager.default.currentDirectoryPath)
    }

    func ensureRunning() async -> Bool {
        if await isHealthy() {
            ownsProcess = false
            return true
        }

        let root = projectDirectory
        let uvicorn = root.appendingPathComponent(".venv/bin/uvicorn")
        guard FileManager.default.isExecutableFile(atPath: uvicorn.path) else {
            return false
        }

        let proc = Process()
        proc.executableURL = uvicorn
        proc.arguments = [
            "dewtube.main:app",
            "--host", "127.0.0.1",
            "--port", "\(Self.defaultPort)",
            "--app-dir", root.path,
            "--log-level", "warning",
        ]
        proc.currentDirectoryURL = root

        var env = ProcessInfo.processInfo.environment
        let existingPath = env["PATH"] ?? "/usr/bin:/bin:/usr/sbin:/sbin"
        if !existingPath.contains("/opt/homebrew/bin") {
            env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:\(existingPath)"
        }
        proc.environment = env

        let logURL = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".dewtube/backend.log")
        try? FileManager.default.createDirectory(
            at: logURL.deletingLastPathComponent(),
            withIntermediateDirectories: true
        )
        if !FileManager.default.fileExists(atPath: logURL.path) {
            FileManager.default.createFile(atPath: logURL.path, contents: nil)
        }
        if let fh = try? FileHandle(forWritingTo: logURL) {
            _ = try? fh.seekToEnd()
            proc.standardOutput = fh
            proc.standardError = fh
        }

        do {
            try proc.run()
            childProcess = proc
            ownsProcess = true
        } catch {
            return false
        }

        for _ in 0..<45 {
            if await isHealthy() {
                return true
            }
            if !proc.isRunning {
                return false
            }
            try? await Task.sleep(for: .milliseconds(150))
        }
        return false
    }

    func stopIfOwned() {
        guard ownsProcess, let proc = childProcess, proc.isRunning else { return }
        proc.terminate()
        childProcess = nil
        ownsProcess = false
    }

    func isHealthy() async -> Bool {
        let url = baseURL.appendingPathComponent("api/status")
        var req = URLRequest(url: url, timeoutInterval: 1.5)
        req.httpMethod = "GET"
        do {
            let (_, resp) = try await URLSession.shared.data(for: req)
            return (resp as? HTTPURLResponse)?.statusCode == 200
        } catch {
            return false
        }
    }
}
