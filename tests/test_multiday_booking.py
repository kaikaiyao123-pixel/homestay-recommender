"""多日预订与入住/退房流程测试：按夜库存、并发、幂等、状态机、越权与迁移。"""

import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import database
from app.database import INITIAL_ROOMS, today_local
from app.main import app


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", Path(tempfile.mkdtemp()) / "multiday.db")
    database._reset_engine()
    with TestClient(app) as c:
        yield c


def register(client, name):
    resp = client.post("/api/register", json={"username": name, "password": "password123"})
    assert resp.status_code == 200
    return resp.json()["access_token"]


def header(token):
    return {"Authorization": f"Bearer {token}"}


def days(n):
    """返回相对今天的日期字符串。"""
    return (today_local() + timedelta(days=n)).isoformat()


def book(client, token, listing_id, check_in, check_out, **extra):
    payload = {"listing_id": listing_id, "check_in": check_in, "check_out": check_out, **extra}
    return client.post("/api/bookings", json=payload, headers=header(token))


def pay(client, token, payment_no, result="success"):
    return client.post(
        f"/api/payments/{payment_no}/pay", json={"result": result}, headers=header(token)
    )


def book_paid(client, token, listing_id, check_in, check_out, **extra):
    """下单并完成 Mock 支付，使订单进入 confirmed 待入住状态。"""
    resp = book(client, token, listing_id, check_in, check_out, **extra)
    if resp.status_code == 201:
        r = pay(client, token, resp.json()["payment_no"])
        assert r.status_code == 200, r.text
    return resp


def remaining(client, listing_id, start, end):
    data = client.get(
        f"/api/listings/{listing_id}/calendar", params={"from": start, "to": end}
    ).json()
    return {d["date"]: d["remaining"] for d in data["days"]}


# ---- 多日计价与按夜库存 ----

def test_multiday_pricing_and_per_night_inventory(client):
    token = register(client, "multi")
    listing = client.get("/api/listings/1").json()
    resp = book(client, token, 1, days(2), days(5), rooms=2, guests=3)
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["nights"] == 3 and data["rooms"] == 2
    assert data["total_price"] == listing["price_per_night"] * 3 * 2
    assert data["unit_price"] == listing["price_per_night"]
    assert data["status"] == "pending_payment"
    assert data["payment_no"].startswith("PAY")
    assert data["payment_amount"] == data["total_price"] * 100
    assert data["hold_expires_at"]
    assert data["code"].startswith("BK")

    cal = remaining(client, 1, days(2), days(6))
    assert [cal[days(i)] for i in (2, 3, 4)] == [INITIAL_ROOMS - 2] * 3
    assert cal[days(5)] == INITIAL_ROOMS, "离店日不占库存"


def test_checkout_day_is_exclusive_adjacent_allowed(client):
    t1 = register(client, "adj1")
    t2 = register(client, "adj2")
    assert book(client, t1, 2, days(1), days(3)).status_code == 201
    # 离店日当天入住，与上一单不重叠
    assert book(client, t2, 2, days(3), days(5)).status_code == 201
    cal = remaining(client, 2, days(1), days(6))
    assert [cal[days(i)] for i in (1, 2, 3, 4)] == [INITIAL_ROOMS - 1] * 4


def test_overlap_conflict_and_full_rollback(client):
    """第二晚售罄时整单回滚：第一晚不能被部分扣减。"""
    t1 = register(client, "rb1")
    t2 = register(client, "rb2")
    # 把第二晚容量设为 1（今天+2），第一晚仍为满容量
    database.set_available_rooms(3, 1, today_local() + timedelta(days=2))
    assert book(client, t1, 3, days(1), days(3)).status_code == 201

    before = remaining(client, 3, days(1), days(4))
    resp = book(client, t2, 3, days(1), days(3))
    assert resp.status_code == 409
    detail = resp.json()["detail"]
    assert detail["code"] == "SOLD_OUT"
    assert detail["message"] == "房间已订完"
    assert detail["date"] == days(2)
    assert detail["remaining"] == 0

    after = remaining(client, 3, days(1), days(4))
    assert after == before, "失败订单必须整单回滚，不能留下部分扣减"
    assert client.get("/api/orders", headers=header(t2)).json()["total"] == 0


