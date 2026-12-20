"""用户端首页「本地生活风格」守护（暖黄主色 + 分类金刚区 + 卡片流）。

只约束静态视觉层与交互契约，不改 JS 逻辑字符串；地图合规、登录守卫、防闪烁
仍由 test_frontend / test_role_home 守护。
"""
from pathlib import Path

INDEX = Path(__file__).resolve().parent.parent / "frontend" / "index.html"


def _html():
    return INDEX.read_text(encoding="utf-8")


def test_warm_yellow_theme_tokens():
    """暖黄主色与深棕文字令牌存在。"""
    html = _html()
    for token in ("--mt-yellow: #ffd100", "--mt-ink: #2b2315", "--mt-price: #ff4d2e"):
        assert token in html, f"缺少本地生活风格令牌: {token}"
    assert "本地生活风格视觉层" in html, "缺少风格层标记"


def test_kingkong_categories_present():
    """金刚区 8 个分类入口，均为真实标签且带内联 SVG。"""
    html = _html()
    assert 'class="kingkong"' in html and 'id="kingkong"' in html
    for tag in ("海景", "湖景", "山景", "设计感", "亲子", "星空", "温泉", "古城"):
        assert f'data-tag="{tag}"' in html, f"缺少金刚区分类: {tag}"
    assert html.count('class="kk-item"') == 8, "金刚区应有 8 个分类"
    # 图标必须是内联 SVG（零外部依赖）
    assert html.count('class="kk-icon"') == 8
    assert "<svg" in html


def test_kingkong_links_to_existing_chips():
    """金刚区点击联动同名 chip，复用现有逻辑而非另起状态。"""
    html = _html()
    assert "function bindKingkong()" in html
    assert "getAttribute('data-tag')" in html
    assert "#tag-chips .chip" in html, "联动应查找现有 chip"
    assert "chips[i].click()" in html, "应复用 chip 的 click 逻辑"
    assert "classList.toggle('active'" in html, "金刚区高亮应与 chip 同步"


def test_card_flow_style_present():
    """卡片流本地生活风格样式：橙色价格、圆角、hover 抬升。"""
    html = _html()
    for marker in (".card:hover", "translateY(-3px)", ".price { color: var(--mt-price)",
                   ".book-btn", "border-radius: var(--mt-radius)"):
        assert marker in html, f"缺少卡片流样式: {marker}"


def test_anti_flash_preserved():
    """风格改造未移除首屏防闪烁样式。"""
    html = _html()
    assert '<body class="booting">' in html
    assert "body.booting" in html and "opacity: 0" in html


def test_map_compliance_not_broken():
    """风格改造未引入未授权地图源或自定义地图样式。"""
    html = _html().lower()
    for forbidden in ("googleapis.com/maps", "maps.google", "openstreetmap",
                      "leaflet", "mapbox", "amap.com", "tianditu", "mapstyleid"):
        assert forbidden not in html, f"不得引入未授权地图源: {forbidden}"
    assert "#map { width: 100%; height: 480px" in _html(), "地图容器固定高度被破坏"


def test_no_brand_logo_or_trademark():
    """只借鉴通用视觉语言，不含美团品牌 logo/商标文字。"""
    html = _html()
    for banned in ("美团", "meituan", "大众点评", "dianping"):
        assert banned not in html.lower(), f"不得出现品牌商标: {banned}"


def test_reverse_injection_detects_missing_kingkong():
    """反向注入：移除金刚区应被本测试捕获。"""
    html = _html()
    mutated = html.replace('class="kingkong"', 'class="kk-removed"', 1)
    assert mutated != html, "注入未生效"
    assert 'class="kingkong"' not in mutated, "注入后标记仍在，自检形同虚设"
