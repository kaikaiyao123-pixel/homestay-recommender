# 多端原生接入（Android / iOS / PWA）

本目录交付民宿推荐系统的**原生双端骨架 + PWA**。三端复用同一套后端 API 与 WebSocket 协议，
地图、收银台、运营后台通过 WebView 复用现有 Web 页面，端上不重复造轮子。

## 交付口径（务必先读）

本仓库在当前环境**无法编译原生工程**（无 Android SDK / Xcode / adb），因此交付物为：

- ✅ **源码**：Kotlin/Compose 与 Swift/SwiftUI 工程，结构完整、可直接用 IDE 打开。
- ✅ **契约测试**：Python 自检证明双端路径常量、帧协议与服务端 OpenAPI 一致、不漂移。
- ✅ **静态自检**：标签/配置结构、零外部资源、Keychain/Keystore 使用、深链等断言。
- ⚠️ **编译与真机验收是前置条件**：需在装有 Android Studio / Xcode 的机器上 `gradlew assembleDebug`
  与 `xcodebuild`，并在模拟器/真机走登录→推荐→订单→支付→客服闭环。本环境未执行，不声称已验证。

## 目录结构

```
mobile/
├── contract/                 # 由 scripts/export_mobile_contract.py 从后端导出（不可手改）
│   ├── openapi.json          # 64 个 HTTP 路径
│   └── im_frames.json        # WebSocket 帧协议
├── android/                  # Kotlin + Jetpack Compose 工程（Gradle）
│   └── app/src/main/java/com/example/homestay/
│       ├── Api.kt            # 网络层：Bearer / 401 清理 / 契约路径常量
│       ├── TokenStore.kt     # Keystore + EncryptedSharedPreferences（JWT 不落明文）
│       ├── WsClient.kt       # 一次性票据握手 + 帧协议 + 指数退避重连
│       ├── DeepLinks.kt      # homestay:// 深链解析
│       ├── WebViewScreen.kt  # WKWebView 等价：JS 桥注入 token 复用 Web 页
│       ├── Screens.kt        # 登录/推荐/订单/IM/运营多视图
│       └── MainActivity.kt   # 导航 + 深链分发
└── ios/                      # Swift + SwiftUI 工程（Xcode）
    ├── Homestay.xcodeproj/project.pbxproj
    └── Homestay/
        ├── Config.swift      # API_BASE / WEB_HOST（构建可替换）
        ├── Api.swift         # 网络层，Path 常量与 Android 端逐字一致
        ├── TokenStore.swift  # Keychain（WhenUnlockedThisDeviceOnly）
        ├── WsClient.swift    # URLSessionWebSocketTask + 帧协议 + 重连
        ├── DeepLinks.swift   # homestay:// 深链解析
        ├── WebViewScreen.swift # WKWebView + WKUserScript 注入 token
        ├── Screens.swift     # 用户侧核心页面 + 完整运营后台多视图
        └── HomestayApp.swift # @main + TabView + 深链分发
```

## 与 Web 共用的契约

| 能力 | 原生实现 | 复用方式 |
|------|---------|---------|
| 登录/注册/推荐/订单 | 原生 HTTP（`X-Client-Type: android\|ios`） | `/api/*` 直接调用 |
| 地图找房 | WebView | `/index.html`（腾讯 GL JS），token 注入同源 localStorage |
| Mock 收银台 | WebView | `/pay.html?payment_no=...` |
| 运营后台 | 原生多视图 + WebView 兜底 | `/api/admin/*` + `/admin.html` |
| 人工客服 | 原生 WebSocket | `/api/im/ticket` 换票 → `/api/im/ws?ticket=` |
| 启动配置/设备登记 | 原生 HTTP | `/api/mobile/config`、`/api/mobile/device` |

## 配置地址

- Android：`mobile/android/app/build.gradle.kts` 的 `API_BASE` / `WEB_HOST`（默认 `localhost:8080`）。
- iOS：`mobile/ios/Homestay/Info.plist` 的 `API_BASE` / `WEB_HOST`，或用 xcconfig 覆盖。
- 同源部署时 `API_BASE` 留空 = 走 `/api` 相对路径（由 Nginx 反代）；原生端默认填完整基址。
- 真机访问宿主机后端需填局域网 IP 或部署域名，并把 `http` → `ws` 由 `Config.wsBase` 自动转换。

## 构建前置条件与命令

### Android（需 Android Studio / JDK 17 / Android SDK 34）

```bash
cd mobile/android
./gradlew assembleDebug        # Windows: gradlew.bat assembleDebug
# 产物 app/build/outputs/apk/debug/app-debug.apk
```

### iOS（需 macOS + Xcode 16+，本环境无法执行）

```bash
cd mobile/ios
open Homestay.xcodeproj
# 选择 Simulator 或真机（需开发者签名），Cmd+R 运行
# 命令行：xcodebuild -project Homestay.xcodeproj -scheme Homestay \
#   -sdk iphonesimulator -destination 'platform=iOS Simulator,name=iPhone 16' build
```

### 契约导出（改后端接口后必须重跑）

```bash
python scripts/export_mobile_contract.py
pytest tests/test_mobile_contract.py -q     # 证明双端常量未漂移
```

## 安全要点

- JWT 只进 Keystore（Android）/ Keychain（iOS），不写明文、不进日志。
- 401 统一清理凭证并回到登录页；深链中的 id/no 仅作路由参数，内容一律用 `Text` 渲染，防 XSS。
- WebSocket 握手手工校验一次性票据（60s），限流/越权按服务端帧错误码处理（4401/4403/4404/4429）。
- WebView 注入 token 到同源 localStorage，应用沙箱隔离；`allowBackup=false`（Android）。
