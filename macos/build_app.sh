#!/usr/bin/env zsh
set -euo pipefail

SCRIPT_DIR="${0:A:h}"
PROJECT_ROOT="${SCRIPT_DIR:h}"
APP_BUNDLE="${PROJECT_ROOT}/DewTube.app"
CONTENTS_DIR="${APP_BUNDLE}/Contents"
MACOS_DIR="${CONTENTS_DIR}/MacOS"
RESOURCES_DIR="${CONTENTS_DIR}/Resources"
BUILD_TMP="${SCRIPT_DIR}/.build_tmp"

export DEVELOPER_DIR="/Library/Developer/CommandLineTools"
export CLANG_MODULE_CACHE_PATH="/tmp/dewtube_clang_module_cache"
mkdir -p "${CLANG_MODULE_CACHE_PATH}"

echo "▸ Preparing bundle directories..."
rm -rf "${BUILD_TMP}" "${APP_BUNDLE}"
mkdir -p "${BUILD_TMP}/AppIcon.iconset" "${MACOS_DIR}" "${RESOURCES_DIR}"

echo "▸ Rendering native DewTube AppIcon.icns..."
cat > "${BUILD_TMP}/make_icon.swift" <<'EOF'
import AppKit

let outDir = CommandLine.arguments[1]
let sizes: [(String, Int)] = [
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
]

for (name, px) in sizes {
    let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: px,
        pixelsHigh: px,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    )!
    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let ctx = NSGraphicsContext.current!.cgContext
    let s = CGFloat(px)
    let inset = s * 0.08
    let rect = CGRect(x: inset, y: inset, width: s - inset * 2, height: s - inset * 2)
    let radius = rect.width * 0.225
    let squircle = CGPath(roundedRect: rect, cornerWidth: radius, cornerHeight: radius, transform: nil)

    // Subtle dark glass background
    ctx.saveGState()
    ctx.addPath(squircle)
    ctx.clip()
    let bgGrad = CGGradient(
        colorsSpace: CGColorSpaceCreateDeviceRGB(),
        colors: [
            CGColor(red: 0.14, green: 0.14, blue: 0.17, alpha: 1.0),
            CGColor(red: 0.07, green: 0.07, blue: 0.09, alpha: 1.0),
        ] as CFArray,
        locations: [0, 1]
    )!
    ctx.drawLinearGradient(bgGrad, start: CGPoint(x: 0, y: s), end: CGPoint(x: 0, y: 0), options: [])

    // Subtle top specular glow
    let glow = CGGradient(
        colorsSpace: CGColorSpaceCreateDeviceRGB(),
        colors: [
            CGColor(red: 1.0, green: 0.24, blue: 0.36, alpha: 0.34),
            CGColor(red: 1.0, green: 0.24, blue: 0.36, alpha: 0.0),
        ] as CFArray,
        locations: [0, 1]
    )!
    ctx.drawRadialGradient(
        glow,
        startCenter: CGPoint(x: s * 0.5, y: s * 0.85),
        startRadius: 0,
        endCenter: CGPoint(x: s * 0.5, y: s * 0.85),
        endRadius: s * 0.55,
        options: []
    )
    ctx.restoreGState()

    // Rim stroke
    ctx.addPath(squircle)
    ctx.setStrokeColor(CGColor(red: 1, green: 1, blue: 1, alpha: 0.18))
    ctx.setLineWidth(max(1, s * 0.015))
    ctx.strokePath()

    // Click-wheel red gradient ring
    let wheelCenter = CGPoint(x: s * 0.5, y: s * 0.5)
    let outerR = s * 0.28
    let innerR = s * 0.105

    ctx.saveGState()
    let ringPath = CGMutablePath()
    ringPath.addArc(center: wheelCenter, radius: outerR, startAngle: 0, endAngle: .pi * 2, clockwise: false)
    ctx.addPath(ringPath)
    ctx.clip()
    let ringGrad = CGGradient(
        colorsSpace: CGColorSpaceCreateDeviceRGB(),
        colors: [
            CGColor(red: 1.0, green: 0.37, blue: 0.46, alpha: 1.0),
            CGColor(red: 0.92, green: 0.12, blue: 0.26, alpha: 1.0),
        ] as CFArray,
        locations: [0, 1]
    )!
    ctx.drawLinearGradient(
        ringGrad,
        start: CGPoint(x: wheelCenter.x, y: wheelCenter.y + outerR),
        end: CGPoint(x: wheelCenter.x, y: wheelCenter.y - outerR),
        options: []
    )
    ctx.restoreGState()

    // Inner dark center button
    ctx.setFillColor(CGColor(red: 0.10, green: 0.10, blue: 0.12, alpha: 1.0))
    ctx.addArc(center: wheelCenter, radius: innerR, startAngle: 0, endAngle: .pi * 2, clockwise: false)
    ctx.fillPath()

    // Small center highlight dot
    ctx.setFillColor(CGColor(red: 1.0, green: 1.0, blue: 1.0, alpha: 0.88))
    ctx.addArc(center: wheelCenter, radius: innerR * 0.36, startAngle: 0, endAngle: .pi * 2, clockwise: false)
    ctx.fillPath()

    NSGraphicsContext.restoreGraphicsState()
    let png = rep.representation(using: .png, properties: [:])!
    try png.write(to: URL(fileURLWithPath: "\(outDir)/\(name)"))
}
EOF

