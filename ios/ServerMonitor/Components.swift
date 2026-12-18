import SwiftUI

/// The dashboard's palette, so the app and the web page read as one thing.
enum Theme {
    static let good = Color(red: 0.039, green: 0.675, blue: 0.137)        // #0aac23
    static let warning = Color(red: 0.984, green: 0.702, blue: 0.082)     // #fbb315
    static let critical = Color(red: 0.863, green: 0.235, blue: 0.239)    // #dc3c3d
    static let series1 = Color(red: 0.145, green: 0.490, blue: 0.878)     // #257de0
    static let series2 = Color(red: 0.957, green: 0.447, blue: 0.188)     // #f47230
    static let track = Color.primary.opacity(0.10)

    static var plane: Color {
        #if os(iOS)
        Color(uiColor: .systemGroupedBackground)
        #else
        Color(nsColor: .windowBackgroundColor)
        #endif
    }

    static var surface: Color {
        #if os(iOS)
        Color(uiColor: .secondarySystemGroupedBackground)
        #else
        Color(nsColor: .controlBackgroundColor)
        #endif
    }
}

/// How much attention a value asks for.
enum Level: Equatable {
    case none, good, warning, critical

    var color: Color {
        switch self {
        case .none: return .secondary
        case .good: return Theme.good
        case .warning: return Theme.warning
        case .critical: return Theme.critical
        }
    }

    static func of(_ percent: Double?, warn: Double = 80, critical: Double = 90) -> Level {
        guard let p = percent else { return .none }
        return p >= critical ? .critical : p >= warn ? .warning : .none
    }
}

/// A titled block on the page's background.
struct Panel<Content: View>: View {
    private let title: String?
    private let note: String?
    private let content: Content

    init(_ title: String? = nil, note: String? = nil, @ViewBuilder content: () -> Content) {
        self.title = title
        self.note = note
        self.content = content()
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            if let title {
                HStack(alignment: .firstTextBaseline) {
                    Text(title.uppercased())
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(.secondary)
                    Spacer(minLength: 8)
                    if let note {
                        Text(note).font(.caption).foregroundStyle(.secondary)
                    }
                }
            }
            content
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Theme.surface, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
    }
}

/// A bar filled to a fraction. Blue by default: a busy card is not a problem. A level colours it.
struct Meter: View {
    var fraction: Double?
    var level: Level = .none

    var body: some View {
        GeometryReader { geo in
            ZStack(alignment: .leading) {
                Capsule().fill(Theme.track)
                Capsule()
                    .fill(level == .none ? Theme.series1 : level.color)
                    .frame(width: geo.size.width * min(max(fraction ?? 0, 0), 1))
            }
        }
        .frame(height: 6)
        .accessibilityHidden(true)
    }
}

/// A name, a bar and the numbers behind it: one disk, one card.
struct MeterRow: View {
    var name: String
    var value: String
    var fraction: Double?
    var detail: String = ""
    var level: Level = .none

    var body: some View {
        VStack(alignment: .leading, spacing: 5) {
            HStack(alignment: .firstTextBaseline) {
                Text(name)
                    .font(.subheadline)
                    .lineLimit(1)
                    .truncationMode(.middle)
                Spacer(minLength: 8)
                if level != .none {
                    Text(level == .critical ? "Critical" : "High")
                        .font(.caption.weight(.semibold))
                        .foregroundStyle(level.color)
                }
                Text(value)
                    .font(.subheadline.weight(.semibold))
                    .monospacedDigit()
            }
            Meter(fraction: fraction, level: level)
            if !detail.isEmpty {
                Text(detail)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .accessibilityElement(children: .combine)
    }
}

/// A short label, what is being measured, a bar, and a note: one line of a job.
struct LabeledMeter: View {
    var label: String
    var text: String
    var fraction: Double?
    var note: String = ""
    var level: Level = .none

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline) {
                Text(label).font(.caption).foregroundStyle(.secondary)
                Spacer(minLength: 8)
                Text(text).font(.footnote).monospacedDigit()
            }
            if fraction != nil { Meter(fraction: fraction, level: level) }
            if !note.isEmpty {
                Text(note)
                    .font(.caption)
                    .foregroundStyle(level == .none ? Color.secondary : level.color)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .accessibilityElement(children: .combine)
    }
}

/// A trend line. A reading that is missing leaves a gap instead of a line through zero.
struct Sparkline: View {
    var values: [Double?]
    var color: Color = Theme.series1
    /// The scale never tops out below this, so a quiet series does not fill the box with noise.
    var floor: Double = 0

