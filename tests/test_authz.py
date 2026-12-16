"""鉴权与越权防护测试（防止用户数据串号）。

覆盖统一身份优先级：JWT > 签名游客 Cookie > legacy client_id，
以及关键安全闸门：禁止自报 u_/v_ 前缀、Cookie 防伪造、迁移防劫持。
"""

import jwt as jwt_lib
import pytest
from fastapi.testclient import TestClient

from app import auth, database
from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "authz.db")
    with TestClient(app) as c:
        yield c


def register(client, name):
    resp = client.post("/api/register", json={"username": name, "password": "password123"})
    assert resp.status_code == 200
    return resp.json()


def auth_header(token):
    return {"Authorization": f"Bearer {token}"}


def feedback_on(client, listing_id, action, headers=None, params=None):
    return client.post(
        "/api/feedback", json={"listing_id": listing_id, "action": action},
        headers=headers or {}, params=params or {},
    )


# ---- 身份来源优先级 ----

def test_self_reported_user_prefix_rejected(client):
    """无凭证时自报 u_ 前缀（冒充登录用户）必须 401。"""
    for endpoint in ["/api/feedback", "/api/recommend"]:
        if endpoint == "/api/feedback":
            resp = client.get(endpoint, params={"client_id": "u_2"})
        else:
            resp = client.post(endpoint, json={
                "preference": {"destination": "大理"}, "client_id": "u_2",
            })
        assert resp.status_code == 401, f"{endpoint} 应拒绝自报 u_ 身份"


def test_self_reported_visitor_prefix_rejected(client):
    """无凭证时自报 v_ 前缀（伪造游客凭证）必须 401。"""
    resp = client.get("/api/feedback", params={"client_id": "v_forged"})
    assert resp.status_code == 401


def test_forged_visitor_cookie_rejected(client):
    """伪造的游客 Cookie（签名不匹配）必须 401，不能降级到 body 串号。"""
    forged = jwt_lib.encode(
        {"vid": "v_victim", "scope": "visitor"},
        "wrong-secret-key-that-is-long-enough-32b", algorithm="HS256",
    )
    client.cookies.set(auth.VISITOR_COOKIE, forged)
    resp = client.get("/api/feedback")
    assert resp.status_code == 401


def test_valid_visitor_cookie_establishes_identity(client):
    """服务端签发的游客凭证能建立持久身份，且优先于 body client_id。"""
    visitor = client.get("/api/visitor")
    assert visitor.status_code == 200
    vid = visitor.json()["client_id"]
    assert vid.startswith(auth.VISITOR_PREFIX)
    assert client.cookies.get(auth.VISITOR_COOKIE), "应写入 Cookie"

    feedback_on(client, 5, "favorite", params={"client_id": "attacker"})
    rows = client.get("/api/feedback").json()
    assert len(rows) == 1
    assert rows[0]["client_id"] == vid, "身份应来自 Cookie 而非 body"


def test_jwt_overrides_visitor_cookie(client):
    """同时存在 JWT 与游客 Cookie 时，登录身份优先且不串到游客身份。"""
    token = register(client, "alice")["access_token"]
    client.get("/api/visitor")  # 写入游客 Cookie

    feedback_on(client, 6, "favorite", headers=auth_header(token))

    # 带 token 读取：登录身份 u_1 看到自己的反馈
    logged_rows = client.get("/api/feedback", headers=auth_header(token)).json()
    assert len(logged_rows) == 1
    assert logged_rows[0]["client_id"] == "u_1"

    # 不带 token 读到的是游客身份，看不到登录用户的数据（不串号）
    visitor_rows = client.get("/api/feedback").json()
    assert visitor_rows == []


# ---- 用户隔离 ----

def test_two_users_cannot_read_each_other(client):
    """两个登录用户互相读不到对方的反馈。"""
    t1 = register(client, "user1")["access_token"]
    t2 = register(client, "user2")["access_token"]
    feedback_on(client, 7, "dislike", headers=auth_header(t1))

    assert client.get("/api/feedback", headers=auth_header(t1)).json()
    assert client.get("/api/feedback", headers=auth_header(t2)).json() == []


def test_chat_session_isolation(client):
    """客服会话不可跨用户读取。"""
    t1 = register(client, "chat1")["access_token"]
    t2 = register(client, "chat2")["access_token"]
    c1 = client.post("/api/chat", json={"message": "你好"}, headers=auth_header(t1)).json()
    session_id = c1["session_id"]

    assert client.get(
        "/api/chat/history", params={"session_id": session_id}, headers=auth_header(t1)
    ).status_code == 200
    assert client.get(
        "/api/chat/history", params={"session_id": session_id}, headers=auth_header(t2)
    ).status_code == 403


# ---- 迁移防劫持 ----

def test_migration_cannot_steal_user_feedback(client):
    """注册时伪造 guest_client_id=u_1 不得迁移登录用户 1 的反馈。"""
    t1 = register(client, "victim")["access_token"]
    feedback_on(client, 8, "favorite", headers=auth_header(t1))

    stolen = client.post("/api/register", json={
        "username": "attacker", "password": "password123", "guest_client_id": "u_1",
    })
    assert stolen.status_code == 200
    assert stolen.json()["migrated"] == 0, "不得迁移他人 u_ 身份的反馈"


# ---- 凭证校验 ----

def test_malformed_and_forged_token_rejected(client):
    for header in ["Token abc", "Bearer forged.token.here"]:
        resp = client.get("/api/me", headers={"Authorization": header})
        assert resp.status_code == 401


def test_visitor_scope_cannot_be_used_as_login(client):
    """游客凭证不能冒充登录 token（scope 校验）。"""
    visitor_token = auth.issue_visitor_token(auth.new_visitor_id())
    resp = client.get("/api/me", headers={"Authorization": f"Bearer {visitor_token}"})
    assert resp.status_code in (401, 422), "游客凭证不应通过登录身份校验"
