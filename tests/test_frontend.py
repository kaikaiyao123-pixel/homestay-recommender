"""前端交付物程序化自检：标签配对、零外部依赖、关键 API 引用。"""

import re
from pathlib import Path

INDEX = Path(__file__).parent.parent / "frontend" / "index.html"
PAIR_TAGS = ["html", "head", "body", "style", "script", "main", "header", "section", "form", "article", "div"]


def test_file_exists():
    assert INDEX.exists(), "frontend/index.html 必须存在"


def test_paired_tags():
    html = INDEX.read_text(encoding="utf-8")
    for tag in PAIR_TAGS:
        opened = len(re.findall(r"<" + tag + r"\b", html))
        closed = len(re.findall(r"</" + tag + r">", html))
        assert opened == closed, f"<{tag}> 标签不配对: open={opened} close={closed}"


def test_no_external_resources():
    """自包含要求：不得引用外部 CDN/HTTP 资源。"""
    html = INDEX.read_text(encoding="utf-8")
    urls = re.findall(r"(?:src|href)\s*=\s*[\"'](https?://[^\"']+)[\"']", html)
    assert not urls, f"发现外部资源引用: {urls}"


def test_favicon_is_inline():
    """favicon 必须内联（data URI），避免浏览器请求 /favicon.ico 产生 404。"""
    html = INDEX.read_text(encoding="utf-8")
    assert re.search(r"<link\s+rel=[\"']icon[\"']\s+href=[\"']data:", html), \
        "缺少内联 favicon，浏览器会请求 /favicon.ico 导致 404"


def test_no_template_leftovers():
    html = INDEX.read_text(encoding="utf-8")
    for token in ["__CSS__", "__JS__", "@@", "TODO_PLACEHOLDER"]:
        assert token not in html, f"发现未替换的模板占位符: {token}"


def test_required_api_endpoints():
    html = INDEX.read_text(encoding="utf-8")
    for endpoint in ["/api/tags", "/api/destinations", "/api/recommend", "/api/feedback", "/api/listings"]:
        assert endpoint in html, f"页面缺少对 {endpoint} 的调用"


def test_client_id_generated_and_reused():
    """前端必须生成并持久化用户标识，保证刷新后身份不变。"""
    html = INDEX.read_text(encoding="utf-8")
    assert "homestay_client_id" in html, "缺少持久化的用户标识键"
    assert "getClientId" in html, "缺少 getClientId 生成函数"
    assert "localStorage.getItem" in html and "localStorage.setItem" in html, \
        "用户标识必须写入并从本地存储读取"


def test_client_id_sent_in_requests():
    """推荐与反馈请求都必须携带 client_id（认证请求可额外携带用于迁移）。"""
    html = INDEX.read_text(encoding="utf-8")
    assert html.count("client_id: getClientId()") >= 2, \
        "推荐与反馈请求都应携带 client_id"


def test_jwt_token_sent_in_requests():
    """登录后的请求必须携带 Authorization 头，否则服务端无法识别身份。"""
    html = INDEX.read_text(encoding="utf-8")
    assert "homestay_token" in html, "缺少 token 持久化键"
    assert "authHeaders" in html, "缺少构造认证请求头的函数"
    assert "Bearer " in html, "Authorization 头必须使用 Bearer 方案"
    # 推荐、反馈、历史反馈三处都应带上认证头
    assert html.count("authHeaders()") >= 3, \
        "推荐与反馈相关请求都应携带认证头"


def test_auth_ui_present():
    """登录注册入口与表单必须存在。"""
    html = INDEX.read_text(encoding="utf-8")
    for marker in ["login-open", "register-open", "logout-btn", "auth-form", "auth-modal", "authHeaders"]:
        assert marker in html, f"缺少认证 UI 元素: {marker}"
    # 登录注册共用动态端点 /api/ + authMode（login/register）
    assert "'/api/' + authMode" in html, "认证请求端点应随登录/注册模式切换"


def test_chat_ui_present():
    """悬浮客服图标、聊天面板与对话交互元素必须存在。"""
    html = INDEX.read_text(encoding="utf-8")
    for marker in [
        "chat-fab", "chat-panel", "chat-msgs", "chat-form", "chat-input",
        "chat-quick", "chatSessionId", "/api/chat", "/api/chat/history",
        "appendChatBubble", "sendChatMessage", "restoreChatHistory",
    ]:
        assert marker in html, f"缺少客服 UI 元素: {marker}"
    # 图标必须是内联 SVG，保持零外部依赖
    assert 'class="chat-fab"' in html and "<svg" in html, "客服图标应为内联 SVG"


def test_booking_ui_present():
    """余量展示与预订交互元素必须存在。"""
    html = INDEX.read_text(encoding="utf-8")
    for marker in [
        "/api/bookings", "available_rooms", "book-btn",
        "data-book-id", "room-num", "预订一间", "剩余 ", "已订完",
    ]:
        assert marker in html, f"缺少预订 UI 元素: {marker}"


def test_agent_mode_present():
    """AI 深度推荐入口、端点与决策轨迹展示区必须存在。"""
    html = INDEX.read_text(encoding="utf-8")
    for marker in [
        "ai-submit-btn",
        "/api/recommend-agent",
        "agent-panel",
        "renderAgentTrace",
        "agent_trace",
    ]:
        assert marker in html, f"缺少 Agent 模式元素: {marker}"


def test_svg_illustrations_inline():
    """房源插画必须内联 SVG，覆盖多种场景，保持零外部依赖。"""
    html = INDEX.read_text(encoding="utf-8")
    assert "illustrationFor" in html, "缺少插画生成函数"
    for scene in ["seaScene", "lakeScene", "mountainScene", "oldTownScene", "springScene", "countryScene", "defaultScene"]:
        assert scene in html, f"缺少插画场景: {scene}"
    assert 'viewBox="0 0 280 120"' in html, "插画 SVG viewBox 不一致"


def test_feedback_state_synced_from_history():
    """刷新后应根据历史反馈初始化按钮状态。"""
    html = INDEX.read_text(encoding="utf-8")
    assert "loadUserFeedback" in html, "缺少加载历史反馈的函数"
    assert "applyFeedbackState" in html, "缺少根据历史反馈初始化按钮状态的函数"
    assert "/api/feedback?client_id=" in html, "缺少按用户查询历史反馈的请求"
    assert "userFeedback = await loadUserFeedback()" in html, \
        "渲染推荐前必须先加载该用户的历史反馈"
