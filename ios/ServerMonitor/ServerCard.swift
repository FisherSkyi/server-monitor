import SwiftUI

/// Name, template, route and state: the top line of a server, in the list and on its page.
struct ServerHeader: View {
    let server: Server

    var body: some View {
        HStack(spacing: 8) {
            Text(server.name)
                .font(.headline)
                .lineLimit(1)
            if !server.template.isEmpty { Tag(text: server.template) }
            if let via = server.via { Tag(text: "via " + via, tint: Theme.warning) }
            Spacer(minLength: 8)
            Badge(label: server.statusLabel,
                  level: server.isUp ? .good : server.isDown ? .critical : .none)
        }
    }
}

/// One server in the list: its state, the dashboard's one-line summary, and three numbers to glance at.
struct ServerCard: View {
    let server: Server
    let now: Double

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            ServerHeader(server: server)
            if server.isDown {
                Text(server.error ?? "Connection failed")
                    .font(.subheadline)
                    .foregroundStyle(Theme.critical)
                    .lineLimit(3)
                Text(server.downNote(now: now))
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }
            if !server.latest.isNull {
                Group {
                    if !server.brief.isEmpty {
                        Text(server.brief)
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                            .lineLimit(2)
                    }
                    HStack(alignment: .top, spacing: 14) {
                        ForEach(glance) { item in
                            Glance(item: item)
                        }
                    }
                }
                .opacity(server.isStale ? 0.5 : 1)
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Theme.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .contentShape(RoundedRectangle(cornerRadius: 14, style: .continuous))
    }

    /// The three numbers worth a glance, which depend on what the server is.
    private var glance: [GlanceItem] {
        let d = server.latest
        if server.isWebsite {
            let home = d["checks"][0]
            let days = d["cert"]["days_left"].int
            let warnDays = server.options["cert_warn_days"].int ?? 14
            return [
                GlanceItem(label: "Response", value: Fmt.millis(home["ms"].double),
                           level: home["slow"].bool == true ? .warning : .none),
                GlanceItem(label: "Available", value: d["uptime_pct"].double.map { Fmt.fixed($0, $0 == 100 ? 0 : 1) + "%" } ?? "–",
                           fraction: d["uptime_pct"].double.map { $0 / 100 },
                           level: (d["uptime_pct"].double ?? 100) < 99 ? .warning : .good),
                GlanceItem(label: "Certificate", value: days.map { "\($0) d" } ?? "–",
                           level: days.map { $0 < warnDays ? .warning : .none } ?? .none),
            ]
        }
        if let sched = server.scheduler, sched["error"].text == nil {
            let jobs = sched["jobs"].array
            let running = jobs.filter { $0["state"].string == "RUNNING" }.count
            let free = sched["gpu_types"].array.compactMap { $0["free"].int }.reduce(0, +)
            let total = sched["gpu_types"].array.compactMap { ($0["used"].int ?? 0) + ($0["free"].int ?? 0) }.reduce(0, +)
            return [
                GlanceItem(label: "Running", value: String(running)),
                GlanceItem(label: "Queued", value: String(jobs.count - running)),
                GlanceItem(label: "Free cards", value: total > 0 ? "\(free) of \(total)" : "–",
                           fraction: total > 0 ? Double(total - free) / Double(total) : nil),
            ]
        }
        var items = [
            GlanceItem(label: "CPU", value: Fmt.pct(d["cpu"].double), fraction: d["cpu"].double.map { $0 / 100 }),
            GlanceItem(label: "Memory", value: Fmt.pct(d["mem_pct"].double), fraction: d["mem_pct"].double.map { $0 / 100 },
                       level: Level.of(d["mem_pct"].double, warn: 90, critical: 97)),
        ]
        let cards = d["gpus"].array.compactMap { $0["util"].double }
        if !cards.isEmpty {
            let average = cards.reduce(0, +) / Double(cards.count)
            items.append(GlanceItem(label: Fmt.count(cards.count, "GPU"), value: Fmt.pct(average), fraction: average / 100))
        } else if let fullest = d["disks"][0]["pct"].double {
            items.append(GlanceItem(label: "Fullest disk", value: Fmt.pct(fullest), fraction: fullest / 100,
                                    level: Level.of(fullest, warn: server.options["disk_warn"].double ?? 80,
                                                    critical: server.options["disk_critical"].double ?? 90)))
        }
        return items
    }
}

struct GlanceItem: Identifiable {
    var label: String
    var value: String
    var fraction: Double? = nil
    var level: Level = .none
    var id: String { label }
}

private struct Glance: View {
    let item: GlanceItem

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(item.label).font(.caption).foregroundStyle(.secondary).lineLimit(1)
            Text(item.value)
                .font(.callout.weight(.semibold))
                .monospacedDigit()
                .lineLimit(1)
                .foregroundStyle(item.level == .warning || item.level == .critical ? item.level.color : Color.primary)
            if item.fraction != nil {
                Meter(fraction: item.fraction, level: item.level == .good ? .none : item.level)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }
}
