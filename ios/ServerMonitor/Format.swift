import Foundation

/// The same wording and rounding as the dashboard, so a number reads the same in both.
enum Fmt {
    static func fixed(_ n: Double, _ digits: Int) -> String {
        String(format: "%.\(digits)f", n)
    }

    static func whole(_ n: Double) -> String {
        guard n.isFinite, abs(n) < 9e15 else { return "–" }
        return String(Int(n.rounded()))
    }

    private static func scaled(_ value: Double?, units: [String], step: Double) -> String {
        guard var n = value else { return "–" }
        var i = 0
        while n >= step && i < units.count - 1 {
            n /= step
            i += 1
        }
        return (n >= 100 || i == 0 ? whole(n) : fixed(n, 1)) + " " + units[i]
    }

    static func bytes(_ n: Double?) -> String {
        scaled(n, units: ["B", "KB", "MB", "GB", "TB", "PB"], step: 1024)
    }

    /// nvidia-smi reports memory in MiB.
    static func mib(_ n: Double?) -> String {
        bytes(n.map { $0 * 1_048_576 })
    }

    static func rate(_ n: Double?) -> String {
        scaled(n, units: ["B/s", "KB/s", "MB/s", "GB/s"], step: 1000)
    }

    static func pct(_ n: Double?) -> String {
        n.map { whole($0) + "%" } ?? "–"
    }

    static func millis(_ n: Double?) -> String {
        guard let n else { return "–" }
        return n >= 1000 ? fixed(n / 1000, 2) + " s" : whole(n) + " ms"
    }

    /// Tokens per second, without the unit.
    static func tokens(_ n: Double?) -> String {
        guard let n else { return "–" }
        return n >= 100 ? whole(n) : fixed(n, 1)
    }

    static func compact(_ n: Double?) -> String {
        guard let n else { return "–" }
        if n >= 1e9 { return fixed(n / 1e9, 1) + "B" }
        if n >= 1e6 { return fixed(n / 1e6, 1) + "M" }
        if n >= 1e4 { return fixed(n / 1e3, 1) + "k" }
        return whole(n)
    }

    static func uptime(_ seconds: Double?) -> String {
        guard let s = seconds, s.isFinite, s >= 0 else { return "" }
        let d = Int(s / 86400), h = Int(s.truncatingRemainder(dividingBy: 86400) / 3600)
        let m = Int(s.truncatingRemainder(dividingBy: 3600) / 60)
        return d > 0 ? "\(d)d \(h)h" : h > 0 ? "\(h)h \(m)m" : "\(m)m"
    }

    static func ago(_ seconds: Double) -> String {
        guard seconds.isFinite else { return "–" }
        let s = Int(max(0, seconds).rounded())
        return s < 60 ? "\(s) s" : s < 3600 ? "\(s / 60) min" : "\(s / 3600) h"
    }

    static func span(_ seconds: Double?) -> String {
        guard let s = seconds, s.isFinite, s >= 0 else { return "–" }
        let d = Int(s / 86400), h = Int(s.truncatingRemainder(dividingBy: 86400) / 3600)
        let m = Int(s.truncatingRemainder(dividingBy: 3600) / 60)
        if d > 0 { return h > 0 ? "\(d)d \(h)h" : "\(d)d" }
        if h > 0 { return m > 0 ? "\(h)h \(m)m" : "\(h)h" }
        return m > 0 ? "\(m)m" : "\(Int(s.rounded()))s"
    }

    /// A wait, where anything under a minute is not worth a number.
    static func short(_ seconds: Double?) -> String {
        guard let s = seconds else { return "–" }
        return s < 60 ? "under 1m" : span(s)
    }

    private static func formatter(_ pattern: String) -> DateFormatter {
        let f = DateFormatter()
        f.locale = Locale(identifier: "en_US_POSIX")
        f.dateFormat = pattern
        return f
    }

    private static let clockFormat = formatter("HH:mm")
    private static let dayFormat = formatter("yyyy-MM-dd")

    static func clock(_ epoch: Double?) -> String {
        guard let t = epoch else { return "–" }
        return clockFormat.string(from: Date(timeIntervalSince1970: t))
    }

    static func day(_ epoch: Double?) -> String {
        guard let t = epoch else { return "–" }
        return dayFormat.string(from: Date(timeIntervalSince1970: t))
    }

    /// "2026-12-18T08:33:05" as the scheduler writes it → "12-18 08:33".
    static func when(_ stamp: String?) -> String {
        guard let s = stamp, s.count >= 16 else { return "" }
        let start = s.index(s.startIndex, offsetBy: 5), end = s.index(s.startIndex, offsetBy: 16)
        return s[start..<end].replacingOccurrences(of: "T", with: " ")
    }

    static func count(_ n: Int, _ word: String) -> String {
        "\(n) \(word)\(n == 1 ? "" : "s")"
    }
}
