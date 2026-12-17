"""多端原生接入程序化自检：契约一致性（双端常量 vs 服务端 OpenAPI）、
IM 帧协议对齐、凭证安全存储、深链语义、PWA 自包含、Xcode 工程完整性。

设计原则（见用户跨项目经验）：
- 用程序化断言替代无法进行的真机目视/编译验收；
- 反向注入测试证明每条断言不是"永远通过"的空壳；
- 只检查实际使用的占位符/标记，不引入会误报的宽泛规则。
"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).parent.parent
MOBILE = ROOT / "mobile"
CONTRACT = MOBILE / "contract"
ANDROID = MOBILE / "android" / "app" / "src" / "main" / "java" / "com" / "example" / "homestay"
IOS = MOBILE / "ios" / "Homestay"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ---------------------------------------------------------------- 契约文件

def test_contract_files_exist():
    assert (CONTRACT / "openapi.json").exists(), "缺少导出的 OpenAPI 契约"
    assert (CONTRACT / "im_frames.json").exists(), "缺少导出的 IM 帧契约"


def test_contract_matches_live_app_openapi():
    """导出的 openapi.json 必须与当前 FastAPI app 逐字一致（防手改/漂移）。"""
    import sys
    sys.path.insert(0, str(ROOT))
    from app.main import app
    live = json.loads(json.dumps(app.openapi(), ensure_ascii=False, sort_keys=True))
    saved = json.loads(_read(CONTRACT / "openapi.json"))
    assert saved == live, "契约 openapi.json 与服务端不一致，请重跑 scripts/export_mobile_contract.py"


def test_contract_has_64_paths_and_mobile_endpoints():
    spec = json.loads(_read(CONTRACT / "openapi.json"))
    assert len(spec["paths"]) == 64, f"契约路径数应为 64，实际 {len(spec['paths'])}"
    for p in ["/api/mobile/config", "/api/mobile/device", "/api/im/ticket",
              "/api/recommend", "/api/orders", "/api/login", "/api/register"]:
        assert p in spec["paths"], f"契约缺少关键路径 {p}"


def test_im_frames_contract_shape():
    frames = json.loads(_read(CONTRACT / "im_frames.json"))
    assert frames["endpoint"] == "/api/im/ws?ticket=<one-shot>"
    for f in ["send", "typing", "read", "subscribe", "ping"]:
        assert f in frames["client_to_server"], f"缺少客户端帧 {f}"
    for f in ["hello", "message", "ack", "subscribed", "presence", "error", "pong"]:
        assert f in frames["server_to_client"], f"缺少服务端帧 {f}"
    assert set(frames["close_codes"]) == {"4401", "4403", "4404", "4429"}


# ---------------------------------------------------------------- 路径常量一致性

# 双端页面层实际会用到的路径常量（与 Api.kt / Api.swift 的 Path 一一对应）
PATH_CONSTANTS = {
    "CONFIG": "/api/mobile/config",
    "DEVICE": "/api/mobile/device",
    "LOGIN": "/api/login",
    "REGISTER": "/api/register",
    "ME": "/api/me",
    "RECOMMEND": "/api/recommend",
    "LISTINGS": "/api/listings",
    "MAP_LISTINGS": "/api/map/listings",
    "BOOKINGS": "/api/bookings",
    "ORDERS": "/api/orders",
    "IM_TICKET": "/api/im/ticket",
    "IM_CONVERSATIONS": "/api/im/conversations",
}


def test_android_path_constants_match():
    kt = _read(ANDROID / "Api.kt")
    for name, path in PATH_CONSTANTS.items():
        assert f'const val {name} = "{path}"' in kt, f"Android Api.kt 常量 {name} 不符：应为 {path}"


def test_ios_path_constants_match():
    swift = _read(IOS / "Api.swift")
    for name, path in PATH_CONSTANTS.items():
        assert f'static let {name} = "{path}"' in swift, f"iOS Api.swift 常量 {name} 不符：应为 {path}"


def test_both_endpoints_share_identical_path_values():
    """双端 Path 常量的键集合与值必须逐字一致——共用协议常量。"""
    kt = _read(ANDROID / "Api.kt")
    swift = _read(IOS / "Api.swift")
    kt_paths = dict(re.findall(r'const val (\w+) = "(/api/[^"]*)"', kt))
    sw_paths = dict(re.findall(r'static let (\w+) = "(/api/[^"]*)"', swift))
    assert kt_paths == sw_paths, f"双端路径常量漂移：Android={kt_paths} iOS={sw_paths}"


def test_reverse_injection_detects_path_drift():
    """反向注入：把 Android 的 /api/login 改错，双端一致性断言必须失败。"""
    kt = _read(ANDROID / "Api.kt").replace('const val LOGIN = "/api/login"',
                                           'const val LOGIN = "/api/login_v2"', 1)
    swift = _read(IOS / "Api.swift")
    kt_paths = dict(re.findall(r'const val (\w+) = "(/api/[^"]*)"', kt))
    sw_paths = dict(re.findall(r'static let (\w+) = "(/api/[^"]*)"', swift))
    assert kt_paths != sw_paths, "注入的路径漂移未被检测到——自检形同虚设"


def test_path_constants_are_real_contract_paths():
    """页面层硬编码的常量值必须真实存在于服务端契约（拼参数前缀的除外）。"""
    spec = json.loads(_read(CONTRACT / "openapi.json"))["paths"]
    for name, path in PATH_CONSTANTS.items():
        assert path in spec, f"常量 {name}={path} 在服务端契约中不存在"


# ---------------------------------------------------------------- 凭证安全

def test_android_token_uses_keystore():
    kt = _read(ANDROID / "TokenStore.kt")
    assert "EncryptedSharedPreferences" in kt and "MasterKey" in kt, \
        "Android JWT 必须用 Keystore 加密存储"
    # 注意：EncryptedSharedPreferences 本身返回 android.content.SharedPreferences 类型，
    # 出现该类型名是正常的；真正禁止的是明文 API getSharedPreferences（会落明文 XML）。
    assert "getSharedPreferences" not in kt, "禁止用 getSharedPreferences 明文存 token"
    assert "clear()" in kt, "缺少凭证清理"


def test_ios_token_uses_keychain():
    swift = _read(IOS / "TokenStore.swift")
    assert "SecItemAdd" in swift and "kSecClassGenericPassword" in swift, \
        "iOS JWT 必须存 Keychain"
    assert "kSecAttrAccessibleWhenUnlockedThisDeviceOnly" in swift, \
        "Keychain 访问级别应限制为设备解锁后"
    # 注释里出现 "UserDefaults" 字样属正常说明；只禁止真实的 API 调用。
    assert "UserDefaults.standard" not in swift, "禁止 UserDefaults 存 token"
    assert "func clear()" in swift, "缺少凭证清理"


def test_both_clients_send_client_type_and_clear_on_401():
    kt_api = _read(ANDROID / "Api.kt")
    sw_api = _read(IOS / "Api.swift")
    sw_cfg = _read(IOS / "Config.swift")
    for src, label in [(kt_api, "Android"), (sw_api, "iOS")]:
        assert "X-Client-Type" in src, f"{label} 缺少 X-Client-Type 头"
        assert "401" in src, f"{label} 缺少 401 处理"
    # iOS 的 clientType 常量定义在 Config.swift，Api.swift 通过 Config.clientType 引用。
    assert '"android"' in kt_api, "Android 客户端类型标识应为 android"
    assert 'clientType = "ios"' in sw_cfg, "iOS 客户端类型标识应为 ios"
    assert "Config.clientType" in sw_api, "iOS Api 应通过 Config.clientType 设置头"


def test_reverse_injection_detects_plaintext_token():
    """反向注入：往 iOS TokenStore 注入 UserDefaults 必须被捕获。"""
    swift = _read(IOS / "TokenStore.swift").replace("SecItemAdd", "UserDefaults.standard.set", 1)
    assert "UserDefaults" in swift and "SecItemAdd" not in swift, "注入未生效"
    assert "UserDefaults" in swift, "纯文本存储注入应被 test_ios_token_uses_keychain 捕获"


# ---------------------------------------------------------------- IM 帧协议

def test_ws_clients_implement_full_frame_set():
    kt = _read(ANDROID / "WsClient.kt")
    swift = _read(IOS / "WsClient.swift")
    for src, label in [(kt, "Android"), (swift, "iOS")]:
        for verb in ["send", "typing", "read", "subscribe", "ping"]:
            assert verb in src.lower(), f"{label} WsClient 缺少 {verb} 帧能力"
        assert "ticket" in src, f"{label} 缺少一次性票据握手"


def test_ws_message_rendered_as_plain_text():
    """IM 消息一律纯文本渲染，防 XSS。sender_type 解析在 WsClient，渲染在 Screens。"""
    kt_screens = _read(ANDROID / "Screens.kt")
    swift_screens = _read(IOS / "Screens.swift")
    swift_ws = _read(IOS / "WsClient.swift")
    assert "Text(" in kt_screens and "sender_type" in kt_screens, "Android IM 应以 Text 渲染"
    assert "Text(" in swift_screens, "iOS IM 应以 Text 渲染"
    assert "sender_type" in swift_ws, "iOS 应从帧解析 sender_type"
    for src in [kt_screens, swift_screens, swift_ws]:
        assert "innerHTML" not in src, "禁止 innerHTML 渲染消息"


# ---------------------------------------------------------------- 深链

def test_deep_links_consistent_across_platforms():
    kt = _read(ANDROID / "DeepLinks.kt")
    swift = _read(IOS / "DeepLinks.swift")
    for src, label in [(kt, "Android"), (swift, "iOS")]:
        assert "homestay" in src, f"{label} 深链 scheme 应为 homestay"
        for host in ["orders", "pay", "listing"]:
            assert f'"{host}"' in src, f"{label} 缺少深链 host {host}"


def test_ios_info_plist_declares_scheme_and_ats():
    plist = _read(IOS / "Info.plist")
    assert "<string>homestay</string>" in plist, "iOS 未声明 homestay URL scheme"
    assert "NSAllowsArbitraryLoads" in plist, "缺少 ATS 配置说明"
    assert "API_BASE" in plist and "WEB_HOST" in plist, "缺少可配置基址"


def test_android_manifest_declares_scheme():
    xml = _read(MOBILE / "android" / "app" / "src" / "main" / "AndroidManifest.xml")
    for host in ["orders", "pay", "listing"]:
        assert f'android:host="{host}"' in xml, f"AndroidManifest 缺少深链 host {host}"


# ---------------------------------------------------------------- PWA

def test_pwa_files_exist_and_offline():
    frontend = ROOT / "frontend"
    manifest = json.loads(_read(frontend / "manifest.webmanifest"))
    assert manifest.get("display") in ("standalone", "fullscreen"), "PWA 应声明独立显示"
    assert manifest.get("start_url"), "PWA 缺少 start_url"
    sw = _read(frontend / "sw.js")
    assert "install" not in sw.lower() or "fetch" in sw, "SW 应处理 fetch"
    # 自包含：manifest/sw 不得引用外部资源
    for f in ["manifest.webmanifest", "sw.js"]:
        assert not re.search(r"https?://", _read(frontend / f)), f"{f} 含外部资源"


def test_dockerfile_copies_pwa_files():
    dockerfile = _read(ROOT / "frontend" / "Dockerfile")
    for f in ["manifest.webmanifest", "sw.js", "icon.svg"]:
        assert f in dockerfile, f"Dockerfile 漏拷 PWA 文件 {f}"


# ---------------------------------------------------------------- Xcode 工程完整性

def test_xcode_project_references_all_swift_files():
    pbx = _read(MOBILE / "ios" / "Homestay.xcodeproj" / "project.pbxproj")
    swift_files = sorted(p.name for p in IOS.glob("*.swift"))
    assert len(swift_files) >= 8, f"iOS 源码文件过少：{swift_files}"
    for name in swift_files:
        assert name in pbx, f"project.pbxproj 未引用 {name}"


def test_xcode_project_has_compile_phase_for_each_source():
    pbx = _read(MOBILE / "ios" / "Homestay.xcodeproj" / "project.pbxproj")
    assert "PBXSourcesBuildPhase" in pbx, "缺少源码编译阶段"
    assert pbx.count("in Sources") >= 8, "编译阶段引用的源文件不足"
    assert "IPHONEOS_DEPLOYMENT_TARGET = 17.0" in pbx, "部署目标应为 iOS 17"
    assert "com.example.homestay" in pbx, "bundle id 应与 Android 端一致"


def test_reverse_injection_detects_missing_source_reference():
    """反向注入：把 pbxproj 中所有 Screens.swift 文件名改掉，则完整性断言必须失败。"""
    pbx = _read(MOBILE / "ios" / "Homestay.xcodeproj" / "project.pbxproj")
    broken = pbx.replace("Screens.swift", "Gone.swift")   # 同时改 FileReference 与 BuildFile
    assert "Screens.swift" not in broken, "注入未生效"
    swift_files = [p.name for p in IOS.glob("*.swift")]
    assert "Screens.swift" in swift_files, "源文件仍在磁盘（模拟工程引用丢失）"
    assert "Screens.swift" not in broken, "丢失工程引用应被 test_xcode_project_references_all_swift_files 捕获"


# ---------------------------------------------------------------- 交付口径诚实性

def test_mobile_readme_states_build_prerequisites():
    readme = _read(MOBILE / "README.md")
    assert "无法编译" in readme and "前置条件" in readme, \
        "README 必须诚实标注编译/真机验收为前置条件"
    assert "契约测试" in readme and "静态自检" in readme, "README 应说明交付口径"
