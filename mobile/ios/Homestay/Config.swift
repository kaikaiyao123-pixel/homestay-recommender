import Foundation

/// 原生端构建配置。
///
/// API_BASE / WEB_HOST 由 Info.plist 注入（见 README 的 `xcconfig`/构建设置说明）。
/// 默认值 `http://localhost:8080` 仅供模拟器；真机请改为部署域名或局域网 IP。
/// 与 Android 端 `buildConfigField` 语义一致：产物可替换，源码不写死地址。
enum Config {
    static let clientType = "ios"

    static var apiBase: String {
        (Bundle.main.object(forInfoDictionaryKey: "API_BASE") as? String)?
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .nilIfEmpty ?? "http://localhost:8080"
    }

    static var webHost: String {
        (Bundle.main.object(forInfoDictionaryKey: "WEB_HOST") as? String)?
            .trimmingCharacters(in: .whitespacesAndNewlines)
            .nilIfEmpty ?? "http://localhost:8080"
    }

    /// http(s) 基址 -> ws(s) 基址，供原生 WebSocket 握手。
    static var wsBase: String {
        if apiBase.hasPrefix("https://") {
            return "wss://" + String(apiBase.dropFirst("https://".count))
        }
        if apiBase.hasPrefix("http://") {
            return "ws://" + String(apiBase.dropFirst("http://".count))
        }
        return "ws://" + apiBase
    }
}

private extension String {
    var nilIfEmpty: String? { isEmpty ? nil : self }
}
