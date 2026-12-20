"""cover_for_listings 批量查询守护测试。

背景：该函数虽名为批量，原实现是 for 循环逐条查询（40 个房源 = 40 次 SQL，
PG 下约 70ms，占 /api/listings 组装耗时的 90%）。优化后单条 SQL 取全部图片
再在内存按「封面优先、排序号升序、id 升序」取第一张，语义与原逐条 LIMIT 1 等价。
"""

import tempfile
from pathlib import Path

import pytest
from sqlalchemy import text

from app import database


@pytest.fixture
def temp_db(monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", Path(tempfile.mkdtemp()) / "covers.db")
    monkeypatch.setattr(database, "DATABASE_URL", "")
    database._reset_engine()
    database.init_db()
    yield


def _add_image(listing_id, filename, is_cover=0, sort_order=0):
    with database._conn() as conn:
        conn.execute(text(
            "INSERT INTO listing_images (listing_id, filename, width, height, size_bytes, "
            "original_name, is_cover, sort_order, uploaded_by, created_at) "
            "VALUES (:l, :f, 100, 100, 10, :f, :c, :s, 0, 0)"
        ), {"l": listing_id, "f": filename, "c": is_cover, "s": sort_order})


def test_cover_for_listings_uses_single_query(temp_db, monkeypatch):
    """40 个房源只发 1 条 listing_images 查询，而非逐条 40 次。"""
    for lid in range(1, 41):
        _add_image(lid, "img-%d.jpg" % lid, is_cover=1, sort_order=0)

    calls = []
    orig = database._exec

    def counting(conn, sql, params=None):
        s = " ".join(str(sql).split())
        if "listing_images" in s:
            calls.append(s)
        return orig(conn, sql, params)

    monkeypatch.setattr(database, "_exec", counting)
    covers = database.cover_for_listings(list(range(1, 41)))

    assert len(covers) == 40
    assert len(calls) == 1, "应只发 1 条 listing_images 查询，实际 %d 条" % len(calls)
    assert covers[1] == "/uploads/img-1.jpg" and covers[40] == "/uploads/img-40.jpg"


def test_cover_selection_semantics(temp_db):
    """选图规则：封面优先于排序号；同优先级取 sort_order 小、再取 id 小；无图不返回。"""
    # 房源1：均非封面，sort_order 2/1/1 → 同序取 id 小者（a2）
    _add_image(1, "a1.jpg", 0, 2)
    _add_image(1, "a2.jpg", 0, 1)
    _add_image(1, "a3.jpg", 0, 1)
    # 房源2：非封面排前、封面排后 → 封面必须胜出（b2）
    _add_image(2, "b1.jpg", 0, 0)
    _add_image(2, "b2.jpg", 1, 9)
    # 房源3：无图
    # 房源5：多张封面时按 sort_order 取最小（e2）
    _add_image(5, "e1.jpg", 1, 3)
    _add_image(5, "e2.jpg", 1, 1)
    _add_image(5, "e3.jpg", 0, 0)

    covers = database.cover_for_listings([1, 2, 3, 5, 999])
    assert covers == {
        1: "/uploads/a2.jpg",
        2: "/uploads/b2.jpg",
        5: "/uploads/e2.jpg",
    }
    assert database.cover_for_listings([]) == {}
    # 重复 id 不报错、结果一致
    assert database.cover_for_listings([2, 2, 1]) == {
        1: "/uploads/a2.jpg", 2: "/uploads/b2.jpg",
    }


def test_rooms_and_covers_match_separate_functions(temp_db):
    """合并函数与分别调用余量/封面函数结果完全一致（含已占房、无图、未知 id）。"""
    _add_image(1, "a1.jpg", 0, 2)
    _add_image(1, "a2.jpg", 0, 1)
    _add_image(2, "b1.jpg", 0, 0)
    _add_image(2, "b2.jpg", 1, 9)
    database.set_available_rooms(1, 1)  # 房源1 今天余量改为 1
    database.set_available_rooms(2, 0)  # 房源2 今天余量改为 0

    ids = [1, 2, 3, 5, 999]
    rooms, covers = database.rooms_and_covers_for_listings(ids)
    full_rooms = database.get_all_available_rooms()
    assert covers == database.cover_for_listings(ids)
    for lid in ids:
        assert rooms.get(lid, 0) == full_rooms.get(lid, 0), "余量不一致: id=%d" % lid
    assert rooms[1] == 1 and rooms[2] == 0 and rooms[3] == database.INITIAL_ROOMS
    assert 999 not in rooms, "未知 id 不应默认给满房"
    assert database.rooms_and_covers_for_listings([]) == ({}, {})


def test_rooms_and_covers_single_init_db(temp_db, monkeypatch):
    """合并函数一次请求只调用一次 init_db（原分别调用会调用两次）。"""
    calls = []
    orig = database.init_db

    def counting():
        calls.append(1)
        return orig()

    monkeypatch.setattr(database, "init_db", counting)
    database.rooms_and_covers_for_listings([1, 2, 3])
    assert len(calls) == 1, "应只调用一次 init_db，实际 %d 次" % len(calls)
