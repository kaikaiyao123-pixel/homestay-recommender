"""管理后台 admin.html 程序化自检：自包含、权限守卫、图片管理操作与反向注入。"""

import re
from pathlib import Path

FRONTEND = Path(__file__).parent.parent / "frontend"
ADMIN = FRONTEND / "admin.html"
PAIR_TAGS = ["html", "head", "body", "style", "script", "header", "main", "aside", "section", "div", "p", "button", "h1", "h2", "span"]


def _external(urls_text: str) -> list[str]:
    return re.findall(r"https?://[^\s\"'<>]+", urls_text)


def test_admin_page_exists():
    assert ADMIN.exists(), "frontend/admin.html 必须存在"


def test_paired_tags():
    html = ADMIN.read_text(encoding="utf-8")
    for tag in PAIR_TAGS:
        opened = len(re.findall(r"<" + tag + r"\b", html))
        closed = len(re.findall(r"</" + tag + r">", html))
        assert opened == closed, f"<{tag}> 标签不配对: open={opened} close={closed}"


def test_no_external_resources():
    """零外部依赖：只允许本地 config.js 与内联 data URI favicon。"""
    html = ADMIN.read_text(encoding="utf-8")
    urls = _external(html)
    bad = [u for u in urls if not u.startswith("http://www.w3.org/2000/svg")]
    assert not bad, f"发现未授权外部资源: {bad}"
    assert 'src="/config.js"' in html, "缺少 API 基址配置注入"


def test_external_resource_guard_reverse():
    """反向注入：插入外部 CDN 必须被同一检查捕获（防止空自检）。"""
    html = ADMIN.read_text(encoding="utf-8")
    injected = html.replace("</head>", '<script src="https://cdn.example.com/admin.js"></script></head>', 1)
    assert [u for u in _external(injected) if not u.startswith("http://www.w3.org/2000/svg")], \
        "外部 CDN 注入应被捕获"


def test_favicon_is_inline():
    html = ADMIN.read_text(encoding="utf-8")
    assert re.search(r"<link\s+rel=[\"']icon[\"']\s+href=[\"']data:", html), "缺少内联 favicon"


def test_no_template_leftovers():
    html = ADMIN.read_text(encoding="utf-8")
    for token in ["__CSS__", "__JS__", "@@", "TODO_PLACEHOLDER"]:
        assert token not in html, f"发现模板占位符残留: {token}"


def test_admin_guard_and_login_redirect():
    """未登录跳登录页；/api/me 返回非管理员时不得继续管理操作。"""
    html = ADMIN.read_text(encoding="utf-8")
    assert "homestay_token" in html and "authHeaders" in html
    assert "login.html?mode=login&next=" in html, "未登录应跳转登录页并带回跳地址"
    assert "/api/me" in html and "me.is_admin" in html, "必须校验管理员角色"
    assert "不是管理员" in html and "index.html" in html


def test_image_management_endpoints_present():
    html = ADMIN.read_text(encoding="utf-8")
    for marker in [
        "/api/admin/listings", "/api/admin/listings/' + currentListing.id + '/images",
        "/api/admin/listings/' + currentListing.id + '/images/order",
        "/api/admin/images/' + id", "FormData", "form.append('files'",
        "data-img-op=\"up\"", "data-img-op=\"down\"", "data-img-op=\"cover\"",
        "data-img-op=\"delete\"", "uploadFiles", "setCover", "moveImage", "removeImage",
        "showNotice", "placeholder",
    ]:
        assert marker in html, f"缺少管理后台元素: {marker}"
    assert "method: 'PATCH'" in html and "method: 'PUT'" in html and "method: 'DELETE'" in html


def test_upload_client_validation():
    html = ADMIN.read_text(encoding="utf-8")
    assert "5 * 1024 * 1024" in html, "前端应先校验 5MB 限制"
    assert "files.length > 10" in html, "前端应限制单次 10 张"
    assert "image/webp" in html and "accept=" in html, "文件选择器应限制图片类型"


