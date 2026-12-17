"""在线支付测试：Mock 收银台、幂等、回调验签、超时释放、退款与并发竞态。"""

import sqlite3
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
from app.payments import MockProvider


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", Path(tempfile.mkdtemp()) / "payments.db")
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
    return (today_local() + timedelta(days=n)).isoformat()


def book(client, token, listing_id=1, check_in=None, check_out=None, **extra):
    payload = {
        "listing_id": listing_id,
        "check_in": check_in or days(2),
        "check_out": check_out or days(4),
        **extra,
    }
    return client.post("/api/bookings", json=payload, headers=header(token))


def pay(client, token, payment_no, result="success"):
    return client.post(
        f"/api/payments/{payment_no}/pay", json={"result": result}, headers=header(token)
    )


def remaining(client, listing_id, start, end):
    data = client.get(
        f"/api/listings/{listing_id}/calendar", params={"from": start, "to": end}
    ).json()
    return {d["date"]: d["remaining"] for d in data["days"]}


def force_expire(booking_id):
    """把订单支付保留期改到过去，模拟 15 分钟超时。"""
    database.init_db()
    with sqlite3.connect(database.DB_PATH) as conn:
        conn.execute("UPDATE bookings SET hold_expires_at = 1 WHERE id = ?", (booking_id,))


# ---- 下单与支付 ----

def test_booking_creates_pending_payment_and_holds_inventory(client):
    token = register(client, "payer")
    resp = book(client, token, listing_id=1, check_in=days(2), check_out=days(4))
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["status"] == "pending_payment"
    assert data["payment_no"].startswith("PAY")
    assert data["payment_amount"] == data["total_price"] * 100, "金额按分存储"
    assert data["pay_url"] == f"pay.html?payment_no={data['payment_no']}"
    assert data["hold_expires_at"]

    # 未支付也占用库存，避免超卖
    cal = remaining(client, 1, days(2), days(4))
    assert cal == {days(2): INITIAL_ROOMS - 1, days(3): INITIAL_ROOMS - 1}

    order = client.get("/api/orders", headers=header(token)).json()["items"][0]
    assert order["status"] == "pending_payment"
    assert order["payment_status"] == "pending"
    assert order["can_pay"] is True and order["can_cancel"] is True
    assert order["can_check_in"] is False
    # 待支付订单不计入累计消费
    stats = client.get("/api/orders/stats", headers=header(token)).json()
    assert stats["total_orders"] == 0 and stats["total_spent"] == 0


def test_payment_success_confirms_order_without_double_deduct(client):
    token = register(client, "success")
    created = book(client, token, listing_id=2, check_in=days(0), check_out=days(2)).json()
    pno = created["payment_no"]

    status = client.get(f"/api/payments/{pno}", headers=header(token)).json()
    assert status["status"] == "pending" and status["booking_status"] == "pending_payment"

    r = pay(client, token, pno)
    assert r.status_code == 200, r.text
    paid = r.json()
    assert paid["status"] == "paid" and paid["booking_status"] == "confirmed"
    assert paid["paid_at"] and paid["provider_trade_no"].startswith("MOCK-")
    assert paid["message"] == "支付成功"

    # 库存不重复扣减
    cal = remaining(client, 2, days(0), days(2))
    assert cal == {days(0): INITIAL_ROOMS - 1, days(1): INITIAL_ROOMS - 1}

    order = client.get("/api/orders", headers=header(token)).json()["items"][0]
    assert order["status"] == "confirmed"
    assert order["payment_status"] == "paid" and order["paid_at"]
    assert order["can_pay"] is False and order["can_check_in"] is True
    stats = client.get("/api/orders/stats", headers=header(token)).json()
    assert stats["total_orders"] == 1 and stats["total_spent"] == created["total_price"]


def test_payment_fail_keeps_pending_and_can_retry(client):
    token = register(client, "retry")
    created = book(client, token, listing_id=3, check_in=days(1), check_out=days(2)).json()
    pno = created["payment_no"]

    fail = pay(client, token, pno, result="fail")
    assert fail.status_code == 200
    assert fail.json()["status"] == "failed"
    assert fail.json()["booking_status"] == "pending_payment"

    order = client.get("/api/orders", headers=header(token)).json()["items"][0]
    assert order["status"] == "pending_payment" and order["payment_status"] == "failed"
    assert order["can_pay"] is True

    ok = pay(client, token, pno)
    assert ok.status_code == 200 and ok.json()["status"] == "paid"
    assert ok.json()["booking_status"] == "confirmed"

    detail = client.get(f"/api/orders/{created['id']}", headers=header(token)).json()
    types = [e["type"] for e in detail["payment_events"]]
    assert types.count("fail") == 1 and types.count("pay") == 1
    assert types.count("create") == 1


