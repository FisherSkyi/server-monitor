import SwiftUI

/// What is wrong between the app and the monitor, shown on every page that shows its data:
/// the monitor stopped answering (so the numbers below are old), or a retry or card
/// reading could not be asked for.
struct MonitorNotices: View {
    @EnvironmentObject private var store: Store

    var body: some View {
        if let failure = store.failure {
            Notice(text: "Can't reach the monitor: \(failure)",
                   detail: store.updated.map { "Showing what it said at \(Fmt.clock($0.timeIntervalSince1970))." } ?? "",
                   level: .warning)
        }
        if let failure = store.actionFailure {
            Notice(text: failure, level: .warning)
        }
    }
}