/usr/bin/swift "${BUILD_TMP}/make_icon.swift" "${BUILD_TMP}/AppIcon.iconset"
"${PROJECT_ROOT}/.venv/bin/python" - "${BUILD_TMP}/AppIcon.iconset/icon_512x512@2x.png" "${RESOURCES_DIR}/AppIcon.icns" <<'PYEOF'
import sys
from PIL import Image
img = Image.open(sys.argv[1]).convert("RGBA")
img.save(sys.argv[2], format="ICNS")
PYEOF

echo "▸ Compiling native SwiftUI Liquid Glass binary (arm64-apple-macosx26.0)..."
SWIFT_FILES=("${SCRIPT_DIR}"/Sources/**/*.swift(N))
/usr/bin/swiftc \
    -O \
    -parse-as-library \
    -sdk /Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk \
    -target arm64-apple-macosx26.0 \
    -module-cache-path "${CLANG_MODULE_CACHE_PATH}" \
    -framework SwiftUI \
    -framework AppKit \
    -framework AVFoundation \
    -framework CoreMedia \
    -framework UniformTypeIdentifiers \
    "${SWIFT_FILES[@]}" \
    -o "${MACOS_DIR}/DewTube"

echo "▸ Writing Info.plist..."
cat > "${CONTENTS_DIR}/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>DewTube</string>
    <key>CFBundleDisplayName</key>
    <string>DewTube</string>
    <key>CFBundleIdentifier</key>
    <string>local.dewtube.mac</string>
    <key>CFBundleVersion</key>
    <string>1.0.0</string>
    <key>CFBundleShortVersionString</key>
    <string>1.0.0</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleExecutable</key>
    <string>DewTube</string>
    <key>CFBundleIconFile</key>
    <string>AppIcon</string>
    <key>LSMinimumSystemVersion</key>
    <string>26.0</string>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>NSRemovableVolumesUsageDescription</key>
    <string>DewTube needs access to removable volumes to sync your music and playlists onto your Rockbox iPod.</string>
    <key>DewTubeProjectDir</key>
    <string>${PROJECT_ROOT}</string>
    <key>NSAppTransportSecurity</key>
    <dict>
        <key>NSAllowsLocalNetworking</key>
        <true/>
    </dict>
</dict>
</plist>
EOF

echo "▸ Ad-hoc code signing DewTube.app..."
/usr/bin/codesign --force --deep --sign - "${APP_BUNDLE}"

rm -rf "${BUILD_TMP}"
ls -lh "${MACOS_DIR}/DewTube"
du -sh "${APP_BUNDLE}"
echo "✓ Built ${APP_BUNDLE}"