def test_payment_success_is_idempotent(client):
    token = register(client, "idem")
    created = book(client, token, listing_id=4, check_in=days(1), check_out=days(2)).json()
    pno = created["payment_no"]
    assert pay(client, token, pno).status_code == 200
    again = pay(client, token, pno)
    assert again.status_code == 200 and again.json()["status"] == "paid"
    detail = client.get(f"/api/orders/{created['id']}", headers=header(token)).json()
    assert [e["type"] for e in detail["payment_events"]].count("pay") == 1
    assert [e["to_status"] for e in detail["events"]].count("confirmed") == 1


def test_pay_validation_and_closed_payment_rejected(client):
    token = register(client, "closed")
    created = book(client, token, listing_id=5, check_in=days(1), check_out=days(2)).json()
    pno = created["payment_no"]

    bad = pay(client, token, pno, result="maybe")
    assert bad.status_code == 422

    assert client.post(f"/api/orders/{created['id']}/cancel", headers=header(token)).status_code == 200
    closed = pay(client, token, pno)
    assert closed.status_code == 409
    assert closed.json()["detail"]["code"] == "INVALID_STATE"


def test_mock_pay_disabled_when_real_provider_configured(client, monkeypatch):
    token = register(client, "gateway")
    created = book(client, token, listing_id=6, check_in=days(1), check_out=days(2)).json()
    monkeypatch.setenv("PAYMENT_PROVIDER", "stripe")
    resp = pay(client, token, created["payment_no"])
    assert resp.status_code == 404, "非 mock 网关下模拟支付接口必须禁用"


# ---- 异步回调验签与金额校验 ----

def _notify(client, payment_no, amount, status="paid", sign=None, provider="mock"):
    payload = {
        "payment_no": payment_no,
        "amount": amount,
        "status": status,
        "provider_trade_no": "GW-0001",
        "sign": sign if sign is not None else MockProvider().sign(payment_no, amount, status),
    }
    return client.post(f"/api/payments/notify/{provider}", json=payload)


def test_notify_valid_sign_confirms_order(client):
    token = register(client, "notify")
    created = book(client, token, listing_id=7, check_in=days(1), check_out=days(2)).json()
    pno = created["payment_no"]
    resp = _notify(client, pno, created["payment_amount"])
    assert resp.status_code == 200, resp.text
    assert resp.json()["code"] == "SUCCESS" and resp.json()["status"] == "paid"
    order = client.get("/api/orders", headers=header(token)).json()["items"][0]
    assert order["status"] == "confirmed" and order["payment_status"] == "paid"


def test_notify_bad_sign_rejected(client):
    token = register(client, "badsign")
    created = book(client, token, listing_id=8, check_in=days(1), check_out=days(2)).json()
    resp = _notify(client, created["payment_no"], created["payment_amount"], sign="forged")
    assert resp.status_code == 400
    assert client.get("/api/orders", headers=header(token)).json()["items"][0]["status"] == "pending_payment"


def test_notify_amount_mismatch_rejected_and_audited(client):
    token = register(client, "amount")
    created = book(client, token, listing_id=9, check_in=days(1), check_out=days(2)).json()
    pno = created["payment_no"]
    wrong = created["payment_amount"] - 100
    resp = _notify(client, pno, wrong)
    assert resp.status_code == 400
    assert "金额" in resp.json()["detail"]

    status = client.get(f"/api/payments/{pno}", headers=header(token)).json()
    assert status["status"] == "pending"
    assert "notify_reject" in [e["type"] for e in status["events"]]
    assert client.get("/api/orders", headers=header(token)).json()["items"][0]["status"] == "pending_payment"


def test_notify_unknown_provider_rejected(client):
    token = register(client, "provider")
    created = book(client, token, listing_id=10, check_in=days(1), check_out=days(2)).json()
    resp = _notify(client, created["payment_no"], created["payment_amount"], provider="paypal")
    assert resp.status_code == 404


# ---- 超时释放 ----

