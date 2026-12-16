"""独立登录页程序化自检：自包含、双模式、回跳安全、凭证处理。"""

import re
from pathlib import Path

LOGIN = Path(__file__).parent.parent / "frontend" / "login.html"
PAIR_TAGS = ["html", "head", "body", "style", "script", "div", "form", "button", "p", "label"]


def test_login_page_exists():
    assert LOGIN.exists(), "frontend/login.html 必须存在"


def test_paired_tags():
    html = LOGIN.read_text(encoding="utf-8")
    for tag in PAIR_TAGS:
        opened = len(re.findall(r"<" + tag + r"\b", html))
        closed = len(re.findall(r"</" + tag + r">", html))
        assert opened == closed, f"<{tag}> 标签不配对: open={opened} close={closed}"


def test_no_external_resources():
    """自包含要求：不得引用外部 CDN/HTTP 资源。"""
    html = LOGIN.read_text(encoding="utf-8")
    urls = re.findall(r"(?:src|href)\s*=\s*[\"'](https?://[^\"']+)[\"']", html)
    assert not urls, f"发现外部资源引用: {urls}"


def test_favicon_is_inline():
    html = LOGIN.read_text(encoding="utf-8")
    assert re.search(r"<link\s+rel=[\"']icon[\"']\s+href=[\"']data:", html), \
        "缺少内联 favicon"


def test_no_template_leftovers():
    html = LOGIN.read_text(encoding="utf-8")
    for token in ["__CSS__", "__JS__", "@@", "TODO_PLACEHOLDER"]:
        assert token not in html, f"发现未替换的模板占位符: {token}"


def test_auth_endpoints_present():
    """登录与注册端点必须存在，表单提交到动态 /api/ + authMode。"""
    html = LOGIN.read_text(encoding="utf-8")
    assert "'/api/' + authMode" in html, "认证端点应随登录/注册模式切换"
    assert "login" in html and "register" in html, "应同时支持登录与注册模式"


def test_dual_mode_tabs():
    """登录/注册页必须有模式切换标签与切换链接。"""
    html = LOGIN.read_text(encoding="utf-8")
    for marker in ["tab-login", "tab-register", "setMode", "switch-link"]:
        assert marker in html, f"缺少双模式切换元素: {marker}"
    assert "param('mode')" in html, "应根据 URL 参数初始化登录/注册模式"


def test_token_and_visitor_credential():
    """成功后写 token、清理旧会话，并在进入时建立游客凭证。"""
    html = LOGIN.read_text(encoding="utf-8")
    assert "homestay_token" in html, "缺少 token 持久化键"
    assert "ensureVisitor" in html and "'/api/visitor'" in html, "应先建立游客凭证以便迁移"
    assert "homestay_chat_session" in html and "removeItem" in html, \
        "身份切换后应清理旧客服会话"


def test_open_redirect_guard():
    """回跳地址必须做白名单校验，防止开放重定向。"""
    html = LOGIN.read_text(encoding="utf-8")
    assert "safeNext" in html, "缺少回跳地址安全校验函数"
    assert "indexOf('//') === 0" in html, "应拒绝协议相对 URL（//evil.com）"
    assert "[a-zA-Z]" in html and "test(value)" in html, "应拒绝带协议的绝对 URL"


def test_credentials_and_api_base():
    """前后端分离：注入 API 基址且跨域携带凭证。"""
    html = LOGIN.read_text(encoding="utf-8")
    assert 'src="/config.js"' in html, "缺少 config.js 引用"
    assert "window.__API_BASE__" in html, "缺少 API 基址全局变量"
    assert "init.credentials = 'include'" in html, "必须携带 HttpOnly 游客 Cookie"


def test_homepage_links_to_login_page():
    """主页入口应跳转独立登录页，不再使用弹窗。"""
    html = (LOGIN.parent / "index.html").read_text(encoding="utf-8")
    assert "login.html?mode=login" in html, "主页登录入口应跳转独立页"
    assert "login.html?mode=register" in html, "主页注册入口应跳转独立页"
    assert "auth-modal" not in html, "主页不应残留登录弹窗"


def test_json_parse_guard_present():
    """API 返回非 JSON 时应给出可读提示，不抛原生解析错误。"""
    for name in ["login.html", "index.html"]:
        html = (LOGIN.parent / name).read_text(encoding="utf-8")
        assert "const nativeJson = resp.json.bind(resp)" in html, \
            f"{name} 缺少 JSON 解析保护"
        assert "application/json" in html and "resp.headers.get('content-type')" in html, \
            f"{name} 未校验响应 content-type"
        assert "后端服务未响应" in html, \
            f"{name} 缺少可读的后端未启动提示"