def test_concurrent_same_dates_last_room_only_one_wins(client):
    database.set_available_rooms(4, 1, today_local() + timedelta(days=1))
    t1 = register(client, "race1")
    t2 = register(client, "race2")
    barrier = threading.Barrier(2)
    codes = {}

    def attempt(name, token):
        barrier.wait()
        with TestClient(app) as c:
            r = book(c, token, 4, days(1), days(3))
            codes[name] = r.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda p: attempt(*p), [("a", t1), ("b", t2)]))

    assert sorted(codes.values()) == [201, 409], f"应一个成功一个冲突，实际 {codes}"
    cal = remaining(client, 4, days(1), days(4))
    assert cal[days(1)] == 0 and cal[days(2)] == INITIAL_ROOMS - 1
    total = client.get("/api/orders", headers=header(t1)).json()["total"] + \
        client.get("/api/orders", headers=header(t2)).json()["total"]
    assert total == 1, "只能有一单成功，绝不超卖"


def test_concurrent_different_dates_both_succeed(client):
    t1 = register(client, "diff1")
    t2 = register(client, "diff2")
    barrier = threading.Barrier(2)
    codes = {}

    def attempt(name, token, ci, co):
        barrier.wait()
        with TestClient(app) as c:
            codes[name] = book(c, token, 5, ci, co).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda p: attempt(*p), [
            ("a", t1, days(1), days(3)),
            ("b", t2, days(3), days(5)),
        ]))
    assert sorted(codes.values()) == [201, 201]


def test_idempotency_key_replays_without_double_deduct(client):
    token = register(client, "idem")
    payload = {"listing_id": 6, "check_in": days(1), "check_out": days(3), "idempotency_key": "key-123"}
    r1 = client.post("/api/bookings", json=payload, headers=header(token))
    r2 = client.post("/api/bookings", json=payload, headers=header(token))
    assert r1.status_code == 201 and r2.status_code == 201
    assert r1.json()["id"] == r2.json()["id"], "同幂等键必须返回同一订单"
    assert client.get("/api/orders", headers=header(token)).json()["total"] == 1
    cal = remaining(client, 6, days(1), days(4))
    assert cal[days(1)] == INITIAL_ROOMS - 1 and cal[days(2)] == INITIAL_ROOMS - 1


def test_booking_validation(client):
    token = register(client, "valid")
    assert book(client, token, 1, days(3), days(3)).status_code == 422
    assert book(client, token, 1, days(3), days(1)).status_code == 422
    assert book(client, token, 1, days(-1), days(1)).status_code == 422
    assert book(client, token, 1, days(1), days(40)).status_code == 422
    listing = client.get("/api/listings/1").json()
    too_many = book(client, token, 1, days(1), days(2), rooms=1, guests=listing["max_guests"] + 1)
    assert too_many.status_code == 422


# ---- 取消 ----

def test_cancel_releases_inventory_and_blocks_repeat(client):
    token = register(client, "cancel")
    created = book_paid(client, token, 7, days(2), days(4)).json()
    assert remaining(client, 7, days(2), days(4)) == {days(2): INITIAL_ROOMS - 1, days(3): INITIAL_ROOMS - 1}

    r = client.post(f"/api/orders/{created['id']}/cancel", json={"reason": "行程变更"}, headers=header(token))
    assert r.status_code == 200
    assert r.json()["status"] == "cancelled"
    assert remaining(client, 7, days(2), days(4)) == {days(2): INITIAL_ROOMS, days(3): INITIAL_ROOMS}

    again = client.post(f"/api/orders/{created['id']}/cancel", headers=header(token))
    assert again.status_code == 409
    # 取消订单不计入统计
    stats = client.get("/api/orders/stats", headers=header(token)).json()
    assert stats["total_orders"] == 0 and stats["total_spent"] == 0
    # 已取消订单可查详情与时间线
    detail = client.get(f"/api/orders/{created['id']}", headers=header(token)).json()
    assert detail["order"]["status"] == "cancelled"
    assert detail["order"]["payment_status"] == "refunded"
    assert [e["to_status"] for e in detail["events"]] == ["pending_payment", "confirmed", "cancelled"]
    assert "refund" in [e["type"] for e in detail["payment_events"]]


