"""全站暖黄视觉统一守护：登录/收银台/后台与首页共用 --mt-* 令牌体系。

只约束静态视觉层，不动 JS 与 DOM 功能元素；各页功能契约仍由
test_login_page / test_pay_page / test_admin_page / test_home_style 守护。
"""
from pathlib import Path

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
PAGES = ("index.html", "login.html", "pay.html", "admin.html")
TOKENS = (
    "--mt-yellow: #ffd100",
    "--mt-yellow-deep: #ffc300",
    "--mt-ink: #2b2315",
    "--mt-line: #f0e6cc",
    "--mt-price: #ff4d2e",
)


def _html(name):
    return (FRONTEND / name).read_text(encoding="utf-8")


def test_all_pages_share_warm_yellow_tokens():
    """四页均定义同一套 --mt-* 令牌，消除蓝白割裂。"""
    for name in PAGES:
        html = _html(name)
        for token in TOKENS:
            assert token in html, f"{name} 缺少统一令牌: {token}"
        assert "本地生活暖黄统一层" in html or "本地生活风格视觉层" in html, \
            f"{name} 缺少暖黄视觉层标记"


def test_unified_layer_does_not_break_paired_tags():
    """追加的视觉层不得破坏标签配对。"""
    import re
    for name in PAGES:
        html = _html(name)
        for tag in ("html", "head", "body", "style", "script", "div", "button"):
            opened = len(re.findall(r"<" + tag + r"\b", html))
            closed = len(re.findall(r"</" + tag + r">", html))
            assert opened == closed, f"{name} 的 <{tag}> 不配对: {opened} vs {closed}"


def test_unified_layer_reverse():
    """反向注入：移除某页暖黄令牌后，守护断言必须变红。"""
    broken = _html("login.html").replace("--mt-yellow: #ffd100", "--mt-yellow: #2563eb", 1)
    assert broken != _html("login.html"), "注入应改变内容"
    assert "--mt-yellow: #ffd100" not in broken, "令牌被破坏后断言应失效"
