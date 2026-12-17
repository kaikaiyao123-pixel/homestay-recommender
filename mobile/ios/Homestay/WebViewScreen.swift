import SwiftUI
import WebKit

/// WebView 复用现有页面：地图（腾讯 GL JS）、Mock 收银台、运营后台共用同一套实现，端上不重复造轮子。
/// 原生 JWT 通过 WKUserScript 在文档开始时注入同源 localStorage，让页面走同一鉴权链路。
struct WebViewScreen: UIViewRepresentable {
    let path: String

    func makeCoordinator() -> Coordinator { Coordinator() }

    func makeUIView(context: Context) -> WKWebView {
        let contentController = WKUserContentController()
        contentController.add(context.coordinator, name: "NativeBridge")

        let token = TokenStore.get() ?? ""
        // 先注入 token 再加载页面：在 documentStart 写入同源 localStorage，页面 fetch 包装即可带上 Bearer。
        let escaped = token.replacingOccurrences(of: "\\", with: "\\\\")
            .replacingOccurrences(of: "'", with: "\\'")
        let inject = WKUserScript(
            source: "try{localStorage.setItem('homestay_token','\(escaped)');window.__NATIVE_CLIENT__='ios';}catch(e){}",
            injectionTime: .atDocumentStart,
            forMainFrameOnly: false
        )
        contentController.addUserScript(inject)

        let config = WKWebViewConfiguration()
        config.userContentController = contentController
        let web = WKWebView(frame: .zero, configuration: config)
        web.allowsBackForwardNavigationGestures = true
        context.coordinator.web = web

        let full = path.hasPrefix("http") ? path : Config.webHost + path
        if let url = URL(string: full) { web.load(URLRequest(url: url)) }
        return web
    }

    func updateUIView(_ web: WKWebView, context: Context) {}

    final class Coordinator: NSObject, WKScriptMessageHandler {
        weak var web: WKWebView?
        func userContentController(_ userContentController: WKUserContentController,
                                   didReceive message: WKScriptMessage) {
            // 页面可通过 window.webkit.messageHandlers.NativeBridge.postMessage(...) 调用；
            // 当前 token/clientType 已在 documentStart 注入，桥仅作扩展预留。
        }
    }
}
