"""地图找房测试：GCJ-02 近似坐标、视野/标签/价格过滤、按日期余量与参数校验。"""

import tempfile
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import database
from app.database import INITIAL_ROOMS, today_local
from app.main import app
from app.seed import DESTINATIONS, load_listings


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", Path(tempfile.mkdtemp()) / "map.db")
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


def test_all_listings_have_valid_gcj02_coordinates():
    """40 条房源都有合法坐标，且落在对应目的地附近（近似到片区中心）。"""
    listings = load_listings()
    assert len(listings) == 40
    for item in listings:
        assert item.lat is not None and item.lng is not None, f"{item.id} 缺少坐标"
        # 中国大陆大致范围（GCJ-02）
        assert 18 <= item.lat <= 54, f"{item.id} 纬度越界: {item.lat}"
        assert 73 <= item.lng <= 135, f"{item.id} 经度越界: {item.lng}"


def test_coordinates_grouped_by_destination():
    """同一目的地的 4 条房源坐标彼此靠近（跨度不超过 1 度），避免误落到其他城市。"""
    listings = load_listings()
    for dest in DESTINATIONS:
        group = [x for x in listings if x.location.split("·")[0] == dest]
        assert len(group) == 4, f"{dest} 应有 4 条房源"
        lats = [x.lat for x in group]
        lngs = [x.lng for x in group]
        assert max(lats) - min(lats) <= 1.0, f"{dest} 纬度跨度过大"
        assert max(lngs) - min(lngs) <= 1.0, f"{dest} 经度跨度过大"


def test_map_listings_returns_all_markers_with_default_dates(client):
    data = client.get("/api/map/listings").json()
    assert data["count"] == 40 and len(data["items"]) == 40
    today = today_local()
    assert data["check_in"] == today.isoformat()
    assert data["check_out"] == (today + timedelta(days=1)).isoformat()
    assert data["nights"] == 1
    first = data["items"][0]
    for key in ("id", "title", "location", "lat", "lng", "price_per_night", "rating", "tags"):
        assert key in first, f"标记缺少字段 {key}"
    assert first["available_rooms"] == INITIAL_ROOMS


def test_map_listings_destination_filter(client):
    data = client.get("/api/map/listings", params={"destination": "厦门"}).json()
    assert data["count"] == 4
    assert all(item["location"].startswith("厦门·") for item in data["items"])


def test_map_listings_tags_are_and_filter(client):
    data = client.get("/api/map/listings", params={"tags": "海景,泳池"}).json()
    ids = {item["id"] for item in data["items"]}
    assert ids == {17, 18}, f"应仅命中同时带海景+泳池的房源，实际 {ids}"
    for item in data["items"]:
        assert "海景" in item["tags"] and "泳池" in item["tags"]


def test_map_listings_price_filter(client):
    data = client.get(
        "/api/map/listings", params={"price_min": 300, "price_max": 400}
    ).json()
    assert data["count"] > 0
    assert all(300 <= item["price_per_night"] <= 400 for item in data["items"])


def test_map_listings_bounds_filter(client):
    """视野过滤：框住厦门岛及周边，只返回厦门 4 条。"""
    data = client.get(
        "/api/map/listings", params={"bounds": "24.30,24.60,118.00,118.20"}
    ).json()
    assert data["count"] == 4
    assert {item["location"].split("·")[0] for item in data["items"]} == {"厦门"}


def test_map_listings_availability_reflects_bookings(client):
    """按所选日期计算余量：下单占用对应夜晚，其他日期不受影响。"""
    token = register(client, "mapper")
    ci, co = days(2), days(4)
    resp = client.post(
        "/api/bookings",
        json={"listing_id": 1, "check_in": ci, "check_out": co},
        headers=header(token),
    )
    assert resp.status_code == 201, resp.text

    same_dates = client.get(
        "/api/map/listings", params={"check_in": ci, "check_out": co, "destination": "大理"}
    ).json()
    target = next(item for item in same_dates["items"] if item["id"] == 1)
    assert target["available_rooms"] == INITIAL_ROOMS - 1
    # 同目的地未冲突房源仍为满额
    other = next(item for item in same_dates["items"] if item["id"] == 2)
    assert other["available_rooms"] == INITIAL_ROOMS

    # 不重叠日期仍为满额
    later = client.get(
        "/api/map/listings",
        params={"check_in": days(5), "check_out": days(6), "destination": "大理"},
    ).json()
    assert next(item for item in later["items"] if item["id"] == 1)["available_rooms"] == INITIAL_ROOMS


def test_map_listings_invalid_params_rejected(client):
    assert client.get("/api/map/listings", params={"bounds": "1,2,3"}).status_code == 422
    assert client.get("/api/map/listings", params={"bounds": "a,b,c,d"}).status_code == 422
    assert client.get("/api/map/listings", params={"bounds": "50,10,100,120"}).status_code == 422
    assert client.get("/api/map/listings", params={"price_min": 800, "price_max": 200}).status_code == 422
    assert client.get("/api/map/listings", params={"check_in": days(1)}).status_code == 422
    assert client.get(
        "/api/map/listings", params={"check_in": days(3), "check_out": days(3)}
    ).status_code == 422
    assert client.get(
        "/api/map/listings", params={"check_in": days(1), "check_out": days(40)}
    ).status_code == 422
