"""后台订单列表 SQL 筛选分页与合并状态扫描守护测试。

原 admin_list_orders 全表读取后在 Python 里逐条过滤/切片，并成对调用
expire_unpaid_bookings / expire_no_shows 各开一次 init_db + 事务；
改为 WHERE/LIMIT/OFFSET + COUNT，状态扫描合并为 expire_stale_bookings 单事务。
"""

import tempfile
import time
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import database, images
from app.main import app

ADMIN_NAME = "ordersqladmin"
ADMIN_PWD = "admin-pass-123"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ADMIN_USERNAME", ADMIN_NAME)
    monkeypatch.setenv("ADMIN_PASSWORD", ADMIN_PWD)
    monkeypatch.setattr(database, "DB_PATH", Path(tempfile.mkdtemp()) / "ordersql.db")
    monkeypatch.setattr(database, "DATABASE_URL", "")
    monkeypatch.setattr(images, "UPLOAD_DIR", Path(tempfile.mkdtemp()) / "uploads")
    monkeypatch.setattr(database, "CANCEL_SAME_DAY", False)
    monkeypatch.setattr(database, "PAYMENT_TIMEOUT_MINUTES", 15)
    monkeypatch.setattr(database, "INITIAL_ROOMS", 3)
    database._reset_engine()
    with TestClient(app) as c:
        yield c


def _token(client, name, pwd="password123"):
    r = client.post("/api/register", json={"username": name, "password": pwd})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def _admin_headers(client):
    r = client.post("/api/login", json={"username": ADMIN_NAME, "password": ADMIN_PWD})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["access_token"]}


def _days(n):
    return (database.today_local() + timedelta(days=n)).isoformat()


def _book_paid(client, headers, listing_id, check_in, check_out):
    r = client.post("/api/bookings", json={
        "listing_id": listing_id, "check_in": check_in, "check_out": check_out,
    }, headers=headers)
    assert r.status_code == 201, r.text
    p = client.post(f"/api/payments/{r.json()['payment_no']}/pay",
                    json={"result": "success"}, headers=headers)
    assert p.status_code == 200, p.text
    return r.json()


def test_admin_list_orders_sql_filter_and_paging(client, monkeypatch):
    a = _admin_headers(client)
    u1 = {"Authorization": "Bearer " + _token(client, "orderalice")}
    u2 = {"Authorization": "Bearer " + _token(client, "orderbob")}
    created = [
        _book_paid(client, u1, 14, _days(10), _days(11)),
        _book_paid(client, u1, 15, _days(12), _days(13)),
        _book_paid(client, u2, 14, _days(14), _days(15)),
    ]
    today = database.today_local().isoformat()

    # 列表不应再单独调用 _usernames 开第二个事务
    def forbid_usernames():
        raise AssertionError("订单列表不应单独调用 _usernames")

    monkeypatch.setattr(database, "_usernames", forbid_usernames)

    calls = []
    orig = database._exec

    def counting(conn, sql, params=None):
        s = " ".join(str(sql).split())
        if s.upper().startswith("SELECT"):
            calls.append(s)
        return orig(conn, sql, params)

    monkeypatch.setattr(database, "_exec", counting)
    total, items = database.admin_list_orders(limit=2)
    monkeypatch.setattr(database, "_exec", orig)
    order_sql = [c for c in calls if "from bookings b" in c.lower()]
    assert total == 3 and len(items) == 2
    assert len(order_sql) == 2, "订单列表应为 COUNT + 分页两条查询，实际 %d 条" % len(order_sql)
    assert "LIMIT" in order_sql[-1].upper(), "分页应在 SQL 侧完成"
    assert items[0]["username"] == "orderbob" and items[0]["listing_title"]
    assert items[0]["created_day"] == today and items[0]["created_at_iso"]

    total2, page2 = database.admin_list_orders(limit=2, offset=2)
    assert total2 == 3 and len(page2) == 1
    assert page2[0]["code"] == created[0]["code"]

    assert database.admin_list_orders(status="confirmed")[0] == 3
    assert database.admin_list_orders(status="cancelled")[0] == 0
    assert database.admin_list_orders(listing_id=14)[0] == 2
    assert database.admin_list_orders(keyword="orderalice")[0] == 2
    assert database.admin_list_orders(keyword=created[1]["code"].lower())[0] == 1
    assert database.admin_list_orders(payment_status="paid")[0] == 3
    assert database.admin_list_orders(payment_status="closed")[0] == 0
    assert database.admin_list_orders(date_from=today, date_to=today)[0] == 3
    assert database.admin_list_orders(date_from=_days(1))[0] == 0

    # 路由层筛选/分页返回结构保持一致
    body = client.get("/api/admin/orders?limit=1&offset=1&keyword=orderalice",
                      headers=a).json()
    assert body["total"] == 2 and len(body["items"]) == 1
    assert body["items"][0]["username"] == "orderalice"

    # 用户订单路由只触发一次合并状态扫描
    import app.main as main_mod
    scan_calls = []
    orig_scan = main_mod.expire_stale_bookings

    def spy_scan():
        scan_calls.append(1)
        return orig_scan()

    monkeypatch.setattr(main_mod, "expire_stale_bookings", spy_scan)
    r = client.get("/api/orders", headers=u1)
    assert r.status_code == 200, r.text
    assert len(scan_calls) == 1, "订单路由应只调用一次合并状态扫描"


