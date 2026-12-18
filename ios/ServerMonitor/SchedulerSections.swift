import SwiftUI

/// A cluster seen through its scheduler (Slurm or PBS): your jobs, what finished, and the cards.
struct SchedulerSections: View {
    let server: Server
    let sched: JSON
    let now: Double
    let reading: Bool
    let readCards: () -> Void

    private var isPBS: Bool { sched["kind"].string == "pbs" }
    private var name: String { isPBS ? "PBS" : "Slurm" }

    var body: some View {
        if let error = sched["error"].text {
            Panel(name) {
                Notice(text: error, level: .warning)
            }
        } else {
            jobs
            finished
            ClusterCardsPanel(sched: sched, isPBS: isPBS, groupedBy: server.options["pbs_gpu_group"].text)
        }
    }

    private var jobs: some View {
        let list = sched["jobs"].array
        return Panel(sched["user"].text.map { "Jobs of \($0)" } ?? "My jobs",
                     note: sched["t"].double.map { "Updated \(Fmt.ago(now - $0)) ago" }) {
            if list.isEmpty {
                Text("No jobs running or queued.").font(.subheadline).foregroundStyle(.secondary)
            }
            ForEach(Array(list.enumerated()), id: \.offset) { index, job in
                if index > 0 { Divider() }
                JobRow(job: job, isPBS: isPBS)
            }
            if !isPBS {
                Button(action: readCards) {
                    Label(reading ? "Asking…" : "Read cards now", systemImage: "gauge.with.dots.needle.50percent")
                }
                .buttonStyle(.bordered)
                .disabled(reading)
                Text(readNote).font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private var readNote: String {
        var text = "Runs nvidia-smi for a few seconds inside each of your running GPU jobs."
        if let next = sched["gpu_next"].double {
            text += " Done automatically every \(Fmt.span(server.options["gpu_check_every"].double))"
            text += next > now ? "; next in \(Fmt.ago(next - now))." : "."
        }
        return text
    }

    @ViewBuilder
    private var finished: some View {
        let done = sched["done"].array
        if !done.isEmpty {
            Panel(isPBS ? "Recently finished" : "Finished in the last \(server.options["finished_hours"].int ?? 24) hours") {
                ForEach(Array(done.enumerated()), id: \.offset) { _, job in
                    let state = JobState.describe(job["state"].string ?? "")
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        VStack(alignment: .leading, spacing: 1) {
                            Text(job["name"].string ?? "").font(.subheadline.weight(.medium)).lineLimit(1)
                            Text("#\(job["id"].string ?? "") · ran \(Fmt.span(job["elapsed"].double)) · ended \(Fmt.when(job["end"].string))"
                                 + (job["exit"].text.map { " · exit \($0)" } ?? ""))
                                .font(.caption)
                                .foregroundStyle(.secondary)
                        }
                        Spacer(minLength: 8)
                        Badge(label: state.label, level: state.level)
                    }
                }
            }
        }
    }
}

/// One job: where it is, what it was given, and how much of that it uses.
private struct JobRow: View {
    let job: JSON
    let isPBS: Bool

    private var running: Bool { job["state"].string == "RUNNING" }

    var body: some View {
        let state = JobState.describe(job["state"].string ?? "")
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(job["name"].string ?? "").font(.subheadline.weight(.semibold)).lineLimit(1)
                Text("#\(job["id"].string ?? "")").font(.caption).foregroundStyle(.secondary)
                Spacer(minLength: 8)
                Badge(label: state.label, level: state.level)
            }
            Text(whereAndWhy)
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            cards
            if running { usage }
        }
    }

    private var whereAndWhy: String {
        var lines = [[job["partition"].text, job["node"].text].compactMap { $0 }.joined(separator: " · ")]
        if !running, let reason = job["reason"].text { lines.append(JobState.reason(reason)) }
        if let waited = job["waited"].double {
            lines.append(running ? "waited \(Fmt.span(waited)) in the queue" : "queued for \(Fmt.span(waited)) so far")
        }
        if !running, let start = job["start"].text {
            if let wait = job["starts_in"].double {
                lines.append(wait < 90 ? "expected to start any moment"
                             : "expected to start in ~\(Fmt.span(wait)) (\(Fmt.when(start)))")
            } else {
                lines.append("expected to start " + Fmt.when(start))
            }
        }
        return lines.filter { !$0.isEmpty }.joined(separator: "\n")
    }

    /// What the job was given and, once read from inside the job, how hard each card works.
    @ViewBuilder
    private var cards: some View {
        let count = job["gpus"].int ?? 0
        if count > 0 {
            let asked = "\(count) × \(job["gpu_type"].text ?? "GPU")"
            let check = job["gpu_check"]
            let list = check["cards"].array
            if !running || isPBS {
                LabeledMeter(label: "GPU", text: asked)
            } else if check.isNull {
                LabeledMeter(label: "GPU", text: asked, note: "utilisation not read yet")
            } else if list.isEmpty {
                LabeledMeter(label: "GPU", text: asked, note: "could not read utilisation at \(Fmt.clock(check["t"].double))")
            } else {
                ForEach(Array(list.enumerated()), id: \.offset) { _, card in
                    let idle = (card["util_max"].double ?? 100) < 5
                    LabeledMeter(label: "GPU · " + asked + (list.count > 1 ? " · card \(card["index"].string ?? "?")" : ""),
                                 text: Fmt.pct(card["util_avg"].double) + " busy" + (idle ? " · idle" : ""),
                                 fraction: (card["util_avg"].double ?? 0) / 100,
                                 note: "\(Fmt.mib(card["mem_used"].double)) of \(Fmt.mib(card["mem_total"].double))"
                                    + (card["temp"].double.map { " · \(Fmt.whole($0))°C" } ?? "")
                                    + " · read at \(Fmt.clock(check["t"].double))",
                                 level: idle ? .warning : .none)
                }
            }
        }
    }

