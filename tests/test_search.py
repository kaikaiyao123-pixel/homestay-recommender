"""顶栏关键词搜索后端守护：GET /api/listings?q= 子串匹配、分词 AND、大小写不敏感与组合筛选。"""
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import app

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "app" / "main.py"
CLIENT = TestClient(app)


def _listings(**params):
    resp = CLIENT.get("/api/listings", params=params)
    assert resp.status_code == 200
    return resp.json()


def test_q_matches_all_searchable_fields():
    """关键词覆盖 title / location / description / tags 四个字段。"""
    # title 专属词
    by_title = _listings(q="白族院落")
    assert [x["title"] for x in by_title] == ["洱海边白族院落"]
    # location 专属词
    by_loc = _listings(q="才村")
    assert [x["title"] for x in by_loc] == ["洱海边白族院落"]
    # description 专属词
    by_desc = _listings(q="生态廊道")
    assert [x["title"] for x in by_desc] == ["洱海边白族院落"]
    # tags 专属词
    by_tag = _listings(q="可做饭")
    assert by_tag and all("可做饭" in x["tags"] for x in by_tag)


def test_q_multi_term_and():
    """空格分词后各词 AND 命中，顺序无关。"""
    a = _listings(q="大理 文艺")
    b = _listings(q="文艺 大理")
    assert [x["id"] for x in a] == [x["id"] for x in b]
    assert {"洱海边白族院落", "古城文艺 loft"} <= {x["title"] for x in a}
    # 两个词各自有房源，但无房源同时命中 → 空
    assert _listings(q="大理 海景") == []


def test_q_case_insensitive():
    """英文关键词大小写不敏感。"""
    low = [x["id"] for x in _listings(q="loft")]
    up = [x["id"] for x in _listings(q="LOFT")]
    mixed = [x["id"] for x in _listings(q="Loft")]
    assert low and low == up == mixed


def test_q_empty_or_whitespace_returns_all():
    """空串 / 纯空格等价于不筛选，返回全部房源。"""
    full = _listings()
    assert len(full) == 40
    assert _listings(q="") == full
    assert _listings(q="   ") == full


def test_q_combines_with_destination_and_tag():
    """q 与原有 destination / tag 筛选可叠加。"""
    dest_q = _listings(destination="大理", q="文艺")
    assert dest_q and all(x["location"].startswith("大理") for x in dest_q)
    tag_q = _listings(tag="海景", q="鼓浪屿")
    assert [x["title"] for x in tag_q] == ["鼓浪屿海景老别墅"]
    assert _listings(destination="大理", tag="海景", q="文艺") == []


def test_q_results_keep_availability_and_cover_fields():
    """搜索结果复用推荐卡片流，必须带实时余量与封面字段。"""
    items = _listings(q="海景")
    assert items
    for item in items:
        assert isinstance(item["available_rooms"], int)
        assert "cover_url" in item
        assert "tags" in item


def test_search_query_logic_present_in_source():
    """源码守护：q 参数与 AND 匹配逻辑存在（防止被静默回退成假搜索）。"""
    src = MAIN.read_text(encoding="utf-8")
    assert 'q: str = ""' in src
    assert "all(term in _search_text(item) for term in terms)" in src


def test_search_reverse_injection():
    """反向注入：把 AND 匹配换成 True 后，源码守护断言必须变红。"""
    src = MAIN.read_text(encoding="utf-8")
    needle = "all(term in _search_text(item) for term in terms)"
    broken = src.replace(needle, "True", 1)
    assert broken != src, "注入应改变内容"
    assert needle not in broken
