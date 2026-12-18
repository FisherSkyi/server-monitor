import SwiftUI

/// A server's page, looked up by name on every refresh so it stays live.
struct ServerDetailView: View {
    @EnvironmentObject private var store: Store
    let name: String

    var body: some View {
        Group {
            if let state = store.state, let server = state.servers.first(where: { $0.name == name }) {
                ScrollView {
                    VStack(spacing: 12) {
                        MonitorNotices()
                        ServerDetail(server: server, now: state.now, busy: store.busy) { action in
                            Task { await store.act(action, on: name) }
                        }
                    }
                    .padding(16)
                }
                .refreshable { await store.refresh() }
            } else {
                ContentUnavailableView("No longer monitored", systemImage: "questionmark.circle",
                                       description: Text("\(name) is not in the monitor's list any more."))
            }
        }
        .background(Theme.plane)
        .navigationTitle(name)
        .inlineTitle()
    }
}

/// Everything the monitor knows about one server. Takes plain values, so it can be drawn anywhere.
struct ServerDetail: View {
    let server: Server
    let now: Double
    var busy: Set<String> = []
    var act: (String) -> Void = { _ in }

    var body: some View {
        VStack(spacing: 12) {
            StatusPanel(server: server, now: now, retrying: busy.contains(server.name + "/retry")) { act("retry") }
            if !server.latest.isNull {
                Group {
                    if server.isWebsite {
                        WebsiteSections(server: server, now: now)
                    } else {
                        if let sched = server.scheduler {
                            SchedulerSections(server: server, sched: sched, now: now,
                                              reading: busy.contains(server.name + "/check-gpus")) { act("check-gpus") }
                        }
                        ForEach(Array(server.latest["llm"].array.enumerated()), id: \.offset) { _, model in
                            ModelServerPanel(model: model, cards: server.latest["gpus"].array)
                        }
                        MachinePanel(server: server)
                        GPUPanel(server: server)
                        DiskPanel(server: server)
                        ProcessPanel(server: server)
                    }
                }
                .opacity(server.isStale ? 0.5 : 1)
            }
        }
    }
}

private struct StatusPanel: View {
    let server: Server
    let now: Double
    let retrying: Bool
    let retry: () -> Void

    var body: some View {
        Panel {
            ServerHeader(server: server)
            if !about.isEmpty {
                Text(about)
                    .font(.footnote)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if server.isDown {
                Notice(text: server.error ?? "Connection failed", detail: server.downNote(now: now))
                if !server.isBroken {
                    Button(action: retry) {
                        Label(retrying ? "Asking…" : "Retry now", systemImage: "arrow.clockwise")
                    }
                    .buttonStyle(.bordered)
                    .disabled(retrying)
                }
            }
            if let hint = server.json["suggest"]["label"].text {
                let who = server.json["suggest"]["scheduler"].string == "pbs" ? "PBS" : "Slurm"
                Notice(text: "This machine runs \(who), but its template only shows the machine itself.",
                       detail: "Switch it to “\(hint)” on the Mac's dashboard to see your jobs and the cluster's cards.",
                       level: .warning)
            }
        }
    }

    /// Whose view this is and what the machine is: the dashboard's line under the title.
    private var about: String {
        let d = server.latest
        if d.isNull { return server.isBroken ? server.target : "" }
        if server.isWebsite {
            return [d["url"].text, d["server"].text, d["generator"].text].compactMap { $0 }.joined(separator: " · ")
        }
        let host = d["hostname"].text
        if let user = server.scheduler?["user"].text, let host { return "\(user)@\(host)" }
        let up = Fmt.uptime(d["uptime"].double)
        return [host == server.name ? nil : host,
                d["os"].text ?? d["kernel"].text,
                up.isEmpty ? nil : "up " + up,
                d["users"].int.map { "\($0) logged in" }].compactMap { $0 }.joined(separator: " · ")
    }
}

/// The machine itself: on a cluster, the login node.
private struct MachinePanel: View {
    let server: Server

