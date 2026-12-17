import SwiftUI

@main
struct HomestayApp: App {
    @State private var logged = TokenStore.get() != nil
    @State private var webPath: String? = nil          // 非 nil 时以 sheet 呈现 WKWebView
    @State private var deepTarget: DeepLinks.Target? = nil

    var body: some Scene {
        WindowGroup {
            Group {
                if logged {
                    TabView {
                        RecommendScreen { id in
                            webPath = Api.Path.WEB_MAP + "?listing=\(id)"
                        }
                        .tabItem { Label("推荐", systemImage: "house") }

                        OrdersScreen { no in
                            webPath = Api.Path.WEB_PAY + no
                        }
                        .tabItem { Label("订单", systemImage: "list.bullet") }

                        ImScreen()
                            .tabItem { Label("客服", systemImage: "bubble.left.and.bubble.right") }

                        OperationsScreen()
                            .tabItem { Label("运营", systemImage: "chart.bar") }
                    }
                } else {
                    AuthScreen { logged = true }
                }
            }
            .sheet(item: $webPath) { path in
                NavigationStack {
                    WebViewScreen(path: path)
                        .navigationTitle("详情")
                        .navigationBarTitleDisplayMode(.inline)
                        .toolbar {
                            ToolbarItem(placement: .navigationBarTrailing) {
                                Button("关闭") { webPath = nil }
                            }
                        }
                }
            }
            .onOpenURL { url in
                deepTarget = DeepLinks.parse(url)
                applyDeepLink()
            }
            .onChange(of: logged) { _ in applyDeepLink() }
        }
    }

    private func applyDeepLink() {
        guard logged, let target = deepTarget else { return }
        switch target {
        case .pay(let no): webPath = Api.Path.WEB_PAY + no
        case .listing(let id): webPath = Api.Path.WEB_MAP + "?listing=\(id)"
        case .orders: break   // 订单 tab 已常驻，深链到达时保持默认页
        }
        deepTarget = nil
    }
}

extension String: Identifiable {
    public var id: String { self }
}
