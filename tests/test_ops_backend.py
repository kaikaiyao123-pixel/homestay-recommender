"""完整运营后台测试：角色矩阵、审计、房源覆盖层、库存、代办与指标对账。"""

import tempfile
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import database, images
from app.main import app

ADMIN_NAME = "opsadmin"
ADMIN_PWD = "admin-pass-123"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ADMIN_USERNAME", ADMIN_NAME)
    monkeypatch.setenv("ADMIN_PASSWORD", ADMIN_PWD)
    monkeypatch.setattr(database, "DB_PATH", Path(tempfile.mkdtemp()) / "ops.db")
    monkeypatch.setattr(images, "UPLOAD_DIR", Path(tempfile.mkdtemp()) / "uploads")
    # 运行时设置会改模块级常量，monkeypatch 保证用例结束后还原
    monkeypatch.setattr(database, "CANCEL_SAME_DAY", False)
    monkeypatch.setattr(database, "PAYMENT_TIMEOUT_MINUTES", 15)
    monkeypatch.setattr(database, "INITIAL_ROOMS", 3)
    database._reset_engine()
    with TestClient(app) as c:
        yield c


def hdr(token):
    return {"Authorization": "Bearer " + token}


def token(client, name, pwd="password123"):
    r = client.post("/api/register", json={"username": name, "password": pwd})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def admin(client):
    r = client.post("/api/login", json={"username": ADMIN_NAME, "password": ADMIN_PWD})
    assert r.status_code == 200, r.text
    assert r.json()["role"] == "admin"
    return hdr(r.json()["access_token"])


def user_id(client, headers, name):
    rows = client.get("/api/admin/users", headers=headers).json()["items"]
    return next(x["id"] for x in rows if x["username"] == name)


