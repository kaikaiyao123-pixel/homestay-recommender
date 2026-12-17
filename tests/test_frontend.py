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
    """主页登录注册入口跳转到独立页，退出与认证头仍在本页。"""
    html = INDEX.read_text(encoding="utf-8")
    for marker in ["login-open", "register-open", "logout-btn", "authHeaders"]:
        assert marker in html, f"缺少认证 UI 元素: {marker}"
    # 登录/注册入口跳转到独立登录页，通过 mode 参数区分两种模式
    assert "login.html?mode=login" in html, "登录入口应跳转独立登录页"
    assert "login.html?mode=register" in html, "注册入口应跳转独立登录页"
    # 弹窗与页内表单已迁移，主页不应再残留旧实现
    assert "auth-modal" not in html, "主页不应残留登录弹窗"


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


def test_api_base_bridge_for_separation():
    """前后端分离配置：config.js 可注入 API 基址，fetch 包装自动加前缀。"""
    html = INDEX.read_text(encoding="utf-8")
    assert 'src="/config.js"' in html, "缺少注入 API 基址的 config.js 引用"
    assert "window.__API_BASE__" in html, "缺少 API 基址全局变量"
    assert "window.fetch" in html and "API_BASE + input" in html, \
        "必须通过包裹 fetch 为 /api/ 相对路径自动加后端前缀"
    config = INDEX.parent / "config.js"
    assert config.exists(), "缺少默认 config.js（单端口同源时 API 基址为空）"
    assert "window.__API_BASE__ = ''" in config.read_text(encoding="utf-8"), \
        "默认 config.js 的 API 基址应为空串（同源）"


def test_separation_deploy_files_exist():
    """前后端分离 + PostgreSQL 部署配置文件齐备。"""
    root = INDEX.parent.parent
    for name in [
        "docker-compose.yml", "backend.Dockerfile", ".dockerignore",
        ".env.example", "frontend/Dockerfile", "frontend/nginx.conf",
        "frontend/docker-entrypoint.sh",
    ]:
        assert (root / name).exists(), f"缺少部署配置: {name}"
    compose = (root / "docker-compose.yml").read_text(encoding="utf-8")
    for marker in ["postgres:16-alpine", "pgdata", "DATABASE_URL", "CORS_ORIGINS", "SERVE_FRONTEND"]:
        assert marker in compose, f"docker-compose.yml 缺少关键配置: {marker}"


def test_orders_center_ui_present():
    """主页订单中心：入口按钮、订单面板、分页、以及订单接口调用。"""
    html = INDEX.read_text(encoding="utf-8")
    for marker in [
        "orders-open", "orders-section", "order-list", "orders-pager",
        "orders-prev", "orders-next", "/api/orders?limit=", "/api/orders/stats",
        "我的订单",
    ]:
        assert marker in html, f"缺少订单中心元素: {marker}"
    # 订单读写两端身份必须一致：订单请求须携带 client_id，否则无凭证时
    # 预订记在 client-xxx、订单却查 anonymous，出现"预订后看不到订单"。
    assert "/api/orders/stats?client_id=" in html, "订单统计请求缺少 client_id"
    orders_call = html[html.index("/api/orders?limit="):html.index("/api/orders?limit=") + 160]
    assert "encodeURIComponent(getClientId())" in orders_call, "订单列表请求缺少 client_id"


def test_forced_login_guard():
    """强制登录：未登录跳转登录页、401 清理凭证并跳转、不再有游客模式。"""
    html = INDEX.read_text(encoding="utf-8")
    assert "游客模式" not in html, "已取消游客模式，主页不应再出现「游客模式」文案"
    assert "ensureVisitor" not in html and "'/api/visitor'" not in html, \
        "已取消游客模式，主页不应再自动申请游客凭证"
    assert "function goLogin" in html, "缺少统一跳转登录页的函数"
    assert "login.html?mode=login&next=" in html, "未登录应跳转登录页并携带回跳地址"
    assert "resp.status === 401" in html, "接口返回 401 时应清理 token 并跳转登录页"
    # 启动时未登录直接跳转，不再以游客身份加载数据
    assert "if (!getToken()) { goLogin(); return; }" in html, \
        "bootstrap 应在无 token 时直接跳转登录页"
    # 退出后也应跳转登录页，不再停留为游客
    logout = html[html.index("logout-btn').addEventListener"):]
    assert "goLogin()" in logout[:400], "退出登录后应跳转登录页"


def test_multiday_booking_and_order_actions_ui():
    """多日预订与入住/退房 UI：日期区间、余量/总价、状态与操作按钮。"""
    html = INDEX.read_text(encoding="utf-8")
    for marker in [
        "check-in", "check-out", "refreshAvailability", "/availability?check_in=",
        "idempotency_key", "stay-total", "nightsBetween",
        "ORDER_STATUS_LABELS", "can_check_in", "can_check_out", "can_cancel",
        "data-order-action", "showOrderDetail", "runOrderAction",
        "can_pay", "goPay", "hold_expires_at", "PAYMENT_STATUS_LABELS",
    ]:
        assert marker in html, f"缺少多日预订/订单操作元素: {marker}"
    # 订单列表与统计请求必须携带登录凭证，否则强制登录后查不到本人订单
    orders_call = html[html.index("/api/orders?limit="):html.index("/api/orders?limit=") + 200]
    assert "headers: authHeaders()" in orders_call, "订单列表请求缺少认证头"
    stats_call = html[html.index("/api/orders/stats?client_id="):html.index("/api/orders/stats?client_id=") + 160]
    assert "headers: authHeaders()" in stats_call, "订单统计请求缺少认证头"


def test_payment_ui_present():
    """在线支付 UI：下单跳收银台、订单中心待支付入口与退款提示。"""
    html = INDEX.read_text(encoding="utf-8")
    for marker in [
        "pay.html?payment_no=", "data.pay_url", "去支付",
        'data-order-action="pay"', "取消订单（退款）", "order-hold",
        "请在 ", "open_orders", "PAY_EVENT_LABELS",
    ]:
        assert marker in html, f"缺少在线支付 UI 元素: {marker}"
    # 下单成功后必须跳转收银台，不再直接提示「预订成功」
    assert "预订成功！是否查看我的订单？" not in html, "下单后应进入收银台完成支付"