def test_same_day_cancel_rejected(client):
    token = register(client, "sameday")
    created = book_paid(client, token, 8, days(0), days(2)).json()
    resp = client.post(f"/api/orders/{created['id']}/cancel", headers=header(token))
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "CANCEL_DEADLINE"


# ---- 入住 / 退房 ----

def test_check_in_and_check_out_flow(client):
    token = register(client, "stay")
    created = book_paid(client, token, 9, days(0), days(2)).json()
    oid = created["id"]

    assert client.post(f"/api/orders/{oid}/check-out", headers=header(token)).status_code == 409

    r = client.post(f"/api/orders/{oid}/check-in", headers=header(token))
    assert r.status_code == 200 and r.json()["status"] == "checked_in"
    # 重复入住被拒
    assert client.post(f"/api/orders/{oid}/check-in", headers=header(token)).status_code == 409
    # 已入住不可取消
    assert client.post(f"/api/orders/{oid}/cancel", headers=header(token)).status_code == 409

    r2 = client.post(f"/api/orders/{oid}/check-out", headers=header(token))
    assert r2.status_code == 200 and r2.json()["status"] == "checked_out"
    assert client.post(f"/api/orders/{oid}/check-out", headers=header(token)).status_code == 409

    detail = client.get(f"/api/orders/{oid}", headers=header(token)).json()
    assert [e["to_status"] for e in detail["events"]] == [
        "pending_payment", "confirmed", "checked_in", "checked_out"
    ]


def test_check_in_before_date_rejected(client):
    token = register(client, "early")
    created = book_paid(client, token, 10, days(2), days(4)).json()
    resp = client.post(f"/api/orders/{created['id']}/check-in", headers=header(token))
    assert resp.status_code == 409
    assert resp.json()["detail"]["code"] == "NOT_YET"


def test_early_checkout_releases_remaining_nights(client):
    token = register(client, "earlyout")
    created = book_paid(client, token, 11, days(0), days(4)).json()
    oid = created["id"]
    assert client.post(f"/api/orders/{oid}/check-in", headers=header(token)).status_code == 200
    # 入住当天提前退房：今天及之后的 4 晚全部释放
    r = client.post(f"/api/orders/{oid}/check-out", headers=header(token))
    assert r.status_code == 200
    cal = remaining(client, 11, days(0), days(4))
    assert all(cal[days(i)] == INITIAL_ROOMS for i in range(4)), f"提前退房应释放未住夜: {cal}"


def test_no_show_expires_and_releases_inventory(client, monkeypatch):
    token = register(client, "noshow")
    created = book_paid(client, token, 12, days(0), days(1)).json()
    assert remaining(client, 12, days(0), days(1)) == {days(0): INITIAL_ROOMS - 1}

    # 把“今天”拨到离店日之后，订单应被自动置为 no_show 并回补库存
    fake_today = today_local() + timedelta(days=3)
    monkeypatch.setattr(database, "today_local", lambda: fake_today)
    items = client.get("/api/orders", headers=header(token)).json()["items"]
    assert items[0]["status"] == "no_show"
    assert remaining(client, 12, days(0), days(1)) == {days(0): INITIAL_ROOMS}
    # 逾期订单不能再办理入住
    assert client.post(f"/api/orders/{created['id']}/check-in", headers=header(token)).status_code == 409


# ---- 权限隔离 ----

