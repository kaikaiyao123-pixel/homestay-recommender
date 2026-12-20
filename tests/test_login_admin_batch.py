"""登录单查询与后台房源列表批量查询守护测试。

- 登录原来分别调用 get_user_by_name / is_admin_user / get_user_role，三次独立事务
  （每次含 init_db + 连接 + 查询，约 17ms）；合并为 get_user_auth_by_name 一次查询。
- 后台房源列表原来对 40 个房源逐个调用 get_listing_override / count_listing_images /
  get_available_rooms（120 次事务 + 120 次 init_db）；改为覆盖层、图片数、余量+封面全部批量。
"""

import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app import auth, database
from app.main import app

ADMIN_NAME = "batchadmin"
ADMIN_PWD = "batch-admin-123"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("ADMIN_USERNAME", ADMIN_NAME)
    monkeypatch.setenv("ADMIN_PASSWORD", ADMIN_PWD)
    monkeypatch.setattr(database, "DB_PATH", Path(tempfile.mkdtemp()) / "batch.db")
    monkeypatch.setattr(database, "DATABASE_URL", "")
    database._reset_engine()
    with TestClient(app) as c:
        yield c


def test_get_user_auth_by_name_matches_three_calls(client):
    """单查询结果与旧三函数口径一致（含 role=admin 与旧 is_admin 列兼容）。"""
    uid = database.create_user("alice", auth.hash_password("pw"))
    row = database.get_user_auth_by_name("alice")
    assert row is not None
    assert row[:2] == database.get_user_by_name("alice")
    assert row[2] == database.get_user_role(uid)[0]
    assert row[3] == database.is_admin_user(uid)

    with database._conn() as conn:
        conn.execute(text("UPDATE users SET role='admin' WHERE id=:i"), {"i": uid})
    row = database.get_user_auth_by_name("alice")
    assert row[2] == "admin" and row[3] is True
    assert row[3] == database.is_admin_user(uid)

    with database._conn() as conn:
        conn.execute(text("UPDATE users SET role='user', is_admin=1 WHERE id=:i"), {"i": uid})
    row = database.get_user_auth_by_name("alice")
    assert row[3] is True and row[3] == database.is_admin_user(uid)

    assert database.get_user_auth_by_name("nobody") is None


def test_login_uses_single_auth_query(client, monkeypatch):
    """登录不再分别调用 get_user_by_name / is_admin_user / get_user_role。"""
    def forbidden(*a, **kw):
        raise AssertionError("登录不应再走旧的三次查询")

    monkeypatch.setattr("app.main.get_user_by_name", forbidden, raising=False)
    monkeypatch.setattr("app.main.is_admin_user", forbidden, raising=False)
    monkeypatch.setattr("app.main.get_user_role", forbidden, raising=False)

    r = client.post("/api/login", json={"username": ADMIN_NAME, "password": ADMIN_PWD})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["role"] == "admin" and body["is_admin"] is True


def test_admin_listings_batches_and_fields(client, monkeypatch):
    """后台列表不逐条查 override/图片数/余量，且字段取值正确。"""
    r = client.post("/api/login", json={"username": ADMIN_NAME, "password": ADMIN_PWD})
    assert r.status_code == 200, r.text
    headers = {"Authorization": "Bearer " + r.json()["access_token"]}

    database.add_listing_image(1, "x.jpg", 100, 100, 10, "x.jpg", 0)
    database.set_listing_online(1, False)
    database.set_available_rooms(2, 1)

    def forbidden(*a, **kw):
        raise AssertionError("后台列表不应逐条查询")

    monkeypatch.setattr("app.main.get_listing_override", forbidden, raising=False)
    monkeypatch.setattr("app.main.count_listing_images", forbidden, raising=False)
    monkeypatch.setattr("app.main.get_available_rooms", forbidden, raising=False)

    resp = client.get("/api/admin/listings", headers=headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["count"] == 40
    by_id = {it["id"]: it for it in data["items"]}
    assert by_id[1]["has_override"] is True and by_id[1]["is_online"] is False
    assert by_id[1]["image_count"] == 1 and by_id[1]["cover_url"] == "/uploads/x.jpg"
    assert by_id[2]["remaining_today"] == 1
    assert by_id[3]["remaining_today"] == database.INITIAL_ROOMS
    assert by_id[3]["has_override"] is False and by_id[3]["image_count"] == 0
