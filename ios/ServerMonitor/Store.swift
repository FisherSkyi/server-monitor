import Foundation
import SwiftUI

/// Where the monitor is, what it last said, and the loop that keeps asking.
@MainActor
final class Store: ObservableObject {
    @Published private(set) var address: String
    @Published private(set) var token: String
    @Published private(set) var state: MonitorState?
    /// Why the last refresh failed. `state` keeps the last good answer meanwhile.
    @Published private(set) var failure: String?
    @Published private(set) var updated: Date?
    /// Why the last retry or card reading could not be asked for. The monitor may well be
    /// answering; this is about that one request.
    @Published private(set) var actionFailure: String?
    /// Requests in flight, as "server/action", so their buttons can show it.
    @Published private(set) var busy: Set<String> = []

    /// The dashboard asks every 5 s too; the monitor's own readings are no fresher than that.
    private static let interval: Duration = .seconds(5)
    private var loop: Task<Void, Never>?
    private var generation = 0

    init() {
        address = UserDefaults.standard.string(forKey: "address") ?? ""
        token = Keychain.read("token") ?? ""
    }

    var client: MonitorClient? {
        MonitorClient.url(from: address).map { MonitorClient(base: $0, token: token) }
    }

    var isConfigured: Bool { client != nil }

    /// Point the app at a monitor (or, with an empty address, at none).
    func connect(address: String, token: String) {
        self.address = address.trimmingCharacters(in: .whitespacesAndNewlines)
        self.token = token.trimmingCharacters(in: .whitespacesAndNewlines)
        UserDefaults.standard.set(self.address, forKey: "address")
        Keychain.write(self.token, for: "token")
        generation += 1
        state = nil
        failure = nil
        actionFailure = nil
        updated = nil
        stop()
        start()
    }

    func start() {
        guard loop == nil, isConfigured else { return }
        loop = Task { [weak self] in
            while !Task.isCancelled {
                await self?.refresh()
                try? await Task.sleep(for: Store.interval)
            }
        }
    }

    func stop() {
        loop?.cancel()
        loop = nil
    }

    func refresh() async {
        guard let client else { return }
        let asked = generation
        do {
            let answer = try await client.state()
            guard asked == generation else { return }     // the address changed meanwhile
            state = answer
            failure = nil
            updated = Date()
        } catch is CancellationError {
        } catch {
            guard asked == generation else { return }
            failure = error.localizedDescription
        }
    }

    /// Ask the monitor to retry a server now, or to read a cluster's cards now.
    func act(_ action: String, on server: String) async {
        guard let client else { return }
        let asked = generation
        let key = server + "/" + action
        guard !busy.contains(key) else { return }
        busy.insert(key)
        defer { busy.remove(key) }
        actionFailure = nil
        let before = cardReading(of: server)
        do {
            try await client.act(action, on: server)
        } catch is CancellationError {
            return
        } catch {
            // An answer for a monitor the app has since left is nobody's news.
            if asked == generation {
                actionFailure = "Could not \(action == "retry" ? "retry" : "read the cards of") \(server): \(error.localizedDescription)"
            }
            return
        }
        try? await Task.sleep(for: .seconds(1))
        await refresh()
        guard action == "check-gpus" else { return }
        // The monitor answers at once and reads the cards afterwards, a few seconds per job.
        // Keep the button busy until that reading shows up, so a second tap does not start
        // a second round inside the jobs. Give up waiting after a minute.
        let deadline = ContinuousClock.now + .seconds(60)
        while asked == generation, failure == nil, cardReading(of: server) == before, ContinuousClock.now < deadline {
            try? await Task.sleep(for: .seconds(2))
            await refresh()
        }
    }

    /// Changes when a cluster's cards have been read again: the time of the next automatic
    /// reading moves, and each job's reading carries its own time.
    private func cardReading(of server: String) -> String {
        guard let sched = state?.servers.first(where: { $0.name == server })?.scheduler else { return "" }
        let times = sched["jobs"].array.compactMap { $0["gpu_check"]["t"].double }
        return "\(sched["gpu_next"].double ?? 0)|\(times.max() ?? 0)|\(times.count)"
    }
}
