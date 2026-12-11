"""FastAPI 接口集成测试。"""

import pytest
from fastapi.testclient import TestClient

from app import database
from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    """每个测试使用独立的临时数据库。"""
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")
    with TestClient(app) as c:
        yield c


def test_health(client):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


def test_frontend_homepage(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert "民宿房源智能推荐" in resp.text


def test_list_listings(client):
    resp = client.get("/api/listings")
    assert resp.status_code == 200
    assert len(resp.json()) == 40


def test_filter_by_destination(client):
    resp = client.get("/api/listings", params={"destination": "大理"})
    data = resp.json()
    assert len(data) == 4
    assert all(item["location"].startswith("大理") for item in data)


def test_filter_by_tag(client):
    resp = client.get("/api/listings", params={"tag": "海景"})
    data = resp.json()
    assert data
    assert all("海景" in item["tags"] for item in data)


def test_listing_detail_and_404(client):
    resp = client.get("/api/listings/1")
    assert resp.status_code == 200
    assert resp.json()["id"] == 1
    assert client.get("/api/listings/999").status_code == 404


def test_tags_and_destinations(client):
    assert "海景" in client.get("/api/tags").json()["tags"]
    assert "大理" in client.get("/api/destinations").json()["destinations"]


def test_recommend_endpoint(client):
    payload = {
        "preference": {
            "destination": "大理",
            "budget_min": 0,
            "budget_max": 600,
            "guests": 2,
            "tags": ["湖景", "文艺"],
        },
        "limit": 3,
    }
    resp = client.post("/api/recommend", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 3
    scores = [item["score"] for item in data]
    assert scores == sorted(scores, reverse=True)
    assert data[0]["reasons"]


def test_feedback_roundtrip(client):
    payload = {"listing_id": 1, "action": "favorite", "reason": ""}
    resp = client.post("/api/feedback", json=payload)
    assert resp.status_code == 200
    stored = client.get("/api/feedback").json()
    assert len(stored) == 1
    assert stored[0]["listing_id"] == 1


def test_invalid_feedback_rejected(client):
    resp = client.post("/api/feedback", json={"listing_id": 1, "action": "bad"})
    assert resp.status_code == 400


def test_recommend_degraded_flag_via_api(client):
    payload = {
        "preference": {"destination": "北极", "tags": [], "budget_max": 100000},
        "limit": 5,
    }
    resp = client.post("/api/recommend", json=payload)
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 5
    assert all(item["degraded"] for item in data)
    assert "北极" in data[0]["reasons"][0]


def test_recommend_rejects_invalid_budget(client):
    payload = {
        "preference": {"budget_min": 800, "budget_max": 200},
        "limit": 5,
    }
    resp = client.post("/api/recommend", json=payload)
    assert resp.status_code == 422


def test_feedback_affects_recommendation(client):
    payload = {
        "preference": {"destination": "大理", "tags": ["湖景"], "budget_max": 100000},
        "limit": 40,
    }
    before = client.post("/api/recommend", json=payload).json()
    score_before = next(x["score"] for x in before if x["listing"]["id"] == 1)

    client.post("/api/feedback", json={"listing_id": 1, "action": "dislike", "reason": "测试"})

    after = client.post("/api/recommend", json=payload).json()
    score_after = next(x["score"] for x in after if x["listing"]["id"] == 1)
    assert score_after < score_before, "dislike 反馈应降低该房源得分"
