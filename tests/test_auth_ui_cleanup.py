"""首页认证栏与入口清理守护：无安装到桌面按钮、登录后隐藏登录键、普通用户无后台入口。"""
import re
from pathlib import Path

INDEX = Path(__file__).resolve().parent.parent / "frontend" / "index.html"


def _html():
    return INDEX.read_text(encoding="utf-8")


def test_no_install_to_desktop_button():
    """移除显式「安装到桌面」按钮与 beforeinstallprompt 提示逻辑（保留 PWA 离线能力）。"""
    html = _html()
    for marker in ("pwa-install", "promptInstall", "beforeinstallprompt",
                   "deferredInstallPrompt", "安装到桌面"):
        assert marker not in html, f"仍残留安装到桌面入口: {marker}"
    # 离线 Service Worker 与 manifest 仍保留（移动契约要求）
    assert "navigator.serviceWorker.register('/sw.js')" in html
    assert 'href="/manifest.webmanifest"' in html


def test_hidden_attribute_actually_hides():
    """[hidden] 必须用 !important 覆盖 .auth-btn 的 display:inline-block，否则 hidden 失效。"""
    html = _html()
    assert re.search(r"\[hidden\]\s*\{\s*display:\s*none\s*!important", html), \
        "缺少 [hidden]{display:none!important}，auth-btn 的 display 会覆盖 hidden 属性"
    # 规则必须出现在所有 .auth-btn display 定义之后
    assert html.index("[hidden] { display: none !important;") > html.index(".auth-btn {"), \
        "[hidden] 覆盖规则必须在 .auth-btn 之后才能生效"


def test_login_keys_hidden_after_login():
    """登录后隐藏登录/注册键，显示退出键。"""
    html = _html()
    assert "document.getElementById('login-open').hidden = loggedIn;" in html
    assert "document.getElementById('register-open').hidden = loggedIn;" in html
    assert "document.getElementById('logout-btn').hidden = !loggedIn;" in html


def test_admin_entry_hidden_for_normal_user():
    """后台入口仅管理员可见，普通用户 hidden。"""
    html = _html()
    assert "document.getElementById('admin-open').hidden = !loggedIn || !window.__IS_ADMIN__;" in html


def test_cleanup_reverse():
    """反向注入：移除 [hidden] 覆盖规则后，守护断言必须变红。"""
    html = _html()
    broken = html.replace("[hidden] { display: none !important; }", "", 1)
    assert broken != html, "注入应改变内容"
    assert not re.search(r"\[hidden\]\s*\{\s*display:\s*none\s*!important", broken)
