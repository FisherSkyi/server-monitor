import SwiftUI

@main
struct ServerMonitorApp: App {
    @StateObject private var store = Store()
    @Environment(\.scenePhase) private var phase

    var body: some Scene {
        WindowGroup {
            DashboardView()
                .environmentObject(store)
        }
        .onChange(of: phase) { _, now in
            // Ask only while the app is on screen; iOS would stop the loop in the background anyway.
            if now == .active {
                store.start()
            } else if now == .background {
                store.stop()
            }
        }
    }
}
