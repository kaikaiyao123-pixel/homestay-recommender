"""orders 列表 N+1 修复守护测试。

背景：优化前 _order_item_from_row 对每行订单调用 cover_for_listings([单个id])
和 get_listing_by_id（后者每次重建 overrides），20 条订单 = 40 次重复查询，
PG 下逐行组装约 203ms。优化后 get_orders 一次批量取封面与房源再传入。
本文件守护"列表只批量取一次"这个不变量，并防详情接口回退行为被破坏。
"""

import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import database, main
from app.main import app


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", Path(tempfile.mkdtemp()) / "orders_n1.db")
    monkeypatch.setattr(database, "DATABASE_URL", "")
    database._reset_engine()
    with TestClient(app) as c:
        yield c


def _seed_orders(n=5):
    """直接插入 n 条不同房源的订单，绕过预订流程。"""
    from sqlalchemy import text
    with database._conn() as conn:
        for i in range(n):
            conn.execute(text(
                "INSERT INTO bookings (listing_id, client_id, created_at, check_in, check_out, "
                "nights, rooms, guests, unit_price, total_price, status, code) "
                "VALUES (:lid, :cid, :ts, :ci, :co, 2, 1, 2, 500, 1000, 'confirmed', :code)"
            ), {
                "lid": (i % 40) + 1, "cid": "n1-user", "ts": 1700000000000000000 + i,
                "ci": "2030-01-01", "co": "2030-01-03", "code": "N1-%d" % i,
            })


def test_orders_list_batch_fetches_covers_once(client, monkeypatch):
    """列表接口只调用一次 cover_for_listings，且一次传入全部房源 id。"""
    _seed_orders(5)

    calls = []
    orig = main.cover_for_listings

    def counting(ids):
        calls.append(list(ids))
        return orig(ids)

    monkeypatch.setattr(main, "cover_for_listings", counting)
    resp = client.get("/api/orders", params={"client_id": "n1-user"})

    assert resp.status_code == 200
    assert len(resp.json()["items"]) == 5
    # 关键：列表只调用一次，且一次批量传入全部 5 个房源 id
    assert len(calls) == 1, "列表接口应只调用一次 cover_for_listings，实际 %d 次" % len(calls)
    assert len(calls[0]) == 5, "应一次性传入全部房源 id，实际 %r" % calls[0]


def test_order_item_from_row_uses_prefetched_maps(client, monkeypatch):
    """传入 cover_map/listing_map 时，不走逐行 cover_for_listings/get_listing_by_id。"""
    _seed_orders(3)
    rows = database.list_orders("n1-user", limit=20)

    def forbidden(*a, **kw):
        raise AssertionError("传了预取 map 就不应再逐行查封面")

    monkeypatch.setattr(main, "cover_for_listings", forbidden)
    monkeypatch.setattr(main, "get_listing_by_id", forbidden)

    from app.seed import load_all_listings as _all
    covers = {it.id: "/uploads/x.jpg" for it in _all()}
    listings = {it.id: it for it in _all()}
    items = [main._order_item_from_row(r, cover_map=covers, listing_map=listings) for r in rows]

    assert len(items) == 3
    assert all(i.cover_url == "/uploads/x.jpg" for i in items)
    assert all(i.title and i.title != "房源已下架" for i in items)


def test_order_detail_still_works_without_maps(client):
    """详情接口未传 map 时仍走原逐行路径，行为不回退。"""
    _seed_orders(2)
    rows = database.list_orders("n1-user", limit=20)
    item = main._order_item_from_row(rows[0])
    assert item.title, "详情路径应能正常解析房源"
    assert item.code.startswith("N1-")