def test_expire_stale_bookings_single_scan_handles_both(client, monkeypatch):
    # 订单列表应只走合并扫描，不再调用两个旧单扫描函数
    def forbid(name):
        def _raise():
            raise AssertionError("订单列表不应再单独调用 %s" % name)
        return _raise

    orig_unpaid = database.expire_unpaid_bookings
    orig_no_shows = database.expire_no_shows
    monkeypatch.setattr(database, "expire_unpaid_bookings", forbid("expire_unpaid_bookings"))
    monkeypatch.setattr(database, "expire_no_shows", forbid("expire_no_shows"))
    database.admin_list_orders(limit=1)
    monkeypatch.setattr(database, "expire_unpaid_bookings", orig_unpaid)
    monkeypatch.setattr(database, "expire_no_shows", orig_no_shows)

    now_ns = time.time_ns()
    with database._conn() as conn:
        conn.execute(text("""
            INSERT INTO bookings (listing_id, client_id, created_at, check_in, check_out,
                nights, rooms, guests, unit_price, total_price, status, code,
                hold_expires_at, updated_at)
            VALUES (14, 'guest_exp_pay', :ts, :ci, :co, 1, 1, 1, 100, 100,
                'pending_payment', 'PROBE_EXP_PAY', :hold, :ts)
        """), {"ts": now_ns, "ci": _days(5), "co": _days(6),
                "hold": now_ns - 1_000_000_000})
        conn.execute(text("""
            INSERT INTO bookings (listing_id, client_id, created_at, check_in, check_out,
                nights, rooms, guests, unit_price, total_price, status, code, updated_at)
            VALUES (14, 'guest_exp_show', :ts, :ci, :co, 1, 1, 1, 100, 100,
                'confirmed', 'PROBE_EXP_SHOW', :ts)
        """), {"ts": now_ns, "ci": _days(-2), "co": _days(-1)})

    unpaid, no_show = database.expire_stale_bookings()
    assert unpaid == 1 and no_show == 1
    with database._conn() as conn:
        rows = dict(conn.execute(text(
            "SELECT code, status FROM bookings WHERE code IN ('PROBE_EXP_PAY','PROBE_EXP_SHOW')"
        )).fetchall())
    assert rows["PROBE_EXP_PAY"] == "cancelled"
    assert rows["PROBE_EXP_SHOW"] == "no_show"
