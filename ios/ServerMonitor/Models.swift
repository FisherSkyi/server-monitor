import Foundation

/// One answer of the monitor's /api/state.
struct MonitorState: Equatable {
    /// The monitor's own clock when it answered. Ages are counted from this, so a phone
    /// whose clock differs from the Mac's still shows them right.
    let now: Double
    let servers: [Server]

    init(_ json: JSON) {
        now = json["now"].double ?? Date().timeIntervalSince1970
        servers = json["servers"].array.map { Server($0) }
    }
}

/// One monitored thing: a Linux machine or cluster read over SSH ("ssh"), a website
/// ("http"), or a config entry that could not be started ("broken").
struct Server: Identifiable, Equatable {
    let json: JSON

    init(_ json: JSON) {
        self.json = json
    }

    var id: String { name }
    var name: String { json["name"].string ?? "?" }
    var kind: String { json["kind"].string ?? "ssh" }
    var target: String { json["target"].string ?? "" }
    var template: String { json["template"].string ?? "" }
    var status: String { json["status"].string ?? "connecting" }
    var error: String? { json["error"].text }
    var latest: JSON { json["latest"] }
    var options: JSON { json["options"] }
    var history: [JSON] { json["history"].array }

    var isUp: Bool { status == "up" }
    var isDown: Bool { status == "down" }
    var isWebsite: Bool { kind == "http" }
    var isBroken: Bool { kind == "broken" }

    /// The readings on screen are from before the machine stopped answering.
    var isStale: Bool { !isUp && kind == "ssh" && !latest.isNull }

    /// The fallback SSH alias, while it is the one that answers.
    var via: String? {
        guard isUp, json["route"].string == "fallback" else { return nil }
        return json["fallback"].text
    }

    var statusLabel: String {
        switch (kind, status) {
        case ("broken", _): return "Not started"
        case (_, "up"): return "Online"
        case ("http", "down"): return "Down"
        case (_, "down"): return "Unreachable"
        case ("http", _): return "Checking…"
        default: return "Connecting…"
        }
    }

    /// The scheduler's answer, when this server's template asks one and it answered.
    var scheduler: JSON? {
        let s = latest["sched"]
        return s.isNull ? nil : s
    }

    func series(_ key: String) -> [Double?] {
        history.map { $0[key].double }
    }

    /// What to say under a server that is down: when it was last seen, when it is tried next.
    func downNote(now: Double) -> String {
        if isBroken { return "Fix config.json or the template on the Mac, then restart the monitor." }
        var parts: [String] = []
        if let seen = json["last_ok"].double { parts.append("Last seen \(Fmt.ago(now - seen)) ago.") }
        let wait = (json["next_poll"].double ?? now) - now
        parts.append(wait > 1 ? "Next try in \(Fmt.ago(wait))." : "Trying again…")
        return parts.joined(separator: " ")
    }

    /// One line for the list: the same summary the dashboard shows on a folded card.
    var brief: String {
        let d = latest
        if d.isNull { return isBroken ? target : "" }
        var parts: [String] = []
        if isWebsite {
            let home = d["checks"][0]
            parts.append(home["status"].int.map { "status \($0)" } ?? "no answer")
            if let ms = home["ms"].double { parts.append(Fmt.millis(ms)) }
            if let days = d["cert"]["days_left"].int { parts.append("certificate \(days) days left") }
        } else if let sched = scheduler, sched["error"].text == nil {
            let jobs = sched["jobs"].array
            let running = jobs.filter { $0["state"].string == "RUNNING" }
            let utils = running.flatMap { $0["gpu_check"]["cards"].array.compactMap { $0["util_avg"].double } }
            if let user = sched["user"].text { parts.append(user) }
            parts.append("\(running.count) running")
            if jobs.count > running.count { parts.append("\(jobs.count - running.count) queued") }
            if !utils.isEmpty {
                parts.append("card\(utils.count > 1 ? "s" : "") at " + utils.map { Fmt.pct($0) }.joined(separator: ", "))
            }
        } else {
            for model in d["llm"].array {
                if let rate = model["gen_rate"].double { parts.append("generating \(Fmt.tokens(rate)) tok/s") }
            }
            parts.append("CPU \(Fmt.pct(d["cpu"].double))")
            parts.append("memory \(Fmt.pct(d["mem_pct"].double))")
            if let load = d["load"][0].double { parts.append("load \(Fmt.fixed(load, 2))") }
        }
        return parts.joined(separator: " · ")
    }
}

/// How a scheduler's job state reads, and whether it is good or bad news.
enum JobState {
    static func describe(_ state: String) -> (label: String, level: Level) {
        switch state {
        case "RUNNING": return ("Running", .good)
        case "PENDING": return ("Queued", .none)
        case "COMPLETING": return ("Finishing", .good)
        case "SUSPENDED": return ("Paused", .none)
        case "COMPLETED": return ("Completed", .good)
        case "FAILED": return ("Failed", .critical)
        case "TIMEOUT": return ("Timed out", .critical)
        case "OUT_OF_MEMORY": return ("Out of memory", .critical)
        case "NODE_FAIL": return ("Node failed", .critical)
        case "CANCELLED": return ("Cancelled", .none)
        case "PREEMPTED": return ("Preempted", .none)
        case "DEADLINE": return ("Missed deadline", .critical)
        default:
            let words = state.lowercased().replacingOccurrences(of: "_", with: " ")
            return (words.prefix(1).uppercased() + words.dropFirst(), .none)
        }
    }

    private static let reasons = [
        "Priority": "waiting for priority", "Resources": "waiting for free resources",
        "Dependency": "waiting on another job", "JobHeldUser": "held by you",
        "JobHeldAdmin": "held by an admin", "QOSGrpCpuLimit": "group CPU limit reached",
        "QOSMaxGRESPerUser": "your GPU limit reached", "ReqNodeNotAvail": "requested node unavailable",
    ]

    /// Why a job is not running yet, in words, keeping the scheduler's own term.
    static func reason(_ code: String) -> String {
        reasons[code].map { "\($0) (\(code))" } ?? code
    }

    /// How full a job's memory is. The scheduler's figure includes file cache, which the
    /// kernel gives back under pressure. When the in-job reading says how much that is,
    /// only the rest counts towards a warning.
    static func memory(used: Double, asked: Double, read: JSON) -> (note: String, level: Level) {
        let known = read["file"].double != nil
        let cache = read["file"].double.map { min(max($0 - (read["shmem"].double ?? 0), 0), used) }
        let held = (used - (cache ?? 0)) / asked
        let level: Level = held >= 0.9 ? (known ? .critical : .warning) : held >= 0.8 ? .warning : .none
        var notes: [String] = []
        if let cache, cache > 0.05 * used { notes.append("\(Fmt.bytes(cache)) of it is file cache") }
        if held >= 0.9 { notes.append(known ? "close to the job's limit" : "high (may include file cache)") }
        return (notes.joined(separator: " · "), level)
    }
}