    @ViewBuilder
    private var usage: some View {
        let elapsed = job["elapsed"].double ?? 0
        if let limit = job["limit"].double, limit > 0 {
            let used = elapsed / limit
            LabeledMeter(label: "Time", text: "\(Fmt.span(elapsed)) of \(Fmt.span(limit))", fraction: used,
                         note: Fmt.span(job["left"].double) + " left", level: used >= 0.9 ? .warning : .none)
        } else {
            LabeledMeter(label: "Time", text: Fmt.span(elapsed))
        }

        if let cores = job["cpus"].double, cores > 0 {
            if let using = job["cpu_busy"].double {
                LabeledMeter(label: "CPU", text: "\(Fmt.fixed(using, 1)) of \(Fmt.whole(cores)) cores", fraction: using / cores)
            } else {
                LabeledMeter(label: "CPU", text: "\(Fmt.whole(cores)) cores", note: "measuring…")
            }
        }

        if let used = job["mem_used"].double, let asked = job["mem_req"].double, asked > 0 {
            let memory = JobState.memory(used: used, asked: asked, read: job["gpu_check"]["mem"])
            LabeledMeter(label: "Memory", text: "\(Fmt.bytes(used)) of \(Fmt.bytes(asked))", fraction: used / asked,
                         note: memory.note, level: memory.level)
        } else if let asked = job["mem_req"].double, asked > 0 {
            LabeledMeter(label: "Memory", text: Fmt.bytes(asked) + " requested")
        }
    }
}

/// The cluster's cards by type: how many are handed out, how many are free, and on Slurm
/// what a new job should expect in each partition.
private struct ClusterCardsPanel: View {
    let sched: JSON
    let isPBS: Bool
    let groupedBy: String?

    var body: some View {
        let types = sched["gpu_types"].array
        let waits = sched["waits"]
        Panel(isPBS ? (groupedBy.map { "Nodes by \($0)" } ?? "Cards") : "Cards by type",
              note: waits["t"].double.map { "Estimates at \(Fmt.clock($0))" }) {
            if types.isEmpty {
                Text("\(isPBS ? "PBS" : "Slurm") reports no GPU nodes.").font(.subheadline).foregroundStyle(.secondary)
            }
            ForEach(Array(types.enumerated()), id: \.offset) { _, type in
                row(type, waits)
            }
            Text(waits["items"].object.isEmpty
                 ? "Cards handed out to jobs: allocation, not how hard they work."
                 : "New job: Slurm's own dry-run estimate, usually pessimistic. “Yours” is how long your jobs really waited (median, last \(waits["days"].int ?? 30) days).")
                .font(.caption)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
        }
    }

    @ViewBuilder
    private func row(_ type: JSON, _ waits: JSON) -> some View {
        let name = type["type"].string ?? "?"
        let used = type["used"].int ?? 0, free = type["free"].int ?? 0, offline = type["offline"].int ?? 0
        let online = used + free
        VStack(alignment: .leading, spacing: 5) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Text(name).font(.subheadline.weight(.semibold))
                if let mine = mine[name] { Text("\(mine) yours").font(.caption).foregroundStyle(.secondary) }
                Spacer(minLength: 8)
                Text("\(free) free")
                    .font(.subheadline.weight(.semibold))
                    .monospacedDigit()
                    .foregroundStyle(free > 0 ? Theme.good : Color.secondary)
            }
            Meter(fraction: online > 0 ? Double(used) / Double(online) : 0)
            Text("\(used) of \(online) in use" + (offline > 0 ? " · \(offline) more offline" : ""))
                .font(.caption)
                .foregroundStyle(.secondary)
            ForEach(estimates(name, waits), id: \.self) { line in
                Text(line).font(.caption).foregroundStyle(.secondary)
            }
        }
    }

    /// Cards of each type that your own running jobs hold.
    private var mine: [String: Int] {
        var held: [String: Int] = [:]
        for job in sched["jobs"].array where job["state"].string == "RUNNING" {
            guard let count = job["gpus"].int, count > 0 else { continue }
            held[job["gpu_type"].text ?? "gpu", default: 0] += count
        }
        return held
    }

    /// One line per partition: "gpu-long: new job ~13h 46m (up to 3d) · yours: 18m".
    private func estimates(_ type: String, _ waits: JSON) -> [String] {
        let estimate = waits["items"][type].object, history = waits["history"][type].object
        let order = sched["partitions"].array.compactMap { $0.string }
        let partitions = Set(estimate.keys).union(history.keys).sorted {
            (order.firstIndex(of: $0) ?? 99, $0) < (order.firstIndex(of: $1) ?? 99, $1)
        }
        return partitions.map { partition in
            var parts: [String] = []
            if let cell = estimate[partition] {
                if let wait = cell["wait"].double {
                    parts.append("new job " + (wait < 90 ? "now" : "~" + Fmt.span(wait))
                                 + (cell["limit"].double.map { " (up to \(Fmt.span($0)))" } ?? ""))
                } else {
                    parts.append("no estimate")
                }
            }
            if let past = history[partition] { parts.append("yours: " + Fmt.short(past["median"].double)) }
            return partition + ": " + parts.joined(separator: " · ")
        }
    }
}
