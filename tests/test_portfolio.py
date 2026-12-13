"""作品集展示页交付物自检。"""

import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from build_portfolio import SECTIONS, build_doc, check, reverse_test  # noqa: E402

PORTFOLIO = ROOT / "docs" / "portfolio.html"
PREVIEW = ROOT / "docs" / "portfolio-preview.png"


def test_generated_file_exists():
    assert PORTFOLIO.exists(), "docs/portfolio.html 必须存在"
    assert PREVIEW.exists(), "docs/portfolio-preview.png 必须存在"


def test_checker_passes_on_generated_doc():
    assert check(build_doc()) == [], "生成的文档必须通过自检"


def test_checker_catches_injected_errors():
    """反向测试：确认自检不是永远通过的空壳。"""
    assert reverse_test() == 0


def test_all_sections_present():
    doc = PORTFOLIO.read_text(encoding="utf-8")
    for sid, title in SECTIONS:
        assert 'id="%s"' % sid in doc, "缺少章节: %s" % sid
        assert 'href="#%s"' % sid in doc, "目录缺少锚点: %s" % sid
        assert title in doc, "缺少章节标题: %s" % title


def test_self_contained():
    """展示页必须零外部依赖，且内嵌验收截图。"""
    import re

    doc = PORTFOLIO.read_text(encoding="utf-8")
    assert not re.findall(r'(?:src|href)\s*=\s*["\']https?://', doc), "不得引用外部资源"
    assert "data:image/png;base64," in doc, "验收截图必须内嵌"
    assert len(doc) > 50000, "文档体积异常，截图可能未内嵌"
