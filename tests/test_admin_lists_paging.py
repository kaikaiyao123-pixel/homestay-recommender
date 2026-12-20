"""后台支付/反馈/会话列表：SQL 侧筛选分页与单事务用户映射守护测试。

旧实现把整表读进 Python 再筛选/切片，并额外用独立连接取用户映射；
改为 SQL WHERE/LIMIT/OFFSET 分页，COUNT 返回总数，用户映射在同一事务内取回。
"""

import tempfile
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import database, images
from app.main import app

ADMIN_NAME = "pageadmin"
ADMIN_PWD = "admin-pass-123"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ADMIN_USERNAME", ADMIN_NAME)
    monkeypatch.setenv("ADMIN_PASSWORD", ADMIN_PWD)
    monkeypatch.setattr(database, "DB_PATH", Path(tempfile.mkdtemp()) / "page.db")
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


def test_admin_list_payments_sql_filter_and_paging(client, monkeypatch):
    a = _admin_headers(client)
    u = {"Authorization": "Bearer " + _token(client, "payviewer")}
    created = [
        _book_paid(client, u, 14, _days(20), _days(21)),
        _book_paid(client, u, 14, _days(22), _days(23)),
        _book_paid(client, u, 14, _days(24), _days(25)),
    ]

    # 预热 init_db，避免把初始化查询计入
    database.admin_list_payments(limit=1)
    calls = []
    orig = database._exec

    def counting(conn, sql, params=None):
        s = " ".join(str(sql).split())
        if s.upper().startswith("SELECT"):
            calls.append(s)
        return orig(conn, sql, params)

    monkeypatch.setattr(database, "_exec", counting)
    total, items = database.admin_list_payments(limit=2)
    monkeypatch.setattr(database, "_exec", orig)
    pay_sql = [c for c in calls if "payments" in c.lower()]
    assert total == 3 and len(items) == 2
    assert len(pay_sql) == 2, "支付列表应为 COUNT + 分页两条查询，实际 %d 条" % len(pay_sql)
    assert "LIMIT" in pay_sql[-1].upper(), "分页应在 SQL 侧完成"
    assert items[0]["payment_no"] == created[2]["payment_no"]
    assert items[0]["amount_yuan"] == created[2]["total_price"]
    assert "booking_code" in items[0] and "booking_status" in items[0]

    total2, page2 = database.admin_list_payments(limit=2, offset=2)
    assert total2 == 3 and len(page2) == 1
    assert page2[0]["payment_no"] == created[0]["payment_no"]

    assert database.admin_list_payments(status="paid")[0] == 3
    assert database.admin_list_payments(status="closed")[0] == 0
    assert database.admin_list_payments(keyword=created[1]["payment_no"].lower())[0] == 1
    assert database.admin_list_payments(keyword=created[1]["code"].lower())[0] >= 1

    # 路由层返回结构保持一致
    resp = client.get("/api/admin/payments?limit=1&offset=1", headers=a)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["total"] == 3 and len(body["items"]) == 1
    assert body["items"][0]["payment_no"] == created[1]["payment_no"]


def test_admin_feedback_and_chat_paging_in_single_tx(client, monkeypatch):
    a = _admin_headers(client)
    _token(client, "listuser")
    users = client.get("/api/admin/users", headers=a).json()["items"]
    uid = next(x["id"] for x in users if x["username"] == "listuser")

    with database._conn() as conn:
        for i in range(5):
            conn.execute(text(
                "INSERT INTO feedback (listing_id, action, reason, client_id, updated_at) "
                "VALUES (:lid, 'favorite', :r, :cid, :ts)"
            ), {"lid": 100 + i, "r": "probe-%d" % i, "cid": "u_%d" % uid,
                "ts": 1700000000000 + i})
        for i in range(5):
            sid = "page_sess_%02d" % i
            conn.execute(text(
                "INSERT INTO chat_sessions (id, client_id, created_at) VALUES (:sid, :cid, :ts)"
            ), {"sid": sid, "cid": "u_%d" % uid, "ts": 1700000000000 + i})
            for j in range(i % 3 + 1):
                conn.execute(text(
                    "INSERT INTO chat_messages (session_id, role, content, created_at) "
                    "VALUES (:sid, 'user', :c, :ts)"
                ), {"sid": sid, "c": "m-%d-%d" % (i, j), "ts": 1700000000000 + j})

    def forbid_usernames():
        raise AssertionError("列表接口不应单独调用 _usernames 开新连接")

    monkeypatch.setattr(database, "_usernames", forbid_usernames)

    calls = []
    orig = database._exec

    def counting(conn, sql, params=None):
        s = " ".join(str(sql).split())
        if s.upper().startswith("SELECT"):
            calls.append(s)
        return orig(conn, sql, params)

    monkeypatch.setattr(database, "_exec", counting)
    total, items = database.admin_list_feedback(limit=2, offset=0)
    fb_calls = len(calls)
    fb_sql = [c for c in calls if "feedback" in c.lower()]
    calls.clear()
    total_s, sessions = database.admin_list_chat_sessions(limit=2, offset=0)
    chat_calls = len(calls)
    chat_sql = [c for c in calls if "chat_sessions" in c.lower()]
    monkeypatch.setattr(database, "_exec", orig)

    assert total == 5 and len(items) == 2
    assert len(fb_sql) == 2, "反馈列表应为 COUNT + 分页两条查询"
    assert any("LIMIT" in c.upper() for c in fb_sql), "反馈分页应在 SQL 侧完成"
    assert fb_calls == 5, "反馈列表应只有 init_db(2) + COUNT + 分页 + 用户映射"
    assert all(x["username"] == "listuser" for x in items)
    assert all("updated_at_iso" in x for x in items)
    assert [x["reason"] for x in items] == ["probe-4", "probe-3"]

    total2, fb_page2 = database.admin_list_feedback(limit=2, offset=4)
    assert total2 == 5 and len(fb_page2) == 1 and fb_page2[0]["reason"] == "probe-0"

    assert total_s == 5 and len(sessions) == 2
    assert len(chat_sql) == 2, "会话列表应为 COUNT + 分页两条查询"
    assert any("LIMIT" in c.upper() for c in chat_sql), "会话分页应在 SQL 侧完成"
    assert chat_calls == 5, "会话列表应只有 init_db(2) + COUNT + 分页 + 用户映射"
    assert sessions[0]["id"] == "page_sess_04" and sessions[0]["message_count"] == 2
    assert sessions[0]["username"] == "listuser" and "created_at_iso" in sessions[0]
    total3, sess_page2 = database.admin_list_chat_sessions(limit=2, offset=4)
    assert total3 == 5 and len(sess_page2) == 1 and sess_page2[0]["id"] == "page_sess_00"

    # 路由层返回结构保持一致
    assert client.get("/api/admin/feedback?limit=1", headers=a).json()["total"] == 5
    assert client.get("/api/admin/chat/sessions?limit=1", headers=a).json()["total"] == 5
