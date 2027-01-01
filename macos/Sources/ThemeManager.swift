import SwiftUI

enum DewTubeTheme: String, CaseIterable, Identifiable {
    case obsidian
    case midnight
    case daylight

    var id: String { rawValue }

    var displayName: String {
        switch self {
        case .obsidian: return "Obsidian"
        case .midnight: return "Midnight"
        case .daylight: return "Daylight"
        }
    }

    var subtitle: String {
        switch self {
        case .obsidian: return "Deep Aeri-style dark glass with vivid cover glow"
        case .midnight: return "Rich sapphire dark glass with indigo aura"
        case .daylight: return "Crisp Apple light glass with tinted contrast"
        }
    }

    var colorScheme: ColorScheme {
        switch self {
        case .obsidian, .midnight: return .dark
        case .daylight: return .light
        }
    }

    var baseColor: Color {
        switch self {
        case .obsidian: return Color(red: 0.055, green: 0.062, blue: 0.070)
        case .midnight: return Color(red: 0.042, green: 0.058, blue: 0.115)
        case .daylight: return Color(red: 0.945, green: 0.948, blue: 0.960)
        }
    }

    var accentGlowA: Color {
        switch self {
        case .obsidian: return Color(red: 0.12, green: 0.36, blue: 0.28).opacity(0.42)
        case .midnight: return Color(red: 0.22, green: 0.24, blue: 0.72).opacity(0.45)
        case .daylight: return Color(red: 0.96, green: 0.42, blue: 0.50).opacity(0.24)
        }
    }

    var accentGlowB: Color {
        switch self {
        case .obsidian: return Color(red: 0.95, green: 0.20, blue: 0.34).opacity(0.28)
        case .midnight: return Color(red: 0.52, green: 0.24, blue: 0.74).opacity(0.32)
        case .daylight: return Color(red: 0.32, green: 0.58, blue: 0.96).opacity(0.22)
        }
    }

    var coverOpacity: Double {
        switch self {
        case .obsidian: return 0.54
        case .midnight: return 0.50
        case .daylight: return 0.36
        }
    }

    var coverSaturation: Double {
        switch self {
        case .obsidian: return 1.75
        case .midnight: return 1.65
        case .daylight: return 1.55
        }
    }

    var coverBrightness: Double {
        switch self {
        case .obsidian: return -0.10
        case .midnight: return -0.14
        case .daylight: return 0.02
        }
    }

    var vignetteTopOpacity: Double {
        switch self {
        case .obsidian: return 0.28
        case .midnight: return 0.30
        case .daylight: return 0.18
        }
    }

    var vignetteBottomOpacity: Double {
        switch self {
        case .obsidian: return 0.62
        case .midnight: return 0.66
        case .daylight: return 0.34
        }
    }

    var rowHoverFill: Color {
        switch self {
        case .obsidian, .midnight: return Color.white.opacity(0.065)
        case .daylight: return Color.black.opacity(0.055)
        }
    }

    var spotlightCore: Color {
        switch self {
        case .obsidian, .midnight: return Color.white.opacity(0.18)
        case .daylight: return Color.white.opacity(0.65)
        }
    }

    var spotlightMid: Color {
        switch self {
        case .obsidian, .midnight: return Color.white.opacity(0.055)
        case .daylight: return Color.white.opacity(0.22)
        }
    }

    var swatchColors: [Color] {
        switch self {
        case .obsidian:
            return [Color(red: 0.06, green: 0.07, blue: 0.08), Color(red: 0.15, green: 0.42, blue: 0.32), Color(red: 0.95, green: 0.22, blue: 0.36)]
        case .midnight:
            return [Color(red: 0.05, green: 0.07, blue: 0.14), Color(red: 0.26, green: 0.28, blue: 0.78), Color(red: 0.58, green: 0.28, blue: 0.80)]
        case .daylight:
            return [Color(red: 0.95, green: 0.95, blue: 0.97), Color(red: 0.98, green: 0.55, blue: 0.62), Color(red: 0.44, green: 0.68, blue: 0.98)]
        }
    }
}

struct DewTubeBackdropView: View {
    let theme: DewTubeTheme
    let coverURL: URL?

    var body: some View {
        GeometryReader { proxy in
            ZStack {
                theme.baseColor

                // Rich theme ambient gradient blobs
                RadialGradient(
                    colors: [theme.accentGlowA, .clear],
                    center: .topLeading,
                    startRadius: 20,
                    endRadius: max(proxy.size.width, proxy.size.height) * 0.72
                )
                RadialGradient(
                    colors: [theme.accentGlowB, .clear],
                    center: .bottomTrailing,
                    startRadius: 20,
                    endRadius: max(proxy.size.width, proxy.size.height) * 0.68
                )

                // Vivid album-art color bleed (never milky/washed out)
                if let coverURL {
                    CachedCoverImage(url: coverURL, cornerRadius: 0)
                        .frame(width: proxy.size.width, height: proxy.size.height)
                        .clipped()
                        .saturation(theme.coverSaturation)
                        .brightness(theme.coverBrightness)
                        .contrast(1.12)
                        .blur(radius: 78)
                        .opacity(theme.coverOpacity)
                        .animation(.easeInOut(duration: 0.55), value: coverURL)
                }

                // Contrast vignette so typography stays razor-sharp
                LinearGradient(
                    colors: [
                        theme.baseColor.opacity(theme.vignetteTopOpacity),
                        theme.baseColor.opacity(theme.vignetteBottomOpacity),
                    ],
                    startPoint: .top,
                    endPoint: .bottom
                )
            }
            .frame(width: proxy.size.width, height: proxy.size.height)
            .clipped()
        }
        .ignoresSafeArea()
        .allowsHitTesting(false)
    }
}

struct CursorSpotlightBackground: View {
    let isHovered: Bool
    let isSelected: Bool
    let cursorLocation: CGPoint
    let theme: DewTubeTheme
    var cornerRadius: CGFloat = 10
    var spotRadius: CGFloat = 190

    var body: some View {
        ZStack {
            RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
                .fill(baseFill)

            if isHovered {
                GeometryReader { geo in
                    let w = max(1, geo.size.width)
                    let h = max(1, geo.size.height)
                    let center = UnitPoint(
                        x: max(0, min(1, cursorLocation.x / w)),
                        y: max(0, min(1, cursorLocation.y / h))
                    )
                    RadialGradient(
                        stops: [
                            .init(color: theme.spotlightCore, location: 0.0),
                            .init(color: theme.spotlightMid, location: 0.48),
                            .init(color: .clear, location: 1.0),
                        ],
                        center: center,
                        startRadius: 0,
                        endRadius: spotRadius
                    )
                }
                .clipShape(RoundedRectangle(cornerRadius: cornerRadius, style: .continuous))
            }
        }
        .allowsHitTesting(false)
    }

    private var baseFill: Color {
        if isSelected {
            return Color.accentColor.opacity(isHovered ? 0.22 : 0.14)
        }
        if isHovered {
            return theme.rowHoverFill
        }
        return .clear
    }
}
