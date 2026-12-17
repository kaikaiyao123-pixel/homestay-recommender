import Foundation

/// 深链语义与 Web 对齐：homestay://orders/{id}、pay/{no}、listing/{id}。
enum DeepLinks {
    static let scheme = "homestay"

    enum Target {
        case orders(String)
        case pay(String)
        case listing(String)
    }

    static func parse(_ url: URL?) -> Target? {
        guard let u = url, u.scheme?.lowercased() == scheme else { return nil }
        let id = u.lastPathComponent
        switch u.host?.lowercased() {
        case "orders": return .orders(id)
        case "pay": return .pay(id)
        case "listing": return .listing(id)
        default: return nil
        }
    }
}