def test_other_user_cannot_view_or_operate_order(client):
    owner = register(client, "owner")
    attacker = register(client, "attacker")
    created = book_paid(client, owner, 13, days(2), days(4)).json()
    oid = created["id"]

    assert client.get(f"/api/orders/{oid}", headers=header(attacker)).status_code == 404
    assert client.post(f"/api/orders/{oid}/cancel", headers=header(attacker)).status_code == 404
    assert client.post(f"/api/orders/{oid}/check-in", headers=header(attacker)).status_code == 404
    assert client.post(f"/api/orders/{oid}/check-out", headers=header(attacker)).status_code == 404
    # 订单仍归原主且库存未受影响
    assert client.get(f"/api/orders/{oid}", headers=header(owner)).json()["order"]["status"] == "confirmed"


# ---- 查询接口 ----

def test_calendar_and_availability_endpoints(client):
    token = register(client, "cal")
    database.set_available_rooms(14, 1, today_local() + timedelta(days=1))
    assert book(client, token, 14, days(1), days(3)).status_code == 201

    cal = client.get("/api/listings/14/calendar", params={"from": days(1), "to": days(4)})
    assert cal.status_code == 200
    assert [d["remaining"] for d in cal.json()["days"]] == [0, INITIAL_ROOMS - 1, INITIAL_ROOMS]

    avail = client.get("/api/listings/14/availability", params={
        "check_in": days(1), "check_out": days(3), "rooms": 1,
    })
    assert avail.status_code == 200
    assert avail.json()["available"] is False
    assert avail.json()["min_remaining"] == 0
    assert avail.json()["nights"] == 2
    assert avail.json()["total_price"] == avail.json()["unit_price"] * 2

    avail_ok = client.get("/api/listings/14/availability", params={
        "check_in": days(2), "check_out": days(4), "rooms": 1,
    }).json()
    assert avail_ok["available"] is True

    assert client.get("/api/listings/9999/calendar").status_code == 404
    assert client.get("/api/listings/14/calendar", params={"from": days(5), "to": days(1)}).status_code == 422


def test_order_list_exposes_dates_price_status_and_actions(client):
    token = register(client, "fields")
    created = book_paid(client, token, 15, days(0), days(2)).json()
    item = client.get("/api/orders", headers=header(token)).json()["items"][0]
    assert item["id"] == created["id"]
    assert item["check_in"] == days(0) and item["check_out"] == days(2)
    assert item["nights"] == 2 and item["rooms"] == 1
    assert item["total_price"] == item["unit_price"] * 2
    assert item["status"] == "confirmed"
    assert item["can_check_in"] is True
    assert item["can_check_out"] is False
    assert item["can_cancel"] is False, "入住当天不可取消"
    assert item["code"] == created["code"]


def test_stats_use_total_price_of_non_cancelled_orders(client):
    token = register(client, "sum")
    a = book_paid(client, token, 16, days(1), days(3)).json()  # 2 晚
    b = book_paid(client, token, 17, days(1), days(2)).json()  # 1 晚
    stats = client.get("/api/orders/stats", headers=header(token)).json()
    assert stats["total_orders"] == 2
    assert stats["total_spent"] == a["total_price"] + b["total_price"]


# ---- 旧数据迁移 ----

def test_legacy_bookings_backfilled_as_completed(client):
    """旧结构订单（无日期列）迁移后回填为已完成历史单，不占未来库存。"""
    import sqlite3

    database.init_db()
    with sqlite3.connect(database.DB_PATH) as conn:
        conn.execute(
            "INSERT INTO bookings (listing_id, client_id, created_at) VALUES (1, 'legacy-user', ?)",
            (1700000000000000000,),
        )
    database.init_db()  # 触发回填

    rows = client.get("/api/orders", params={"client_id": "legacy-user"}).json()
    assert rows["total"] == 1
    item = rows["items"][0]
    assert item["status"] == "checked_out"
    assert item["nights"] == 1 and item["check_in"] and item["check_out"]
    assert item["total_price"] > 0
    assert item["code"].startswith("LEGACY-")
    # 历史单不占用今天库存
    assert database.get_available_rooms(1) == INITIAL_ROOMS
