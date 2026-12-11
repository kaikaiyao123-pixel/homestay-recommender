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


def test_repeated_feedback_does_not_accumulate(client):
    """同一用户反复 dislike 同一房源，只按最新一条计分。"""
    base = score_of(recommend_for(client, "user-A"), 1)
    for _ in range(3):
        client.post(
            "/api/feedback",
            json={"listing_id": 1, "action": "dislike", "client_id": "user-A"},
        )
    after = score_of(recommend_for(client, "user-A"), 1)
    assert after == base - 30, "3 次 dislike 应只计一次 -30"


def test_latest_intent_overrides_previous(client):
    """先收藏后改不喜欢，最终按最新意图 -30 计分。"""
    base = score_of(recommend_for(client, "user-A"), 1)
    client.post("/api/feedback", json={"listing_id": 1, "action": "favorite", "client_id": "user-A"})
    client.post("/api/feedback", json={"listing_id": 1, "action": "dislike", "client_id": "user-A"})
    after = score_of(recommend_for(client, "user-A"), 1)
    assert after == base - 30, "最新意图 dislike 应覆盖此前的 favorite"
    stored = client.get("/api/feedback", params={"client_id": "user-A"}).json()
    assert len(stored) == 1 and stored[0]["action"] == "dislike"


def test_upsert_keeps_single_row(client):
    """数据库层面同一用户+房源只保留一行。"""
    for action in ["favorite", "skip", "dislike"]:
        client.post(
            "/api/feedback",
            json={"listing_id": 2, "action": action, "client_id": "user-A"},
        )
    with sqlite3.connect(database.DB_PATH) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM feedback WHERE client_id='user-A' AND listing_id=2"
        ).fetchone()[0]
    assert count == 1


def test_legacy_duplicates_deduplicated(tmp_path, monkeypatch):
    """旧库中存在重复反馈时，迁移后只保留最新一条。"""
    db_path = tmp_path / "dup.db"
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
        conn.execute("INSERT INTO feedback (listing_id, action, reason) VALUES (1, 'dislike', '')")
    monkeypatch.setattr(database, "DB_PATH", db_path)

    with TestClient(app):
        loaded = database.load_feedback("anonymous")

    assert len(loaded) == 1
    assert loaded[0].action == "dislike", "应保留 id 最大（最新）的一条"
