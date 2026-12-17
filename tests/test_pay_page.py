"""收银台页面程序化自检：自包含、标签配对、支付交互与登录守卫。"""

import re
from pathlib import Path

PAY = Path(__file__).parent.parent / "frontend" / "pay.html"
PAIR_TAGS = ["html", "head", "body", "style", "script", "div", "button", "p", "h2", "h3", "a"]


def test_pay_page_exists():
    assert PAY.exists(), "frontend/pay.html 必须存在"


def test_paired_tags():
    html = PAY.read_text(encoding="utf-8")
    for tag in PAIR_TAGS:
        opened = len(re.findall(r"<" + tag + r"\b", html))
        closed = len(re.findall(r"</" + tag + r">", html))
        assert opened == closed, f"<{tag}> 标签不配对: open={opened} close={closed}"


def test_no_external_resources():
    html = PAY.read_text(encoding="utf-8")
    urls = re.findall(r"(?:src|href)\s*=\s*[\"'](https?://[^\"']+)[\"']", html)
    assert not urls, f"发现外部资源引用: {urls}"


def test_favicon_is_inline():
    html = PAY.read_text(encoding="utf-8")
    assert re.search(r"<link\s+rel=[\"']icon[\"']\s+href=[\"']data:", html), "缺少内联 favicon"


def test_no_template_leftovers():
    html = PAY.read_text(encoding="utf-8")
    for token in ["__CSS__", "__JS__", "@@", "TODO_PLACEHOLDER"]:
        assert token not in html, f"发现未替换的模板占位符: {token}"


def test_config_and_fetch_guard():
    html = PAY.read_text(encoding="utf-8")
    assert 'src="/config.js"' in html, "缺少 config.js 引用"
    assert "window.__API_BASE__" in html, "缺少 API 基址全局变量"
    assert "init.credentials = 'include'" in html, "必须携带凭证"
    assert "const nativeJson = resp.json.bind(resp)" in html, "缺少 JSON 解析保护"
    assert "resp.headers.get('content-type')" in html and "后端服务未响应" in html


def test_login_guard_and_token():
    html = PAY.read_text(encoding="utf-8")
    assert "homestay_token" in html, "缺少 token 持久化键"
    assert "login.html?mode=login&next=" in html, "未登录应跳转登录页并回跳收银台"
    assert "if (!getToken())" in html and "goLogin()" in html, "缺少登录守卫"
    assert "authHeaders()" in html and "Bearer " in html, "支付请求必须携带 JWT"


def test_cashier_endpoints_and_mock_actions():
    html = PAY.read_text(encoding="utf-8")
    for marker in [
        "/api/payments/", "payment_no", "hold_expires_at", "countdown",
        "btn-success", "btn-fail", "btn-cancel",
        "模拟支付成功", "模拟支付失败", "取消订单",
        "submitPay", "cancelOrder", "result: result",
        "PAYMENT_STATUS_LABELS", "BOOKING_STATUS_LABELS",
        "open_orders=1", "startCountdown", "startPolling",
    ]:
        assert marker in html, f"收银台缺少元素: {marker}"


def test_mock_cashier_only_when_mock_provider():
    """模拟按钮面板仅在 provider=mock 时展示，真实网关下不暴露模拟支付入口。"""
    html = PAY.read_text(encoding="utf-8")
    assert "data.provider === 'mock'" in html, "应按 provider 判断是否展示模拟收银台"


def test_dockerfile_copies_pay_page():
    dockerfile = (PAY.parent / "Dockerfile").read_text(encoding="utf-8")
    copy_line = next((line for line in dockerfile.splitlines() if "COPY" in line and ".html" in line), "")
    assert "pay.html" in copy_line, f"Dockerfile 未拷贝 pay.html（当前 COPY 行: {copy_line!r}）"