    var body: some View {
        let d = server.latest
        let cores = d["ncpu"].int ?? 1
        Panel(server.scheduler == nil ? "This machine" : "Login node", note: note) {
            TilePair {
                Tile(label: "CPU", value: d["cpu"].double.map { Fmt.whole($0) } ?? "–", unit: d["cpu"].isNull ? "" : "%",
                     note: Fmt.count(cores, "core"), series: server.series("cpu"), floor: 100)
            } _: {
                Tile(label: "Memory", value: d["mem_pct"].double.map { Fmt.whole($0) } ?? "–", unit: "%",
                     note: memory, series: server.series("mem"), floor: 100)
            }
            TilePair {
                Tile(label: "Load", value: d["load"][0].double.map { Fmt.fixed($0, 2) } ?? "–",
                     note: load, series: server.series("load"), floor: Double(cores))
            } _: {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Network").font(.caption).foregroundStyle(.secondary)
                    flow("Down", d["rx"].double, Theme.series1)
                    flow("Up", d["tx"].double, Theme.series2)
                    ZStack {
                        Sparkline(values: server.series("rx"), color: Theme.series1, floor: networkTop)
                        Sparkline(values: server.series("tx"), color: Theme.series2, floor: networkTop)
                    }
                    .frame(height: 30)
                    Text("All interfaces").font(.caption).foregroundStyle(.secondary)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    private var note: String? {
        guard server.scheduler != nil else { return nil }
        let d = server.latest
        let up = Fmt.uptime(d["uptime"].double)
        return [d["os"].text ?? d["kernel"].text, up.isEmpty ? nil : "up " + up].compactMap { $0 }.joined(separator: " · ")
    }

    private var memory: String {
        let m = server.latest["mem"]
        var text = "\(Fmt.bytes(m["used"].double)) of \(Fmt.bytes(m["total"].double))"
        if let swap = m["swap_total"].double, swap > 0 {
            text += " · swap \(Fmt.bytes(m["swap_used"].double)) of \(Fmt.bytes(swap))"
        }
        return text
    }

    private var load: String {
        let l = server.latest["load"]
        guard let five = l[1].double, let fifteen = l[2].double else { return "" }
        return "5 min \(Fmt.fixed(five, 2)) · 15 min \(Fmt.fixed(fifteen, 2))"
    }

    /// Both directions share one scale, so the two lines can be compared.
    private var networkTop: Double {
        (server.series("rx") + server.series("tx")).compactMap { $0 }.max() ?? 0
    }

    private func flow(_ name: String, _ value: Double?, _ color: Color) -> some View {
        HStack(spacing: 5) {
            RoundedRectangle(cornerRadius: 2).fill(color).frame(width: 10, height: 3)
            Text(name).font(.caption).foregroundStyle(.secondary)
            Text(Fmt.rate(value)).font(.subheadline.weight(.semibold)).monospacedDigit()
        }
    }
}

/// The machine's own cards: how busy each is, and whose programs sit on it.
private struct GPUPanel: View {
    let server: Server

    var body: some View {
        let cards = server.latest["gpus"].array
        if !cards.isEmpty {
            Panel("GPUs") {
                ForEach(Array(cards.enumerated()), id: \.offset) { _, card in
                    MeterRow(name: "GPU \(card["index"].string ?? "?") · " + (card["name"].string ?? "").replacingOccurrences(of: "NVIDIA ", with: ""),
                             value: Fmt.pct(card["util"].double) + " busy",
                             fraction: card["util"].double.map { $0 / 100 },
                             detail: detail(card))
                }
            }
        }
    }

    private func detail(_ card: JSON) -> String {
        var parts = ["memory \(Fmt.mib(card["mem_used"].double)) of \(Fmt.mib(card["mem_total"].double))"]
        if let temp = card["temp"].double { parts.append("\(Fmt.whole(temp))°C") }
        if let who = owners(card) { parts.append(who) }
        let ports = server.latest["llm"].array
            .filter { $0["gpus"].array.contains(card["index"]) }
            .compactMap { $0["port"].int.map(String.init) }
        if !ports.isEmpty { parts.append("your model server, port " + ports.joined(separator: ", ")) }
        return parts.joined(separator: " · ")
    }

    /// Whose programs are on this card. No list at all means the lookup failed just now; an
    /// empty list with memory still held means the owner cannot be seen from this account.
    private func owners(_ card: JSON) -> String? {
        guard case .array(let list) = card["owners"] else {
            return card["owners"].isNull && card.object.keys.contains("owners") ? "owner not checked" : nil
        }
        let names = list.map { $0["user"].string == "?" ? "unknown" : ($0["user"].string ?? "unknown") }
        if names.isEmpty {
            let held = (card["mem_total"].double ?? 0) > 0 && (card["mem_used"].double ?? 0) / (card["mem_total"].double ?? 1) > 0.03
            return held ? "owner unknown" : "free"
        }
        let shown = names.prefix(2).joined(separator: ", ") + (names.count > 2 ? " +\(names.count - 2)" : "")
        let age = card["owners_age"].double ?? 0
        return "used by " + shown + (age > 20 ? " (\(Fmt.ago(age)) ago)" : "")
    }
}

private struct DiskPanel: View {
    let server: Server

    var body: some View {
        let disks = server.latest["disks"].array
        Panel("Disks") {
            if disks.isEmpty {
                Text("No filesystems reported").font(.subheadline).foregroundStyle(.secondary)
            }
            ForEach(Array(disks.enumerated()), id: \.offset) { _, disk in
                MeterRow(name: disk["mount"].string ?? "?",
                         value: Fmt.pct(disk["pct"].double),
                         fraction: disk["pct"].double.map { $0 / 100 },
                         detail: "\(Fmt.bytes(disk["used"].double)) of \(Fmt.bytes(disk["total"].double))",
                         level: Level.of(disk["pct"].double,
                                         warn: server.options["disk_warn"].double ?? 80,
                                         critical: server.options["disk_critical"].double ?? 90))
            }
        }
    }
}

private struct ProcessPanel: View {
    let server: Server

    var body: some View {
        // The monitor's own sampling command is not something running on the server; leave it out.
        let procs = server.latest["procs"].array.filter { !($0["name"].string ?? "").hasPrefix("ps -eo pid=,user") }
        if !procs.isEmpty {
            Panel("Top processes", note: "CPU · memory") {
                ForEach(Array(procs.enumerated()), id: \.offset) { _, proc in
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        VStack(alignment: .leading, spacing: 1) {
                            Text(command(proc["name"].string ?? ""))
                                .font(.footnote.monospaced())
                                .lineLimit(1)
                                .truncationMode(.tail)
                            Text("\(proc["user"].string ?? "") · \(proc["pid"].string ?? "")")
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        Spacer(minLength: 8)
                        Text(share(proc["cpu"].double)).font(.footnote).monospacedDigit()
                        Text(share(proc["mem"].double)).font(.footnote).monospacedDigit().foregroundStyle(.secondary)
                            .frame(minWidth: 44, alignment: .trailing)
                    }
                }
            }
        }
    }

    private func share(_ value: Double?) -> String {
        value.map { Fmt.fixed($0, 1) + "%" } ?? "–"
    }

    /// "/usr/bin/python3 train.py" → "python3 train.py": the folder of the program says little.
    private func command(_ line: String) -> String {
        let program = line.prefix { $0 != " " }
        guard let slash = program.lastIndex(of: "/"), program.index(after: slash) < program.endIndex else { return line }
        return String(line[line.index(after: slash)...])
    }
}

/// One vLLM server: how fast it generates, how busy it is, and the card it runs on.
private struct ModelServerPanel: View {
    let model: JSON
    let cards: [JSON]

    var body: some View {
        let history = model["history"].array
        let gen = model["gen_rate"].double, per = model["per_request"].double
        Panel("Model server", note: "\(model["model"].text ?? "vLLM") · port \(model["port"].int.map(String.init) ?? "?")") {
            if !placement.isEmpty {
                Text(placement).font(.footnote).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
            TilePair {
                Tile(label: "Output, all requests", value: Fmt.tokens(gen), unit: gen == nil ? "" : "tok/s",
                     note: "\(Fmt.compact(model["gen_total"].double)) tokens so far",
                     series: history.map { $0["gen"].double }, floor: 10)
            } _: {
                Tile(label: "Speed of one request", value: Fmt.tokens(per), unit: per == nil ? "" : "tok/s",
                     note: per == nil ? (gen == nil ? "measuring…" : "idle")
                        : model["first_token"].double.map { "first token after \(Fmt.fixed($0, 1)) s" } ?? "while a request is generating",
                     series: history.map { $0["per"].double }, floor: 10)
            }
            TilePair {
                Tile(label: "Requests", value: Fmt.whole(model["running"].double ?? 0), unit: "running",
                     note: "\(Fmt.whole(model["waiting"].double ?? 0)) waiting · \(Fmt.compact(model["finished"].double)) finished")
            } _: {
                Tile(label: "KV cache", value: model["kv_pct"].double.map { Fmt.whole($0) } ?? "–",
                     unit: model["kv_pct"].isNull ? "" : "% full", note: cache)
            }
        }
    }

    /// Which card these numbers belong to, with that card's own reading.
    private var placement: String {
        let mine = model["gpus"].array.compactMap { index in cards.first { $0["index"] == index } }
        return mine.map { card in
            "GPU \(card["index"].string ?? "?"): \(Fmt.pct(card["util"].double)) busy, memory " +
                "\(Fmt.mib(card["mem_used"].double)) of \(Fmt.mib(card["mem_total"].double))"
        }.joined(separator: " · ")
    }

    private var cache: String {
        var parts: [String] = []
        if let hit = model["hit_pct"].double { parts.append("\(Fmt.whole(hit))% of prompts from cache") }
        if let reading = model["prompt_rate"].double, reading > 0 { parts.append("reading \(Fmt.tokens(reading)) tok/s") }
        return parts.joined(separator: " · ")
    }
}
