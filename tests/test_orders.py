"""订单列表测试：身份隔离、分页倒序、字段关联、统计与参数校验。"""

import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import database
from app.main import app


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", Path(tempfile.mkdtemp()) / "orders.db")
    database._reset_engine()
    with TestClient(app) as c:
        yield c


def register(client, name):
    resp = client.post("/api/register", json={"username": name, "password": "password123"})
    assert resp.status_code == 200
    return resp.json()["access_token"]


def header(token):
    return {"Authorization": f"Bearer {token}"}


def book(client, listing_id, token=None, visitor_cookie=False):
    kwargs = {}
    if token:
        kwargs["headers"] = header(token)
    return client.post("/api/bookings", json={"listing_id": listing_id}, **kwargs)


# ---- 身份隔离 ----

def test_users_see_only_own_orders(client):
    t1 = register(client, "alice")
    t2 = register(client, "bob")
    book(client, 1, t1)
    book(client, 2, t2)

    a = client.get("/api/orders", headers=header(t1)).json()
    b = client.get("/api/orders", headers=header(t2)).json()
    assert a["total"] == 1 and a["items"][0]["listing_id"] == 1
    assert b["total"] == 1 and b["items"][0]["listing_id"] == 2


def test_orders_follow_visitor_cookie(client):
    """游客凭证下的订单只属于该游客，换一个游客凭证看不到。"""
    first = client.get("/api/visitor").json()["client_id"]
    book(client, 3)
    rows = client.get("/api/orders").json()
    assert rows["total"] == 1
    assert rows["items"][0]["listing_id"] == 3

    # 换一个全新客户端（无 Cookie）看不到前一个游客的订单
    other = TestClient(app)
    assert other.get("/api/orders").json()["total"] == 0
    other.close()


def test_forged_client_id_cannot_query_others(client):
    """订单接口不接受 client_id 入参；自报他人身份查单仍返回本人空列表。"""
    t1 = register(client, "victim")
    book(client, 4, t1)

    # 传 client_id 参数不影响身份（接口无此入参，被忽略），仍按当前凭证返回
    attacker = register(client, "attacker")
    resp = client.get("/api/orders", params={"client_id": "u_1"}, headers=header(attacker))
    assert resp.status_code == 200
    assert resp.json()["total"] == 0


def test_self_reported_u_prefix_on_bookings_rejected(client):
    """无凭证时自报 u_ 前缀下单被拒（防串号写入）。"""
    resp = client.post("/api/bookings", json={"listing_id": 6, "client_id": "u_2"})
    assert resp.status_code == 401


# ---- 分页与排序 ----

def test_orders_pagination_and_desc_order(client):
    t = register(client, "pager")
    for lid in [10, 11, 12, 13, 14]:
        book(client, lid, t)

    page1 = client.get("/api/orders", params={"limit": 2, "offset": 0}, headers=header(t)).json()
    page2 = client.get("/api/orders", params={"limit": 2, "offset": 2}, headers=header(t)).json()
    assert page1["total"] == 5 and page1["limit"] == 2 and page1["offset"] == 0
    assert len(page1["items"]) == 2 and len(page2["items"]) == 2

    # 时间倒序：第一页的订单号大于第二页（更新的在前）
    assert min(x["id"] for x in page1["items"]) > max(x["id"] for x in page2["items"])


def test_orders_pagination_params_validated(client):
    t = register(client, "validator")
    assert client.get("/api/orders", params={"limit": 0}, headers=header(t)).status_code == 422
    assert client.get("/api/orders", params={"limit": 999}, headers=header(t)).status_code == 422
    assert client.get("/api/orders", params={"offset": -1}, headers=header(t)).status_code == 422


# ---- 字段关联与时间 ----

def test_order_items_join_listing_fields(client):
    t = register(client, "fields")
    book(client, 1, t)  # 房源 1 有标题/地点/价格/标签
    item = client.get("/api/orders", headers=header(t)).json()["items"][0]
    assert item["listing_id"] == 1
    assert item["title"] and item["location"]
    assert item["price_per_night"] > 0
    assert isinstance(item["tags"], list)
    assert "T" in item["booked_at"] or "-" in item["booked_at"], "booked_at 应为 ISO 时间"


def test_empty_orders(client):
    t = register(client, "empty")
    resp = client.get("/api/orders", headers=header(t)).json()
    assert resp["total"] == 0 and resp["items"] == []


# ---- 统计 ----

def test_order_stats(client):
    t = register(client, "stats")
    book(client, 1, t)
    book(client, 2, t)
    stats = client.get("/api/orders/stats", headers=header(t)).json()
    assert stats["total_orders"] == 2
    # 累计消费应按房源每晚价格累加，大于 0
    assert stats["total_spent"] > 0