def set_role(client, headers, uid, role):
    r = client.patch(f"/api/admin/users/{uid}", json={"role": role}, headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def days(n):
    return (database.today_local() + timedelta(days=n)).isoformat()


def book_paid(client, headers, listing_id, check_in, check_out, **extra):
    r = client.post("/api/bookings", json={
        "listing_id": listing_id, "check_in": check_in, "check_out": check_out, **extra
    }, headers=headers)
    assert r.status_code == 201, r.text
    p = client.post(f"/api/payments/{r.json()['payment_no']}/pay",
                    json={"result": "success"}, headers=headers)
    assert p.status_code == 200, p.text
    return r.json()


# ---------------------------------------------------------------- 权限与审计

def test_role_matrix(client):
    a = admin(client)
    assert client.get("/api/admin/overview").status_code == 401
    plain = hdr(token(client, "plainuser"))
    assert client.get("/api/admin/overview", headers=plain).status_code == 403

    viewer = hdr(token(client, "viewer1"))
    set_role(client, a, user_id(client, a, "viewer1"), "viewer")
    assert client.get("/api/admin/overview", headers=viewer).status_code == 200
    assert client.get("/api/admin/listings", headers=viewer).status_code == 200
    assert client.patch("/api/admin/listings/1", json={"title": "x"}, headers=viewer).status_code == 403
    assert client.get("/api/admin/users", headers=viewer).status_code == 403
    assert client.get("/api/admin/audit-log", headers=viewer).status_code == 403

    operator = hdr(token(client, "operator1"))
    set_role(client, a, user_id(client, a, "operator1"), "operator")
    assert client.patch("/api/admin/listings/1", json={"title": "运营改名"}, headers=operator).status_code == 200
    assert client.get("/api/admin/users", headers=operator).status_code == 403
    assert client.patch("/api/admin/settings", json={"key": "initial_rooms", "value": "4"},
                        headers=operator).status_code == 403
    assert client.get("/api/admin/audit-log", headers=a).status_code == 200


def test_deactivated_user_token_rejected(client):
    a = admin(client)
    t = hdr(token(client, "offuser"))
    assert client.get("/api/me", headers=t).status_code == 200
    uid = user_id(client, a, "offuser")
    assert client.patch(f"/api/admin/users/{uid}", json={"is_active": False}, headers=a).status_code == 200
    assert client.get("/api/me", headers=t).status_code == 401
    assert client.get("/api/admin/users", headers=t).status_code == 401


def test_user_guard_rules(client):
    a = admin(client)
    me = client.get("/api/me", headers=a).json()["user_id"]
    assert client.patch(f"/api/admin/users/{me}", json={"is_active": False}, headers=a).status_code == 409
    assert client.patch(f"/api/admin/users/{me}", json={"role": "viewer"}, headers=a).status_code == 409
    assert database.count_active_admins() == 1
    assert client.patch("/api/admin/users/99999", json={"role": "admin"}, headers=a).status_code == 404
    assert client.patch(f"/api/admin/users/{me}", json={"role": "hacker"}, headers=a).status_code == 422


def test_audit_log_records_writes_only(client):
    a = admin(client)
    before = client.get("/api/admin/audit-log", headers=a).json()["total"]
    assert client.patch("/api/admin/listings/2", json={"price_per_night": 888}, headers=a).status_code == 200
    assert client.post("/api/admin/listings/2/offline", headers=a).status_code == 200
    assert client.patch("/api/admin/listings/999", json={"title": "x"}, headers=a).status_code == 404
    data = client.get("/api/admin/audit-log", headers=a).json()
    assert data["total"] == before + 2, "失败操作不应产生审计日志"
    actions = [x["action"] for x in data["items"][:2]]
    assert "edit_listing" in actions and "listing_offline" in actions
    assert all(x["actor_name"] == ADMIN_NAME for x in data["items"][:2])
    assert all(x["created_at_iso"] for x in data["items"][:2])


# ---------------------------------------------------------------- 房源覆盖层

def test_listing_edit_propagates_and_price_snapshot_kept(client):
    a = admin(client)
    u = hdr(token(client, "snapshot"))
    before_price = client.get("/api/listings/5").json()["price_per_night"]
    r = client.patch("/api/admin/listings/5", json={
        "title": "运营改名小院", "price_per_night": before_price + 100,
        "tags": ["海景", "设计感"], "description": "后台编辑后的描述",
    }, headers=a)
    assert r.status_code == 200, r.text
    detail = client.get("/api/listings/5").json()
    assert detail["title"] == "运营改名小院"
    assert detail["price_per_night"] == before_price + 100
    assert detail["tags"] == ["海景", "设计感"]
    assert detail["description"] == "后台编辑后的描述"
    assert any(x["id"] == 5 for x in client.get("/api/listings").json())
    recs = client.post("/api/recommend", json={"preference": {}, "limit": 40},
                       headers=u).json()
    assert any(x["listing"]["id"] == 5 for x in recs)
    marked = client.get("/api/map/listings?check_in=" + days(1) + "&check_out=" + days(2)).json()
    assert any(x["id"] == 5 for x in marked["items"])

    created = book_paid(client, u, 5, days(2), days(3))
    assert created["total_price"] == before_price + 100
    assert client.patch("/api/admin/listings/5", json={"price_per_night": 99}, headers=a).status_code == 200
    order = client.get("/api/orders", headers=u).json()["items"][0]
    assert order["total_price"] == before_price + 100, "调价不得影响历史订单快照"


def test_offline_filters_public_but_keeps_order_history(client):
    a = admin(client)
    u = hdr(token(client, "offlineuser"))
    book_paid(client, u, 6, days(3), days(4))
    assert client.post("/api/admin/listings/6/offline", headers=a).status_code == 200
    assert client.get("/api/listings/6").status_code == 404
    assert 6 not in [x["id"] for x in client.get("/api/listings").json()]
    marked = client.get("/api/map/listings").json()
    assert 6 not in [x["id"] for x in marked["items"]]
    orders = client.get("/api/orders", headers=u).json()
    assert orders["total"] == 1
    assert orders["items"][0]["title"] != "房源已下架", "下架后历史订单仍应展示房源"
    assert client.post("/api/admin/listings/6/online", headers=a).status_code == 200
    assert client.get("/api/listings/6").status_code == 200


def test_listing_edit_validation(client):
    a = admin(client)
    assert client.patch("/api/admin/listings/1", json={"price_per_night": 0}, headers=a).status_code == 422
    assert client.patch("/api/admin/listings/1", json={"rating": 9}, headers=a).status_code == 422
    assert client.patch("/api/admin/listings/1", json={}, headers=a).status_code == 422
    assert client.patch("/api/admin/listings/999", json={"title": "x"}, headers=a).status_code == 404


# ---------------------------------------------------------------- 库存日历

def test_inventory_calendar_and_capacity_guard(client):
    a = admin(client)
    u = hdr(token(client, "invuser"))
    book_paid(client, u, 7, days(1), days(3))
    r = client.get("/api/admin/listings/7/inventory",
                   params={"date_from": days(1), "date_to": days(4)}, headers=a)
    assert r.status_code == 200
    items = {x["date"]: x for x in r.json()["items"]}
    assert items[days(1)]["booked_rooms"] == 1
    assert items[days(2)]["booked_rooms"] == 1
    assert items[days(3)]["booked_rooms"] == 0
    assert client.put("/api/admin/listings/7/inventory", json={
        "date_from": days(1), "date_to": days(2), "total_rooms": 5
    }, headers=a).status_code == 200
    after = client.get("/api/admin/listings/7/inventory",
                       params={"date_from": days(1), "date_to": days(2)}, headers=a).json()["items"]
    assert all(x["total_rooms"] == 5 for x in after)
    avail = client.get("/api/listings/7/availability",
                       params={"check_in": days(1), "check_out": days(2)}).json()
    assert avail["min_remaining"] == 4
    # 已占用 1 == 容量 1 合法；低于已占用必须 409，不破坏超卖保证
    assert client.put("/api/admin/listings/7/inventory", json={
        "date_from": days(1), "date_to": days(2), "total_rooms": 1
    }, headers=a).status_code == 200
    book_paid(client, u, 7, days(4), days(5), rooms=2)
    assert client.put("/api/admin/listings/7/inventory", json={
        "date_from": days(4), "date_to": days(4), "total_rooms": 1
    }, headers=a).status_code == 409
    assert client.put("/api/admin/listings/7/inventory", json={
        "date_from": days(1), "date_to": days(2), "total_rooms": 0
    }, headers=a).status_code == 422
    assert client.get("/api/admin/listings/7/inventory",
                      params={"date_from": days(9), "date_to": days(1)}, headers=a).status_code == 422


# ---------------------------------------------------------------- 订单与代办

def test_admin_order_list_filters_and_detail(client):
    a = admin(client)
    u1 = hdr(token(client, "opsu1"))
    u2 = hdr(token(client, "opsu2"))
    book_paid(client, u1, 8, days(4), days(5))
    book_paid(client, u2, 9, days(4), days(5))
    data = client.get("/api/admin/orders", headers=a).json()
    assert data["total"] == 2
    assert {x["username"] for x in data["items"]} == {"opsu1", "opsu2"}
    assert all(x["listing_title"] and x["created_day"] for x in data["items"])
    filtered = client.get("/api/admin/orders?keyword=opsu1", headers=a).json()
    assert filtered["total"] == 1
    assert client.get("/api/admin/orders?status=confirmed", headers=a).json()["total"] == 2
    assert client.get("/api/admin/orders?status=bad", headers=a).status_code == 422
    paged = client.get("/api/admin/orders?limit=1&offset=0", headers=a).json()
    assert len(paged["items"]) == 1
    oid = data["items"][0]["id"]
    detail = client.get(f"/api/admin/orders/{oid}", headers=a).json()
    assert detail["username"] and len(detail["events"]) >= 2
    assert len(detail["payment_events"]) >= 2 and len(detail["nights"]) == 1
    assert client.get("/api/admin/orders/99999", headers=a).status_code == 404


def test_admin_actions_reuse_state_machine(client):
    a = admin(client)
    u = hdr(token(client, "actionuser"))
    book_paid(client, u, 10, days(0), days(2))
    oid = client.get("/api/orders", headers=u).json()["items"][0]["id"]
    path = f"/api/admin/orders/{oid}/action"
    assert client.post(path, json={"action": "check_out"}, headers=a).status_code == 409
    assert client.post(path, json={"action": "check_in"}, headers=a).status_code == 200
    assert client.post(path, json={"action": "check_in"}, headers=a).status_code == 409
    assert client.post(path, json={"action": "check_out"}, headers=a).status_code == 200
    state = client.get(f"/api/admin/orders/{oid}", headers=a).json()
    assert state["status"] == "checked_out"
    assert any(ADMIN_NAME in (e["actor"] or "") for e in state["events"]), "事件应记录真实管理员"
    assert client.post(path, json={"action": "unknown"}, headers=a).status_code == 422


def test_admin_force_refund_is_idempotent(client):
    a = admin(client)
    u = hdr(token(client, "refunduser"))
    book_paid(client, u, 11, days(5), days(6))
    oid = client.get("/api/orders", headers=u).json()["items"][0]["id"]
    path = f"/api/admin/orders/{oid}/action"
    r = client.post(path, json={"action": "refund"}, headers=a)
    assert r.status_code == 200, r.text
    detail = client.get(f"/api/admin/orders/{oid}", headers=a).json()
    assert detail["status"] == "cancelled"
    assert detail["payment_status"] == "refunded"
    assert client.post(path, json={"action": "refund"}, headers=a).status_code == 409
    assert client.get("/api/admin/finance/summary", headers=a).json()["refund_amount"] > 0


def test_admin_cancel_releases_inventory(client):
    a = admin(client)
    u = hdr(token(client, "cancelops"))
    book_paid(client, u, 12, days(6), days(8))
    oid = client.get("/api/orders", headers=u).json()["items"][0]["id"]
    assert client.post(f"/api/admin/orders/{oid}/action", json={"action": "cancel"},
                       headers=a).status_code == 200
    inv = client.get("/api/admin/listings/12/inventory",
                     params={"date_from": days(6), "date_to": days(8)}, headers=a).json()["items"]
    assert all(x["booked_rooms"] == 0 for x in inv)


# ---------------------------------------------------------------- 指标、财务与设置

def test_overview_trends_finance_reconcile(client):
    a = admin(client)
    u = hdr(token(client, "metricuser"))
    created = book_paid(client, u, 13, days(2), days(4))
    ov = client.get("/api/admin/overview", headers=a).json()
    assert ov["users"] == 2 and ov["listings"] == 40 and ov["online_listings"] == 40
    assert ov["orders"] == 1 and ov["revenue"] == created["total_price"]
    assert ov["refund_amount"] == 0 and ov["net_revenue"] == created["total_price"]
    assert ov["payments_by_status"]["paid"] == 1
    fin = client.get("/api/admin/finance/summary", headers=a).json()
    assert fin["revenue"] == ov["revenue"] and fin["valid_orders"] == 1
    trends = client.get("/api/admin/trends?days=7", headers=a).json()
    assert len(trends["items"]) == 7
    assert sum(x["orders"] for x in trends["items"]) == 1
    assert sum(x["paid"] for x in trends["items"]) == 1
    assert sum(x["revenue"] for x in trends["items"]) == created["total_price"]
    assert client.get("/api/admin/trends?days=999", headers=a).status_code == 422
    alerts = client.get("/api/admin/alerts", headers=a).json()
    assert all(k in alerts for k in ("expiring", "arrivals", "departures", "sold_out", "abnormal_payments"))


def test_payments_feedback_chat_views(client):
    a = admin(client)
    u = hdr(token(client, "viewuser"))
    created = book_paid(client, u, 14, days(2), days(3))
    pay = client.get("/api/admin/payments", headers=a).json()
    assert pay["total"] == 1 and pay["items"][0]["payment_no"] == created["payment_no"]
    assert pay["items"][0]["amount_yuan"] == created["total_price"]
    assert client.get("/api/admin/payments?status=bad", headers=a).status_code == 422
    assert client.get("/api/admin/payments?status=paid", headers=a).json()["total"] == 1
    client.post("/api/feedback", json={"listing_id": 14, "action": "favorite"}, headers=u)
    assert client.get("/api/admin/feedback", headers=a).json()["total"] == 1
    chat = client.post("/api/chat", json={"message": "你好"}, headers=u)
    assert chat.status_code == 200, chat.text
    sessions = client.get("/api/admin/chat/sessions", headers=a).json()
    assert sessions["total"] == 1
    sid = sessions["items"][0]["id"]
    msgs = client.get(f"/api/admin/chat/sessions/{sid}/messages", headers=a).json()
    assert len(msgs["items"]) >= 1


def test_settings_whitelist_and_runtime_effect(client):
    a = admin(client)
    s = client.get("/api/admin/settings", headers=a).json()
    assert set(s["keys"]) == {"allow_same_day_cancel", "payment_timeout_minutes", "initial_rooms"}
    assert client.patch("/api/admin/settings", json={"key": "hack", "value": "1"},
                        headers=a).status_code == 422
    assert client.patch("/api/admin/settings", json={"key": "allow_same_day_cancel", "value": "9"},
                        headers=a).status_code == 422
    assert client.patch("/api/admin/settings", json={"key": "allow_same_day_cancel", "value": "1"},
                        headers=a).status_code == 200
    assert database.CANCEL_SAME_DAY is True
    assert client.get("/api/admin/settings", headers=a).json()["items"]["allow_same_day_cancel"] == "1"
    audit = client.get("/api/admin/audit-log", headers=a).json()
    assert any(x["action"] == "update_setting" for x in audit["items"])
