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
