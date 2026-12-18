import SwiftUI

/// Where the monitor is and the token it asks for.
struct ConnectionView: View {
    @EnvironmentObject private var store: Store
    @Environment(\.dismiss) private var dismiss
    @State private var address = ""
    @State private var token = ""
    @State private var testing = false
    @State private var outcome: Outcome?

    private struct Outcome {
        let ok: Bool
        let text: String
    }

    private var url: URL? { MonitorClient.url(from: address) }

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("Address, e.g. 100.64.0.7:8766", text: $address)
                        .plainEntry(url: true)
                    SecureField("Access token", text: $token)
                        .plainEntry()
                        .notAPassword()
                } header: {
                    Text("Monitor")
                } footer: {
                    Text("On the Mac, start the monitor with  python3 server.py --listen ADDRESS  where ADDRESS is the Mac's Tailscale address (or 0.0.0.0 for the local network). It prints the address and token to enter here.")
                }

                Section {
                    Button(testing ? "Testing…" : "Test connection") { test() }
                        .disabled(testing || url == nil)
                    if let outcome {
                        Label(outcome.text, systemImage: outcome.ok ? "checkmark.circle.fill" : "xmark.octagon.fill")
                            .foregroundStyle(outcome.ok ? Theme.good : Theme.critical)
                            .font(.subheadline)
                    }
                } footer: {
                    Text("The app can look, retry a server and read a cluster's cards. Adding and removing servers stays on the Mac.")
                }

                if store.isConfigured {
                    Section {
                        Button("Forget this monitor", role: .destructive) {
                            store.connect(address: "", token: "")
                            dismiss()
                        }
                    }
                }
            }
            .navigationTitle("Connection")
            .inlineTitle()
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Save") {
                        store.connect(address: address, token: token)
                        dismiss()
                    }
                    .disabled(url == nil)
                }
            }
            .onAppear {
                address = store.address
                token = store.token
            }
        }
    }

    private func test() {
        guard let url else { return }
        let client = MonitorClient(base: url, token: token.trimmingCharacters(in: .whitespacesAndNewlines))
        testing = true
        outcome = nil
        Task {
            do {
                let state = try await client.state()
                outcome = Outcome(ok: true, text: "Connected: watching \(Fmt.count(state.servers.count, "server")).")
            } catch {
                outcome = Outcome(ok: false, text: error.localizedDescription)
            }
            testing = false
        }
    }
}
