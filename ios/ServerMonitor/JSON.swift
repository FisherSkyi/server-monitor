import Foundation

/// The monitor's state, read loosely, the way its own dashboard reads it: a missing or
/// oddly typed field comes back as nothing instead of failing the whole refresh. The
/// monitor gains fields often, and the app should keep working across those changes.
enum JSON: Equatable {
    case null
    case bool(Bool)
    case number(Double)
    case string(String)
    case array([JSON])
    case object([String: JSON])

    static func parse(_ data: Data) throws -> JSON {
        JSON(try JSONSerialization.jsonObject(with: data, options: [.fragmentsAllowed]))
    }

    init(_ value: Any) {
        switch value {
        case let v as NSNumber:
            // JSONSerialization hands back true/false as NSNumber too; tell them apart.
            self = CFGetTypeID(v) == CFBooleanGetTypeID() ? .bool(v.boolValue) : .number(v.doubleValue)
        case let v as String:
            self = .string(v)
        case let v as [Any]:
            self = .array(v.map { JSON($0) })
        case let v as [String: Any]:
            self = .object(v.mapValues { JSON($0) })
        default:
            self = .null
        }
    }

    subscript(key: String) -> JSON {
        if case .object(let fields) = self { return fields[key] ?? .null }
        return .null
    }

    subscript(index: Int) -> JSON {
        if case .array(let items) = self, items.indices.contains(index) { return items[index] }
        return .null
    }

    var isNull: Bool { self == .null }

    var double: Double? {
        if case .number(let v) = self, v.isFinite { return v }
        return nil
    }

    var int: Int? {
        guard let v = double, abs(v) < 9e15 else { return nil }
        return Int(v.rounded())
    }

    var string: String? {
        if case .string(let v) = self { return v }
        return nil
    }

    /// A string that is there and not empty.
    var text: String? {
        if let v = string, !v.isEmpty { return v }
        return nil
    }

    var bool: Bool? {
        if case .bool(let v) = self { return v }
        return nil
    }

    var array: [JSON] {
        if case .array(let v) = self { return v }
        return []
    }

    var object: [String: JSON] {
        if case .object(let v) = self { return v }
        return [:]
    }
}
