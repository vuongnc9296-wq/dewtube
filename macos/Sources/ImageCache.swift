import AppKit
import SwiftUI

@MainActor
final class ImageCache {
    static let shared = ImageCache()
    private let cache = NSCache<NSURL, NSImage>()
    private var inFlight: [NSURL: Task<NSImage?, Never>] = [:]

    private init() {
        cache.countLimit = 400
        cache.totalCostLimit = 64 * 1024 * 1024 // 64 MB cap so app stays ultra-light
    }

    func cached(for url: URL) -> NSImage? {
        cache.object(forKey: url as NSURL)
    }

    func load(url: URL) async -> NSImage? {
        let key = url as NSURL
        if let hit = cache.object(forKey: key) {
            return hit
        }
        if let task = inFlight[key] {
            return await task.value
        }

        let task = Task<NSImage?, Never> {
            do {
                let (data, _) = try await URLSession.shared.data(from: url)
                guard let img = NSImage(data: data) else { return nil }
                let cost = data.count
                cache.setObject(img, forKey: key, cost: cost)
                return img
            } catch {
                return nil
            }
        }
        inFlight[key] = task
        let img = await task.value
        inFlight[key] = nil
        return img
    }
}

struct CachedCoverImage: View {
    let url: URL?
    var cornerRadius: CGFloat = 8
    var size: CGFloat? = nil
    var contentMode: ContentMode = .fill

    @State private var image: NSImage?

    var body: some View {
        Group {
            if let image {
                Image(nsImage: image)
                    .resizable()
                    .aspectRatio(contentMode: contentMode)
            } else {
                ZStack {
                    Color.primary.opacity(0.08)
                    Image(systemName: "music.note")
                        .font(.system(size: max(12, (size ?? 36) * 0.34), weight: .medium))
                        .foregroundStyle(.secondary)
                }
            }
        }
        .frame(width: size, height: size)
        .clipShape(RoundedRectangle(cornerRadius: cornerRadius, style: .continuous))
        .task(id: url) {
            guard let url else {
                image = nil
                return
            }
            if let hit = ImageCache.shared.cached(for: url) {
                image = hit
                return
            }
            image = await ImageCache.shared.load(url: url)
        }
    }
}
