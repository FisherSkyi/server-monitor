import Foundation

enum ClientError: LocalizedError {
    case badAddress
    case unreachable(String)
    case refused(String)
    case status(Int, String?)
    case notMonitor

    var errorDescription: String? {
        switch self {
        case .badAddress:
            return "That address is not one the app can open."
        case .unreachable(let why):
            return why
        case .refused(let why):
            return why
        case .status(let code, let why):
            return why ?? "The monitor answered \(code)."
        case .notMonitor:
            return "Something answered at that address, but it is not Server Monitor."
        }
    }
}

/// Talks to server.py on the Mac. The monitor lets the app read the state and ask for a
/// retry or a card reading; adding and removing servers stays on the Mac's dashboard.
struct MonitorClient {
    let base: URL
    let token: String

    private static let session: URLSession = {
        let config = URLSessionConfiguration.ephemeral
        config.timeoutIntervalForRequest = 8
        config.waitsForConnectivity = false
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        return URLSession(configuration: config)
    }()

    /// Accepts what people type: "100.64.0.7:8766", "mac.local", "http://192.168.1.20:8766/".
    /// Without a port, plain http means the monitor's default port for the app, 8766.
    static func url(from text: String) -> URL? {
        var typed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !typed.isEmpty else { return nil }
        let lower = typed.lowercased()
        if !lower.hasPrefix("http://") && !lower.hasPrefix("https://") { typed = "http://" + typed }
        guard var parts = URLComponents(string: typed), let host = parts.host, !host.isEmpty else { return nil }
        parts.path = ""
        parts.query = nil
        parts.fragment = nil
        parts.user = nil
        parts.password = nil
        if parts.port == nil && parts.scheme?.lowercased() == "http" { parts.port = 8766 }
        return parts.url
    }

    func state() async throws -> MonitorState {
        let data = try await send("GET", "/api/state")
        guard let json = try? JSON.parse(data), case .array = json["servers"] else { throw ClientError.notMonitor }
        return MonitorState(json)
    }

    /// `action` is "retry" or "check-gpus".
    func act(_ action: String, on server: String) async throws {
        let safe = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "._-"))
        guard let name = server.addingPercentEncoding(withAllowedCharacters: safe) else { throw ClientError.badAddress }
        _ = try await send("POST", "/api/servers/\(name)/\(action)")
    }

    private func send(_ method: String, _ path: String) async throws -> Data {
        guard let url = URL(string: path, relativeTo: base) else { throw ClientError.badAddress }
        var request = URLRequest(url: url)
        request.httpMethod = method
        if !token.isEmpty { request.setValue("Bearer " + token, forHTTPHeaderField: "Authorization") }

        let answer: (Data, URLResponse)
        do {
            answer = try await Self.session.data(for: request)
        } catch let error as URLError where error.code == .cancelled {
            throw CancellationError()
        } catch let error as URLError {
            throw ClientError.unreachable(error.localizedDescription)
        }
        guard let http = answer.1 as? HTTPURLResponse else { throw ClientError.notMonitor }
        let said = (try? JSON.parse(answer.0))?["error"].text
        switch http.statusCode {
        case 200:
            return answer.0
        case 401:
            throw ClientError.refused(said ?? "The monitor did not accept the access token.")
        case 403:
            // "forbidden" is the dashboard's own port turning a stranger away.
            throw ClientError.refused(said == "forbidden" || said == nil
                ? "That is the dashboard's port. Use the address the monitor prints when started with --listen." : said!)
        default:
            throw ClientError.status(http.statusCode, said)
        }
    }
}
