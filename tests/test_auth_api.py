"""认证 API 集成测试：注册登录、身份收敛、用户隔离、游客兼容。"""

import pytest
from fastapi.testclient import TestClient

from app import database
from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "auth_api.db")
    with TestClient(app) as c:
        yield c


def register(client, username, password, guest=""):
    return client.post("/api/register", json={
        "username": username, "password": password, "guest_client_id": guest,
    })


def auth_header(token):
    return {"Authorization": f"Bearer {token}"}


def score_of(results, listing_id):
    return next(r["score"] for r in results if r["listing"]["id"] == listing_id)


def recommend(client, token=None, client_id="guest"):
    headers = auth_header(token) if token else {}
    return client.post("/api/recommend", json={
        "preference": {"destination": "大理", "tags": ["湖景"], "budget_max": 100000},
        "limit": 40, "client_id": client_id,
    }, headers=headers).json()


def test_register_and_login_roundtrip(client):
    r = register(client, "alice", "password123")
    assert r.status_code == 200
    data = r.json()
    assert data["user_id"] > 0 and data["access_token"]
    assert data["token_type"] == "bearer"

    login = client.post("/api/login", json={"username": "alice", "password": "password123"})
    assert login.status_code == 200
    assert login.json()["user_id"] == data["user_id"]


def test_duplicate_username_rejected(client):
    register(client, "bob", "password123")
    again = register(client, "bob", "another-pw")
    assert again.status_code == 409


def test_wrong_password_rejected(client):
    register(client, "carol", "correct-pw")
    bad = client.post("/api/login", json={"username": "carol", "password": "wrong-pw"})
    assert bad.status_code == 401


def test_forged_token_rejected(client):
    bad = client.post("/api/recommend", json={
        "preference": {"destination": "大理"}, "client_id": "x",
    }, headers={"Authorization": "Bearer forged.token.here"})
    assert bad.status_code == 401


def test_malformed_auth_header_rejected(client):
    bad = client.post("/api/recommend", json={
        "preference": {"destination": "大理"},
    }, headers={"Authorization": "Token abc"})
    assert bad.status_code == 401


def test_me_endpoint(client):
    token = register(client, "dave", "password123").json()["access_token"]
    me = client.get("/api/me", headers=auth_header(token))
    assert me.status_code == 200
    assert me.json()["client_id"].startswith("u_")

    anon = client.get("/api/me")
    assert anon.status_code == 401


def test_token_identity_overrides_body_client_id(client):
    """携带 token 时，请求体里的 client_id 不得影响身份。"""
    token = register(client, "erin", "password123").json()["access_token"]

    # 用 token 写入 dislike；请求体声称是另一个 client_id
    client.post("/api/feedback", json={
        "listing_id": 1, "action": "dislike", "client_id": "attacker",
    }, headers=auth_header(token))

    # 用 token 读取自己的反馈；伪造 u_ 前缀读取他人在新模型下被拒绝
    u_feedback = client.get("/api/feedback", headers=auth_header(token)).json()
    a_feedback = client.get("/api/feedback", params={"client_id": "attacker"}).json()
    assert any(f["listing_id"] == 1 for f in u_feedback)
    assert a_feedback == []

    # 安全闸门：无凭证时自报 u_ / v_ 前缀身份必须被拒绝（防串号）
    for forged in ["u_1", "v_abc"]:
        denied = client.get("/api/feedback", params={"client_id": forged})
        assert denied.status_code == 401, f"自报 {forged} 应被拒绝"


def test_users_are_isolated(client):
    """两个登录用户的反馈互不影响。"""
    t1 = register(client, "user1", "password123").json()["access_token"]
    t2 = register(client, "user2", "password123").json()["access_token"]

    base1 = score_of(recommend(client, t1), 1)
    base2 = score_of(recommend(client, t2), 1)

    client.post("/api/feedback", json={
        "listing_id": 1, "action": "dislike",
    }, headers=auth_header(t1))

    assert score_of(recommend(client, t1), 1) < base1
    assert score_of(recommend(client, t2), 1) == base2


def test_guest_mode_still_works(client):
    """不带 token 时游客模式保持向后兼容。"""
    client.post("/api/feedback", json={
        "listing_id": 1, "action": "dislike", "client_id": "guest-1",
    })
    rows = client.get("/api/feedback", params={"client_id": "guest-1"}).json()
    assert len(rows) == 1 and rows[0]["action"] == "dislike"


def test_guest_feedback_migrated_on_register(client):
    """注册时把游客反馈迁移到新用户。"""
    client.post("/api/feedback", json={
        "listing_id": 3, "action": "favorite", "client_id": "guest-migrate",
    })
    r = register(client, "frank", "password123", guest="guest-migrate")
    assert r.json()["migrated"] == 1

    uid = r.json()["user_id"]
    assert client.get("/api/feedback", params={"client_id": f"u_{uid}"}).json()
    assert client.get("/api/feedback", params={"client_id": "guest-migrate"}).json() == []
