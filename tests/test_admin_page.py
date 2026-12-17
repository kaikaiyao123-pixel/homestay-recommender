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
