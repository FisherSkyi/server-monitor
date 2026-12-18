import SwiftUI

/// The list of everything the monitor watches.
struct DashboardView: View {
    @EnvironmentObject private var store: Store
    @State private var showingConnection = false

    var body: some View {
        NavigationStack {
            content
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .background(Theme.plane)
                .navigationTitle("Server Monitor")
                .toolbar {
                    ToolbarItem(placement: .primaryAction) {
                        Button {
                            showingConnection = true
                        } label: {
                            Label("Connection", systemImage: "gearshape")
                        }
                    }
                }
                .navigationDestination(for: String.self) { name in
                    ServerDetailView(name: name)
                }
        }
        .sheet(isPresented: $showingConnection) {
            ConnectionView().environmentObject(store)
        }
        .task { store.start() }
    }

    @ViewBuilder
    private var content: some View {
        if !store.isConfigured {
            ContentUnavailableView {
                Label("Not connected", systemImage: "antenna.radiowaves.left.and.right")
            } description: {
                Text("Start the monitor on your Mac with --listen, then enter the address and token it prints.")
            } actions: {
                Button("Connect") { showingConnection = true }
                    .buttonStyle(.borderedProminent)
            }
        } else if let state = store.state {
            ScrollView {
                LazyVStack(spacing: 12) {
                    MonitorNotices()
                    if state.servers.isEmpty {
                        Text("The monitor is not watching anything yet. Add servers on its dashboard on the Mac.")
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                            .multilineTextAlignment(.center)
                            .padding(.top, 40)
                    }
                    ForEach(state.servers) { server in
                        NavigationLink(value: server.name) {
                            ServerCard(server: server, now: state.now)
                        }
                        .buttonStyle(.plain)
                    }
                }
                .padding(16)
            }
            .refreshable { await store.refresh() }
        } else if let failure = store.failure {
            ContentUnavailableView {
                Label("Can't reach the monitor", systemImage: "wifi.exclamationmark")
            } description: {
                Text(failure)
            } actions: {
                Button("Try again") {
                    Task { await store.refresh() }
                }
                .buttonStyle(.borderedProminent)
                Button("Connection…") { showingConnection = true }
            }
        } else {
            ProgressView("Connecting…")
        }
    }
}
