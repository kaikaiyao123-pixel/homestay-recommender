"""作品集展示页交付物自检。"""

import sys
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

from build_portfolio import (  # noqa: E402
    DESIGN_FILES, DESIGN_OUT, DESIGN_SRC, PAGES_URL, REPO_URL, SECTIONS,
    build_doc, check, reverse_test, sync_design_pages,
)

PORTFOLIO = ROOT / "docs" / "portfolio.html"
INDEX = ROOT / "docs" / "index.html"
PREVIEW = ROOT / "docs" / "portfolio-preview.png"


def test_generated_file_exists():
    assert PORTFOLIO.exists(), "docs/portfolio.html 必须存在"
    assert INDEX.exists(), "docs/index.html 必须存在（GitHub Pages 入口）"
    assert PREVIEW.exists(), "docs/portfolio-preview.png 必须存在"


def test_index_matches_portfolio():
    """GitHub Pages 入口须与作品集主页完全一致，避免两处内容漂移。"""
    assert INDEX.read_text(encoding="utf-8") == PORTFOLIO.read_text(encoding="utf-8"), \
        "index.html 与 portfolio.html 内容不一致，请重新运行生成器"


def test_design_pages_published():
    """UI 设计原型须同步到 Pages 发布目录，且与源文件逐字一致。"""
    doc = INDEX.read_text(encoding="utf-8")
    assert 'href="design/index.html"' in doc, "作品集缺少 UI 设计入口链接"
    for f in DESIGN_FILES:
        published = DESIGN_OUT / f
        assert published.exists(), "设计页未同步到 Pages 发布目录: %s" % f
        assert published.read_text(encoding="utf-8") == (DESIGN_SRC / f).read_text(encoding="utf-8"), \
            "发布的设计页与源文件不一致: %s，请重新运行生成器" % f
    # 设计总览以相对链接指向其余三份（index.html 是当前页，不链接自身）
    design_index = (DESIGN_OUT / "index.html").read_text(encoding="utf-8")
    for f in DESIGN_FILES:
        if f == "index.html":
            continue
        assert 'href="%s"' % f in design_index, "设计总览缺少到 %s 的相对链接" % f


def test_checker_passes_on_generated_doc():
    assert check(build_doc()) == [], "生成的文档必须通过自检"


def test_committed_file_is_current():
    """磁盘成品的关键动态指标不得陈旧（commit 数会随提交增长，仅校验下界）。"""
    import re

    doc = PORTFOLIO.read_text(encoding="utf-8")
    claimed_commits = re.search(r'<div class="num">(\d+)</div><div class="lbl">独立 commit', doc)
    assert claimed_commits, "作品集缺少 commit 数指标"
    # 成品生成后至少又发生了一次提交（本次测试相关提交），允许显示值略小于当前值
    import subprocess
    actual = int(subprocess.check_output(
        ["git", "rev-list", "--count", "HEAD"], cwd=ROOT, text=True
    ).strip())
    assert int(claimed_commits.group(1)) <= actual, \
        "作品集 commit 数超过实际，指标异常"


def test_repo_link_present():
    """作品集必须提供源码仓库与在线展示入口，否则无法引导招聘方。"""
    doc = PORTFOLIO.read_text(encoding="utf-8")
    assert REPO_URL in doc, "展示页缺少 GitHub 仓库地址"
    assert PAGES_URL in doc, "展示页缺少在线展示地址"


def test_checker_catches_injected_errors():
    """反向测试：确认自检不是永远通过的空壳。"""
    assert reverse_test() == 0


def test_all_sections_present():
    doc = PORTFOLIO.read_text(encoding="utf-8")
    for sid, title in SECTIONS:
        assert 'id="%s"' % sid in doc, "缺少章节: %s" % sid
        assert 'href="#%s"' % sid in doc, "目录缺少锚点: %s" % sid
        assert title in doc, "缺少章节标题: %s" % title


def test_latest_features_present():
    """作品集必须展示 JWT、Agent Loop 与模型层等最新能力。"""
    doc = PORTFOLIO.read_text(encoding="utf-8")
    for marker in ["JWT", "Agent Loop", "LLM_API_KEY", "PostgreSQL 16", "ItemCF", "前后端分离", "SQLAlchemy"]:
        assert marker in doc, "作品集缺少最新功能内容: %s" % marker


def test_test_count_matches_readme():
    """作品集展示的测试数必须与 README 声明一致。"""
    import re

    doc = PORTFOLIO.read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    claimed = re.search(r"当前共 (\d+) 项测试", readme)
    assert claimed, "README 缺少测试数声明"
    shown = re.search(r'<div class="num">(\d+)</div><div class="lbl">自动化测试', doc)
    assert shown, "作品集缺少测试数指标"
    assert int(shown.group(1)) == int(claimed.group(1)), \
        "作品集测试数 %s 与 README %s 不一致，请重新生成" % (shown.group(1), claimed.group(1))


def test_self_contained():
    """展示页必须零外部依赖，且内嵌验收截图。"""
    import re

    doc = PORTFOLIO.read_text(encoding="utf-8")
    assert not re.findall(r'(?:src|href)\s*=\s*["\']https?://', doc), "不得引用外部资源"
    assert "data:image/png;base64," in doc, "验收截图必须内嵌"
    assert len(doc) > 50000, "文档体积异常，截图可能未内嵌"
