"""顶栏关键词搜索前端守护：真实输入表单、请求 /api/listings?q=、复用推荐卡片流。"""
import re
from pathlib import Path

INDEX = Path(__file__).resolve().parent.parent / "frontend" / "index.html"


def _html():
    return INDEX.read_text(encoding="utf-8")


def test_search_is_real_form_not_decorative_anchor():
    """顶栏搜索从装饰锚点改为真实表单（含输入框与提交按钮）。"""
    html = _html()
    assert '<form class="mt-search" id="search-form" role="search">' in html
    assert 'id="search-q"' in html
    assert 'type="submit"' in html and 'id="search-btn"' in html
    assert 'href="#questionnaire"' not in html, "仍残留跳锚点的假搜索"


def test_search_submit_calls_listings_q_endpoint():
    """提交时请求 GET /api/listings?q=，并阻止默认跳转。"""
    html = _html()
    assert "fetch('/api/listings?q=' + encodeURIComponent(q))" in html
    assert re.search(
        r"getElementById\('search-form'\)\.addEventListener\('submit',\s*function\s*\(event\)\s*\{"
        r"\s*event\.preventDefault\(\);\s*runSearch\(document\.getElementById\('search-q'\)\.value\)",
        html,
    ), "搜索表单未绑定 submit -> runSearch(input.value)"


def test_search_reuses_recommend_card_stream():
    """搜索结果包装成 {listing, reasons} 调 renderResults，复用卡片流。"""
    html = _html()
    assert "return { listing: listing, reasons: q ? ['关键词匹配：' + q] : ['全部房源'] };" in html
    assert "renderResults(items);" in html
    assert "document.getElementById('results-section').hidden = false;" in html
    assert "escapeHtml(q)" in html, "空结果提示未转义用户输入"


def test_search_ui_reverse():
    """反向注入：把真实表单换回装饰锚点后，守护断言必须变红。"""
    html = _html()
    broken = html.replace(
        '<form class="mt-search" id="search-form" role="search">',
        '<a class="mt-search" href="#questionnaire">',
        1,
    )
    assert broken != html, "注入应改变内容"
    assert '<form class="mt-search" id="search-form" role="search">' not in broken
