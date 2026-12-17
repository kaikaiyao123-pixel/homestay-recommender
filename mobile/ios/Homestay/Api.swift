import Foundation

/// 网络层：Bearer 身份、401 统一清理凭证、服务端 detail 透传。
/// 所有路径来自 mobile/contract/openapi.json；禁止在页面里手写 URL。
/// 与 Android 端 Api.kt 共用同一套 Path 常量（契约导出脚本校验）。
enum Api {
    static let base = Config.apiBase

    /// 动态 JSON 解析：只取需要的键，ignoreUnknown 天然满足（Foundation JSONSerialization）。
    static func decode(_ data: Data) -> Any? {
        try? JSONSerialization.jsonObject(with: data, options: [])
    }

    static func get(_ path: String) async throws -> Any { try await call("GET", path, nil) }
    static func post(_ path: String, _ body: [String: Any]? = nil) async throws -> Any { try await call("POST", path, body) }
    static func patch(_ path: String, _ body: [String: Any]? = nil) async throws -> Any { try await call("PATCH", path, body) }
    static func put(_ path: String, _ body: [String: Any]? = nil) async throws -> Any { try await call("PUT", path, body) }
    static func delete(_ path: String, _ body: [String: Any]? = nil) async throws -> Any { try await call("DELETE", path, body) }

    private static func call(_ method: String, _ path: String, _ body: [String: Any]?) async throws -> Any {
        guard let url = URL(string: base + path) else { throw ApiError(code: 0, raw: "非法 URL: \(path)") }
        var req = URLRequest(url: url)
        req.httpMethod = method
        req.setValue(Config.clientType, forHTTPHeaderField: "X-Client-Type")
        req.setValue("application/json", forHTTPHeaderField: "Accept")
        if let token = TokenStore.get(), !token.isEmpty {
            req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        }
        if let body = body {
            req.setValue("application/json", forHTTPHeaderField: "Content-Type")
            req.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        let (data, response) = try await URLSession.shared.data(for: req)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        let text = String(data: data, encoding: .utf8) ?? ""
        if status == 401 { TokenStore.clear() }   // 凭证失效：清 token，界面按未登录处理
        guard (200..<300).contains(status) else { throw ApiError(code: status, raw: text) }
        if text.isEmpty { return [String: Any]() }
        return decode(data) ?? [String: Any]()
    }

    struct ApiError: Error {
        let code: Int
        let raw: String
    }

    static func errorMessage(_ e: Error) -> String {
        guard let api = e as? ApiError else { return e.localizedDescription }
        if let obj = decode(Data(api.raw.utf8)) as? [String: Any], let detail = obj["detail"] {
            return "\(detail)"
        }
        return "请求失败 (\(api.code))"
    }

    /// 契约路径常量（由 export_mobile_contract.py 导出校验，Android/iOS 必须一致）。
    enum Path {
        static let CONFIG = "/api/mobile/config"
        static let DEVICE = "/api/mobile/device"
        static let LOGIN = "/api/login"
        static let REGISTER = "/api/register"
        static let ME = "/api/me"
        static let RECOMMEND = "/api/recommend"
        static let LISTINGS = "/api/listings"
        static let MAP_LISTINGS = "/api/map/listings"
        static let BOOKINGS = "/api/bookings"
        static let ORDERS = "/api/orders"
        static let PAYMENT = "/api/payments/{payment_no}"
        static let IM_TICKET = "/api/im/ticket"
        static let IM_CONVERSATIONS = "/api/im/conversations"
        static let ADMIN_PREFIX = "/api/admin/"
        static let WEB_PAY = "/pay.html?payment_no="
        static let WEB_MAP = "/index.html"
        static let WEB_ADMIN = "/admin.html"
    }
}

/// 从任意 JSON 节点安全取字典/数组/字符串——页面层统一走这里，避免强转崩溃。
enum JSONValue {
    static func object(_ value: Any?) -> [String: Any]? { value as? [String: Any] }
    static func array(_ value: Any?) -> [[String: Any]]? { value as? [[String: Any]] }
    static func string(_ value: Any?) -> String {
        if let s = value as? String { return s }
        if let n = value as? NSNumber { return n.stringValue }
        return ""
    }
    static func bool(_ value: Any?) -> Bool { value as? Bool ?? false }
}
