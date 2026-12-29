import Foundation

// The inherited self-updater is intentionally absent. Its old implementation
// fetched upstream Cortex and replaced the running application. This fork does
// not publish or self-update a macOS app; Git history retains the old source.
enum DesktopBuild {
    static var version: String {
        Bundle.main.infoDictionary?["CFBundleShortVersionString"] as? String ?? "0"
    }
}
