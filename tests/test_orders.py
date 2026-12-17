"""订单列表测试：身份隔离、分页倒序、字段关联、统计与参数校验。"""

import tempfile
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import database
from app.main import app


def _dates():
    today = database.today_local()
    return today.isoformat(), (today + timedelta(days=1)).isoformat()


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


def pay(client, payment_no, token=None, client_id=""):
    kwargs = {}
    if token:
        kwargs["headers"] = header(token)
    if client_id:
        kwargs["params"] = {"client_id": client_id}
    return client.post(
        f"/api/payments/{payment_no}/pay", json={"result": "success"}, **kwargs
    )


def book(client, listing_id, token=None, pay_now=True):
    """下单并（默认）完成 Mock 支付，使订单进入 confirmed 待入住状态。"""
    kwargs = {}
    if token:
        kwargs["headers"] = header(token)
    ci, co = _dates()
    resp = client.post("/api/bookings", json={
        "listing_id": listing_id, "check_in": ci, "check_out": co,
    }, **kwargs)
    if pay_now and resp.status_code == 201:
        cid = resp.json().get("client_id", "")
        # 游客 Cookie 身份由 Cookie 解析；legacy 匿名身份需带 client_id 查询参数
        r = pay(client, resp.json()["payment_no"], token,
                client_id="" if cid.startswith(("v_", "u_")) else cid)
        assert r.status_code == 200, r.text
    return resp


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
    ci, co = _dates()
    resp = client.post("/api/bookings", json={"listing_id": 6, "check_in": ci, "check_out": co, "client_id": "u_2"})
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


# ---- legacy 闭环：预订后必须能在「我的订单」看到 ----

def test_legacy_booking_visible_in_orders(client):
    """回归核心：无凭证时预订记在 client_id 下，订单列表用同一 client_id 必须查得到。

    曾有的缺陷：预订写入用 getClientId()（如 client-xxx），而订单接口硬编码传空串
    降级为 anonymous，导致"预订成功却看不到订单"。两端身份链现已对齐。
    """
    cid = "client-legacy-order-1"
    ci, co = _dates()
    resp = client.post("/api/bookings", json={
        "listing_id": 15, "check_in": ci, "check_out": co, "client_id": cid,
    })
    assert resp.status_code == 201
    assert resp.json()["client_id"] == cid
    assert pay(client, resp.json()["payment_no"], client_id=cid).status_code == 200

    rows = client.get("/api/orders", params={"client_id": cid}).json()
    assert rows["total"] == 1
    assert rows["items"][0]["listing_id"] == 15

    stats = client.get("/api/orders/stats", params={"client_id": cid}).json()
    assert stats["total_orders"] == 1
    assert stats["total_spent"] > 0


def test_legacy_orders_isolated_by_client_id(client):
    """无凭证下不同 client_id 的订单互相隔离，传别人的 id 查不到。"""
    ci, co = _dates()
    client.post("/api/bookings", json={
        "listing_id": 16, "check_in": ci, "check_out": co, "client_id": "client-legacy-A",
    })
    assert client.get("/api/orders", params={"client_id": "client-legacy-A"}).json()["total"] == 1
    assert client.get("/api/orders", params={"client_id": "client-legacy-B"}).json()["total"] == 0


def test_legacy_order_query_rejects_user_prefix(client):
    """订单接口的 client_id 入参同样受闸门约束：自报 u_ 前缀冒充登录用户被拒。"""
    resp = client.get("/api/orders", params={"client_id": "u_1"})
    assert resp.status_code == 401
    resp = client.get("/api/orders/stats", params={"client_id": "u_1"})
    assert resp.status_code == 401


def test_visitor_cookie_still_overrides_query_client_id(client):
    """游客 Cookie 存在时优先级高于 query client_id，防止换 id 查他人订单。"""
    first = client.get("/api/visitor").json()["client_id"]
    book(client, 17)  # 记在 Cookie 对应游客下
    # 即便带一个不同的 legacy client_id，也应返回 Cookie 身份的订单
    rows = client.get("/api/orders", params={"client_id": "client-other-999"}).json()
    assert rows["total"] == 1
    assert rows["items"][0]["listing_id"] == 17


# ---- 统计 ----

def test_order_stats(client):
    t = register(client, "stats")
    book(client, 1, t)
    book(client, 2, t)
    stats = client.get("/api/orders/stats", headers=header(t)).json()
    assert stats["total_orders"] == 2
    # 累计消费应按房源每晚价格累加，大于 0
    assert stats["total_spent"] > 0