def test_expired_unpaid_order_closed_and_inventory_released(client):
    token = register(client, "timeout")
    created = book(client, token, listing_id=11, check_in=days(2), check_out=days(4)).json()
    assert remaining(client, 11, days(2), days(4)) == {
        days(2): INITIAL_ROOMS - 1, days(3): INITIAL_ROOMS - 1
    }
    force_expire(created["id"])

    # 读订单触发惰性扫描：订单取消、支付单关闭、库存回补
    order = client.get("/api/orders", headers=header(token)).json()["items"][0]
    assert order["status"] == "cancelled" and order["payment_status"] == "closed"
    assert order["can_pay"] is False
    assert remaining(client, 11, days(2), days(4)) == {
        days(2): INITIAL_ROOMS, days(3): INITIAL_ROOMS
    }
    # 超时后不能再支付
    late = pay(client, token, created["payment_no"])
    assert late.status_code == 409

    detail = client.get(f"/api/orders/{created['id']}", headers=header(token)).json()
    assert [e["to_status"] for e in detail["events"]] == ["pending_payment", "cancelled"]
    assert "timeout" in [e["type"] for e in detail["payment_events"]]
    stats = client.get("/api/orders/stats", headers=header(token)).json()
    assert stats["total_orders"] == 0 and stats["total_spent"] == 0


def test_expired_order_payment_returns_409(client):
    token = register(client, "latepay")
    created = book(client, token, listing_id=12, check_in=days(1), check_out=days(2)).json()
    force_expire(created["id"])
    resp = pay(client, token, created["payment_no"])
    assert resp.status_code == 409
    assert client.get("/api/orders", headers=header(token)).json()["items"][0]["status"] == "cancelled"


# ---- 取消与退款 ----

def test_cancel_pending_payment_closes_and_releases(client):
    token = register(client, "cancelpending")
    created = book(client, token, listing_id=13, check_in=days(1), check_out=days(3)).json()
    resp = client.post(f"/api/orders/{created['id']}/cancel", json={"reason": "改主意了"}, headers=header(token))
    assert resp.status_code == 200
    assert resp.json()["message"] == "取消成功"
    detail = client.get(f"/api/orders/{created['id']}", headers=header(token)).json()
    assert detail["order"]["status"] == "cancelled"
    assert detail["order"]["payment_status"] == "closed"
    assert remaining(client, 13, days(1), days(3)) == {days(1): INITIAL_ROOMS, days(2): INITIAL_ROOMS}
    assert "close" in [e["type"] for e in detail["payment_events"]]


def test_cancel_paid_order_refunds_in_full(client):
    token = register(client, "refund")
    created = book(client, token, listing_id=14, check_in=days(2), check_out=days(4)).json()
    assert pay(client, token, created["payment_no"]).status_code == 200

    resp = client.post(f"/api/orders/{created['id']}/cancel", headers=header(token))
    assert resp.status_code == 200, resp.text
    assert "退款" in resp.json()["message"]
    assert f"¥{created['total_price']}" in resp.json()["message"]

    detail = client.get(f"/api/orders/{created['id']}", headers=header(token)).json()
    assert detail["order"]["status"] == "cancelled"
    assert detail["order"]["payment_status"] == "refunded"
    assert "refund" in [e["type"] for e in detail["payment_events"]]
    assert remaining(client, 14, days(2), days(4)) == {days(2): INITIAL_ROOMS, days(3): INITIAL_ROOMS}
    stats = client.get("/api/orders/stats", headers=header(token)).json()
    assert stats["total_orders"] == 0 and stats["total_spent"] == 0

    # 已退款支付单不能再支付
    again = pay(client, token, created["payment_no"])
    assert again.status_code == 409


def test_cancel_after_check_in_rejected_even_if_paid(client):
    token = register(client, "checkedin")
    created = book(client, token, listing_id=15, check_in=days(0), check_out=days(2)).json()
    assert pay(client, token, created["payment_no"]).status_code == 200
    oid = created["id"]
    assert client.post(f"/api/orders/{oid}/check-in", headers=header(token)).status_code == 200
    assert client.post(f"/api/orders/{oid}/cancel", headers=header(token)).status_code == 409
    detail = client.get(f"/api/orders/{oid}", headers=header(token)).json()
    assert detail["order"]["payment_status"] == "paid", "取消被拒后支付单不应被退款"


# ---- 权限隔离 ----