    var body: some View {
        GeometryReader { geo in
            let top = max(values.compactMap { $0 }.max() ?? 0, floor, 0.000_001)
            Path { path in
                guard values.count > 1 else { return }
                var drawing = false
                for (i, value) in values.enumerated() {
                    guard let v = value else {
                        drawing = false
                        continue
                    }
                    let point = CGPoint(x: geo.size.width * CGFloat(i) / CGFloat(values.count - 1),
                                        y: geo.size.height * (1 - CGFloat(min(max(v / top, 0), 1))))
                    if drawing {
                        path.addLine(to: point)
                    } else {
                        path.move(to: point)
                        drawing = true
                    }
                }
            }
            .stroke(color, style: StrokeStyle(lineWidth: 1.5, lineCap: .round, lineJoin: .round))
        }
        .accessibilityHidden(true)
    }
}

/// One headline number with what it is, an optional trend, and a line of context.
struct Tile: View {
    var label: String
    var value: String
    var unit: String = ""
    var note: String = ""
    var series: [Double?]? = nil
    var color: Color = Theme.series1
    var floor: Double = 0
    var level: Level = .none
    /// For a value that is words, not a number: "Yesterday", "12 days ago".
    var wordy = false

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(label).font(.caption).foregroundStyle(.secondary)
            HStack(alignment: .firstTextBaseline, spacing: 4) {
                Text(value)
                    .font(wordy ? .headline : .title2.weight(.semibold))
                    .monospacedDigit()
                    .foregroundStyle(level == .none || level == .good ? Color.primary : level.color)
                    .lineLimit(1)
                    .layoutPriority(1)
                if !unit.isEmpty {
                    Text(unit).font(.footnote).foregroundStyle(.secondary).lineLimit(1)
                }
            }
            if let series {
                Sparkline(values: series, color: color, floor: floor).frame(height: 30)
            }
            if !note.isEmpty {
                Text(note)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .combine)
    }
}

/// Two tiles side by side.
struct TilePair<Left: View, Right: View>: View {
    private let left: Left
    private let right: Right

    init(@ViewBuilder _ left: () -> Left, @ViewBuilder _ right: () -> Right) {
        self.left = left()
        self.right = right()
    }

    var body: some View {
        HStack(alignment: .top, spacing: 16) {
            left
            right
        }
    }
}

/// A dot and a word: a server's or a job's state.
struct Badge: View {
    var label: String
    var level: Level = .none

    var body: some View {
        HStack(spacing: 5) {
            Circle().fill(level.color).frame(width: 8, height: 8)
            Text(label)
                .font(.footnote.weight(.medium))
                .foregroundStyle(level == .none ? Color.secondary : level.color)
        }
        .fixedSize()
        .accessibilityElement(children: .combine)
    }
}

/// A small boxed word: the template's name, the route in use.
struct Tag: View {
    var text: String
    var tint: Color = .secondary

    var body: some View {
        Text(text)
            .font(.caption2.weight(.medium))
            .foregroundStyle(tint)
            .lineLimit(1)
            .padding(.horizontal, 6)
            .padding(.vertical, 2)
            .overlay(RoundedRectangle(cornerRadius: 5).stroke(tint.opacity(0.45), lineWidth: 1))
    }
}

/// A message that something is wrong, with what is known about it.
struct Notice: View {
    var text: String
    var detail: String = ""
    var level: Level = .critical

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: level == .critical ? "exclamationmark.octagon.fill" : "exclamationmark.triangle.fill")
                .foregroundStyle(level.color)
            VStack(alignment: .leading, spacing: 3) {
                Text(text)
                    .font(.subheadline)
                    .fixedSize(horizontal: false, vertical: true)
                if !detail.isEmpty {
                    Text(detail)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            Spacer(minLength: 0)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(level.color.opacity(0.12), in: RoundedRectangle(cornerRadius: 12, style: .continuous))
    }
}

extension View {
    @ViewBuilder
    func inlineTitle() -> some View {
        #if os(iOS)
        navigationBarTitleDisplayMode(.inline)
        #else
        self
        #endif
    }

    /// For a secret that is not an account password, so iOS does not offer to save it
    /// in Passwords after every change.
    @ViewBuilder
    func notAPassword() -> some View {
        #if os(iOS)
        textContentType(.oneTimeCode)
        #else
        self
        #endif
    }

    /// A field for an address or a token: no capitals, no autocorrect.
    @ViewBuilder
    func plainEntry(url: Bool = false) -> some View {
        #if os(iOS)
        textInputAutocapitalization(.never)
            .autocorrectionDisabled()
            .keyboardType(url ? .URL : .asciiCapable)
        #else
        autocorrectionDisabled()
        #endif
    }
}
