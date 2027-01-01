import AppKit
import SwiftUI

final class AppDelegate: NSObject, NSApplicationDelegate {
    var onTerminate: (() -> Void)?

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        true
    }

    func applicationWillTerminate(_ notification: Notification) {
        onTerminate?()
    }
}

@main
struct DewTubeMacApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @State private var store = DewTubeStore()

    var body: some Scene {
        WindowGroup("DewTube") {
            ContentView()
                .environment(store)
                .frame(minWidth: 960, minHeight: 620)
                .task {
                    appDelegate.onTerminate = {
                        store.shutdown()
                    }
                    await store.bootstrap()
                }
        }
        .windowToolbarStyle(.unified)
        .defaultSize(width: 1180, height: 760)
        .commands {
            CommandGroup(replacing: .newItem) {}
            CommandMenu("Playback") {
                Button(store.preview.isPlaying ? "Pause Preview" : "Play Preview") {
                    store.preview.togglePlayPause()
                }
                .keyboardShortcut(.space, modifiers: [])
                .disabled(!store.preview.isVisible)

                Button("Next Track") {
                    store.playAdjacentPreview(offset: 1)
                }
                .keyboardShortcut(.rightArrow, modifiers: .command)
                .disabled(store.filteredTracks.isEmpty)

                Button("Previous Track") {
                    store.playAdjacentPreview(offset: -1)
                }
                .keyboardShortcut(.leftArrow, modifiers: .command)
                .disabled(store.filteredTracks.isEmpty)
            }
            CommandGroup(after: .sidebar) {
                Button("Refresh iPod & Status") {
                    Task { await store.refreshStatus() }
                }
                .keyboardShortcut("r", modifiers: .command)

                Button("iPod Storage Inspector…") {
                    store.showIpodInspectorSheet = true
                }
                .keyboardShortcut("i", modifiers: .command)
            }
        }
    }
}
