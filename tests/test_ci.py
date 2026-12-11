"""CI 配置自检：确保 workflow 结构正确、可触发测试。"""

from pathlib import Path

WORKFLOW = Path(__file__).parent.parent / ".github" / "workflows" / "test.yml"


def test_workflow_exists():
    assert WORKFLOW.exists(), ".github/workflows/test.yml 必须存在"


def test_workflow_triggers():
    content = WORKFLOW.read_text(encoding="utf-8")
    assert "push:" in content, "push 时应触发 CI"
    assert "pull_request:" in content, "PR 时应触发 CI"


def test_workflow_runs_tests():
    content = WORKFLOW.read_text(encoding="utf-8")
    assert "pytest tests/ -q" in content, "CI 必须运行完整测试套件"
    assert "pip install -r requirements.txt" in content, "CI 必须安装依赖"


def test_workflow_python_versions_cover_current():
    content = WORKFLOW.read_text(encoding="utf-8")
    for version in ["3.11", "3.12", "3.13"]:
        assert f'"{version}"' in content, f"CI 应覆盖 Python {version}"


def test_readme_test_count_matches_actual():
    """README 声称的测试数必须与实际收集数一致，防止文档漂移。"""
    import re

    root = Path(__file__).parent.parent
    readme = (root / "README.md").read_text(encoding="utf-8")
    claimed = re.search(r"当前共 (\d+) 项测试", readme)
    assert claimed, "README 缺少测试数量声明"

    actual = 0
    for path in (root / "tests").glob("test_*.py"):
        actual += len(re.findall(r"^def test_", path.read_text(encoding="utf-8"), re.M))
    assert int(claimed.group(1)) == actual, \
        f"README 声明 {claimed.group(1)} 项，实际 {actual} 项——请同步更新"


def test_yaml_basic_structure():
    """无需 PyYAML：用缩进检查关键层级存在。"""
    lines = WORKFLOW.read_text(encoding="utf-8").splitlines()
    assert any(line.startswith("name:") for line in lines)
    assert any(line.startswith("jobs:") for line in lines)
    assert any("runs-on:" in line for line in lines)