def test_dockerfile_copies_admin_page():
    copy_line = next(
        (line for line in (FRONTEND / "Dockerfile").read_text(encoding="utf-8").splitlines()
         if "COPY" in line and ".html" in line), ""
    )
    html_files = sorted(p.name for p in FRONTEND.glob("*.html"))
    for name in html_files:
        assert name in copy_line, f"Dockerfile 未拷贝 {name}"


def test_homepage_admin_entry_and_image_fallback():
    """主页：仅管理员可见后台入口；封面图与图集、SVG 回退齐备。"""
    html = (FRONTEND / "index.html").read_text(encoding="utf-8")
    for marker in [
        'id="admin-open"', "window.__IS_ADMIN__", "coverHtml(", "galleryHtml(",
        "bindGallery(", "data-photo-fallback", "card-photo", "gallery-thumbs",
        ".is_admin",
    ]:
        assert marker in html, f"主页缺少图片展示/管理员入口元素: {marker}"
    assert "coverHtml(listing.cover_url" in html, "推荐卡片应使用封面图"
    assert "coverHtml(order.cover_url" in html, "订单卡片应使用封面图"
    assert "coverHtml(item.cover_url" in html, "地图卡片应使用封面图"
    assert "galleryHtml(listing.images" in html, "详情弹窗应使用图集"
    assert "illustrationFor(tags)" in html, "图片加载失败应回退 SVG 插画"


def test_ops_multiview_navigation():
    """完整运营后台：左侧导航 + 右侧多视图，切换时按视图加载数据。"""
    html = ADMIN.read_text(encoding="utf-8")
    for name in ["overview", "listings", "orders", "finance", "users", "content", "settings"]:
        assert 'data-view="' + name + '"' in html, f"缺少导航项: {name}"
        assert 'id="view-' + name + '"' in html, f"缺少视图容器: {name}"
    assert "VIEW_LOADERS" in html and "async function setView" in html, "缺少视图切换与懒加载"
    assert "class=\"nav-item" in html and "nav-pane" in html, "缺少左侧导航样式"


def test_ops_endpoints_present():
    """后台调用全部运营端点，且与后端路径一致。"""
    html = ADMIN.read_text(encoding="utf-8")
    for marker in [
        "/api/admin/overview", "/api/admin/trends?days=14", "/api/admin/alerts",
        "/api/admin/listings/' + currentListing.id",
        "/api/admin/listings/' + currentListing.id + '/inventory",
        "/api/admin/orders?", "/api/admin/orders/' + id",
        "/api/admin/payments?", "/api/admin/finance/summary",
        "/api/admin/users?", "/api/admin/users/' + id",
        "/api/admin/feedback", "/api/admin/chat/sessions",
        "/api/admin/settings", "/api/admin/audit-log",
        "jsonOptions('PATCH'", "jsonOptions('PUT'", "jsonOptions('POST'",
    ]:
        assert marker in html, f"缺少运营端点调用: {marker}"


def test_ops_role_levels_and_chart():
    """角色分级控制写操作；趋势图为内联 SVG，不引入图表库。"""
    html = ADMIN.read_text(encoding="utf-8")
    assert "ROLE_LEVEL" in html and "canWrite()" in html and "canAdmin()" in html
    assert "if (!canAdmin())" in html and "if (!canWrite())" in html
    assert "trendSvg" in html and "<svg viewBox=" in html, "趋势图应为内联 SVG"
    for forbidden in ["chart.js", "Chart(", "cdn.jsdelivr", "echarts"]:
        assert forbidden.lower() not in html.lower(), f"不得引入图表库: {forbidden}"


def test_ops_navigation_guard_reverse():
    """反向注入：删除任一视图容器后自检必须失败（证明断言有效）。"""
    html = ADMIN.read_text(encoding="utf-8")
    broken = html.replace('id="view-finance"', 'id="view-missing"', 1)
    assert 'id="view-finance"' not in broken, "注入未生效"
    assert 'id="view-finance"' in html, "完整页面应包含财务视图"