def test_other_user_cannot_query_or_pay_payment(client):
    owner = register(client, "payowner")
    attacker = register(client, "payattacker")
    created = book(client, owner, listing_id=16, check_in=days(1), check_out=days(2)).json()
    pno = created["payment_no"]

    assert client.get(f"/api/payments/{pno}", headers=header(attacker)).status_code == 404
    assert pay(client, attacker, pno).status_code == 404
    assert client.post(f"/api/orders/{created['id']}/cancel", headers=header(attacker)).status_code == 404

    # 订单仍为待支付，原主可正常支付
    assert pay(client, owner, pno).status_code == 200
    assert client.get("/api/orders", headers=header(owner)).json()["items"][0]["status"] == "confirmed"


def test_unauthenticated_payment_access_rejected(client):
    """未携带本人凭证访问支付单：按不存在处理（404），不泄露他人支付信息。"""
    token = register(client, "authpay")
    created = book(client, token, listing_id=17, check_in=days(1), check_out=days(2)).json()
    assert client.get(f"/api/payments/{created['payment_no']}").status_code == 404
    assert client.post(
        f"/api/payments/{created['payment_no']}/pay", json={"result": "success"}
    ).status_code == 404
    # 支付单仍为待支付，未被他人在匿名身份下改动
    assert client.get(
        f"/api/payments/{created['payment_no']}", headers=header(token)
    ).json()["status"] == "pending"


# ---- 并发：支付成功与取消/超时竞争 ----

def test_concurrent_pay_and_cancel_stay_consistent(client):
    """支付成功与用户取消同时发生：终态必须一致，库存不能泄漏或双扣。"""
    token = register(client, "race")
    created = book(client, token, listing_id=18, check_in=days(1), check_out=days(3)).json()
    oid, pno = created["id"], created["payment_no"]
    barrier = threading.Barrier(2)
    results = {}

    def do_pay():
        barrier.wait()
        with TestClient(app) as c:
            results["pay"] = c.post(
                f"/api/payments/{pno}/pay", json={"result": "success"}, headers=header(token)
            ).status_code

    def do_cancel():
        barrier.wait()
        with TestClient(app) as c:
            results["cancel"] = c.post(
                f"/api/orders/{oid}/cancel", json={"reason": ""}, headers=header(token)
            ).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda fn: fn(), [do_pay, do_cancel]))

    detail = client.get(f"/api/orders/{oid}", headers=header(token)).json()
    order, payment = detail["order"], detail["order"]["payment_status"]
    if order["status"] == "cancelled":
        assert payment in ("closed", "refunded")
        # 取消/退款后库存必须完整回补
        assert remaining(client, 18, days(1), days(3)) == {
            days(1): INITIAL_ROOMS, days(2): INITIAL_ROOMS
        }
    else:
        # 支付先成功且取消未生效：只能是 confirmed + paid
        assert order["status"] == "confirmed" and payment == "paid"
        assert remaining(client, 18, days(1), days(3)) == {
            days(1): INITIAL_ROOMS - 1, days(2): INITIAL_ROOMS - 1
        }
    assert results["pay"] in (200, 409)
    assert results["cancel"] in (200, 409)


def test_concurrent_pay_and_timeout_single_winner(client):
    """支付成功与超时关闭竞争：条件更新保证只有一方生效。"""
    token = register(client, "racetimeout")
    created = book(client, token, listing_id=19, check_in=days(1), check_out=days(2)).json()
    oid, pno = created["id"], created["payment_no"]
    force_expire(oid)
    barrier = threading.Barrier(2)
    results = {}

    def do_pay():
        barrier.wait()
        with TestClient(app) as c:
            results["pay"] = c.post(
                f"/api/payments/{pno}/pay", json={"result": "success"}, headers=header(token)
            ).status_code

    def do_scan():
        barrier.wait()
        with TestClient(app) as c:
            results["scan"] = c.get("/api/orders", headers=header(token)).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda fn: fn(), [do_pay, do_scan]))

    detail = client.get(f"/api/orders/{oid}", headers=header(token)).json()
    order, payment = detail["order"], detail["order"]["payment_status"]
    assert (order["status"], payment) in (("cancelled", "closed"), ("confirmed", "paid"))
    if order["status"] == "cancelled":
        assert results["pay"] == 409
        assert remaining(client, 19, days(1), days(2)) == {days(1): INITIAL_ROOMS}
