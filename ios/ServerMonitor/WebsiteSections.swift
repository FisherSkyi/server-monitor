import SwiftUI

/// A website: how fast it answers from the Mac, whether it stayed up, its certificate and its feed.
struct WebsiteSections: View {
    let server: Server
    let now: Double

    var body: some View {
        let d = server.latest, o = server.options
        let home = d["checks"][0]
        let checks = server.history.count
        Panel("Now") {
            TilePair {
                Tile(label: "Response time",
                     value: home["ms"].double.map { String(Fmt.millis($0).split(separator: " ")[0]) } ?? "–",
                     unit: home["ms"].double.map { String(Fmt.millis($0).split(separator: " ")[1]) } ?? "",
                     note: (home["slow"].bool == true ? "Slow (over \(Fmt.millis(o["slow_ms"].double))) · " : "")
                        + "checked every \(o["interval"].int ?? 60) s",
                     series: server.series("ms"), floor: 100,
                     level: home["slow"].bool == true ? .warning : .none)
            } _: {
                Tile(label: "Availability",
                     value: d["uptime_pct"].double.map { Fmt.fixed($0, $0 == 100 ? 0 : 1) } ?? "–", unit: "%",
                     note: "of \(Fmt.count(checks, "check")) since \(Fmt.clock(d["since"].double))")
            }
            TilePair {
                certificate(d["cert"], warnDays: o["cert_warn_days"].int ?? 14, plain: (d["url"].string ?? "").hasPrefix("http://"))
            } _: {
                post(d["feed"], checking: o["feed"].text != nil)
            }
        }
        Panel("Pages") {
            ForEach(Array(d["checks"].array.enumerated()), id: \.offset) { _, check in
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    VStack(alignment: .leading, spacing: 1) {
                        Text(check["path"].string ?? "/").font(.footnote.monospaced()).lineLimit(1).truncationMode(.middle)
                        Text([check["status"].int.map { "status \($0)" } ?? "no answer",
                              check["ms"].double.map { Fmt.millis($0) },
                              check["bytes"].double.map { Fmt.bytes($0) }].compactMap { $0 }.joined(separator: " · "))
                            .font(.caption)
                            .foregroundStyle(.secondary)
                    }
                    Spacer(minLength: 8)
                    if check["ok"].bool == true {
                        Badge(label: check["slow"].bool == true ? "OK, slow" : "OK",
                              level: check["slow"].bool == true ? .warning : .good)
                    } else {
                        Badge(label: check["error"].text ?? "Failed", level: .critical)
                    }
                }
            }
        }
    }

    private func certificate(_ cert: JSON, warnDays: Int, plain: Bool) -> Tile {
        guard !cert.isNull else {
            return Tile(label: "Certificate", value: "–",
                        note: plain ? "Served over plain http, so there is no certificate" : "Not read yet")
        }
        guard let days = cert["days_left"].int else {
            return Tile(label: "Certificate", value: "–", note: cert["error"].text ?? "Could not read the certificate", level: .warning)
        }
        let soon = days < warnDays
        return Tile(label: "Certificate", value: String(days), unit: days == 1 ? "day left" : "days left",
                    note: (soon ? "Expires soon · " : "") + "expires \(Fmt.day(cert["expires"].double))"
                        + (cert["issuer"].text.map { " · \($0)" } ?? ""),
                    level: soon ? .warning : .none)
    }

    private func post(_ feed: JSON, checking: Bool) -> Tile {
        guard !feed.isNull else {
            return Tile(label: "Latest post", value: "–",
                        note: checking ? "No RSS or Atom feed found on the page" : "Feed check is off")
        }
        guard feed["error"].text == nil, let latest = feed["latest"].double else {
            return Tile(label: "Latest post", value: "–", note: feed["error"].text ?? "The feed has no dated entries")
        }
        let days = Int(((now - latest) / 86400).rounded(.down))
        return Tile(label: "Latest post",
                    value: days <= 0 ? "Today" : days == 1 ? "Yesterday" : "\(days) days ago",
                    note: feed["title"].text ?? Fmt.day(latest), wordy: true)
    }
}
