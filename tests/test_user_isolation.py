"""用户标识与反馈隔离测试。"""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from app import database
from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")
    with TestClient(app) as c:
        yield c


def recommend_for(client, client_id):
    """获取指定用户的推荐结果。"""
    resp = client.post(
        "/api/recommend",
        json={
            "preference": {"destination": "大理", "tags": ["湖景"], "budget_max": 100000},
            "limit": 40,
            "client_id": client_id,
        },
    )
    return resp.json()


def score_of(results, listing_id):
    return next(item["score"] for item in results if item["listing"]["id"] == listing_id)


def test_feedback_scoped_to_user(client):
    """用户 A 的 dislike 不得影响用户 B 的推荐。"""
    base_a = score_of(recommend_for(client, "user-A"), 1)
    base_b = score_of(recommend_for(client, "user-B"), 1)

    client.post(
        "/api/feedback",
        json={"listing_id": 1, "action": "dislike", "client_id": "user-A"},
    )

    after_a = score_of(recommend_for(client, "user-A"), 1)
    after_b = score_of(recommend_for(client, "user-B"), 1)
    assert after_a < base_a, "用户 A 的 dislike 应降低其自身推荐分"
    assert after_b == base_b, "用户 B 不应受用户 A 反馈影响"


def test_feedback_list_filtered_by_user(client):
    """反馈查询按用户隔离。"""
    client.post("/api/feedback", json={"listing_id": 1, "action": "favorite", "client_id": "user-A"})
    client.post("/api/feedback", json={"listing_id": 2, "action": "skip", "client_id": "user-B"})

    a = client.get("/api/feedback", params={"client_id": "user-A"}).json()
    b = client.get("/api/feedback", params={"client_id": "user-B"}).json()
    assert len(a) == 1 and a[0]["listing_id"] == 1
    assert len(b) == 1 and b[0]["listing_id"] == 2
    assert all(item["client_id"] == "user-A" for item in a)


def test_default_client_id_is_anonymous(client):
    """不传 client_id 时归入 anonymous，保持向后兼容。"""
    client.post("/api/feedback", json={"listing_id": 3, "action": "favorite"})
    anonymous = client.get("/api/feedback").json()
    assert len(anonymous) == 1
    assert anonymous[0]["client_id"] == "anonymous"


def test_legacy_database_migration(tmp_path, monkeypatch):
    """旧库（无 client_id 列）应被自动迁移且不丢数据。"""
    db_path = tmp_path / "legacy.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                listing_id INTEGER NOT NULL,
                action TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT ''
            )
            """
        )
        conn.execute("INSERT INTO feedback (listing_id, action, reason) VALUES (1, 'favorite', '')")
    monkeypatch.setattr(database, "DB_PATH", db_path)

    with TestClient(app):
        loaded = database.load_feedback("anonymous")

    assert len(loaded) == 1
    assert loaded[0].client_id == "anonymous"
