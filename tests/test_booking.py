"""房源库存与并发预订测试。

核心证明：两人同时抢最后一间房时，只有一个成功，绝不会超卖。
"""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app import database
from app.database import (
    count_bookings,
    ensure_inventory,
    get_available_rooms,
    set_available_rooms,
    today_local,
    try_book_room,
)
from app.main import app


def _dates():
    today = today_local()
    return today.isoformat(), (today + timedelta(days=1)).isoformat()


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")
    ensure_inventory()
    return tmp_path


@pytest.fixture
def client(db):
    with TestClient(app) as c:
        yield c


def test_inventory_initialized_for_all_listings(db):
    for listing_id in range(1, 41):
        assert get_available_rooms(listing_id) == database.INITIAL_ROOMS


def test_booking_decrements_exactly_one(db):
    before = get_available_rooms(1)
    ok, remaining, msg = try_book_room(1, "alice")
    assert ok is True
    assert remaining == before - 1
    assert get_available_rooms(1) == before - 1
    assert count_bookings(1) == 1


def test_booking_records_client_id(db):
    try_book_room(1, "alice")
    database.init_db()
    import sqlite3
    with sqlite3.connect(database.DB_PATH) as conn:
        row = conn.execute("SELECT client_id FROM bookings WHERE listing_id = 1").fetchone()
    assert row[0] == "alice"


def test_two_threads_race_for_last_room_only_one_wins(db):
    """需求核心：库存 1 间，2 个线程同时抢，只有 1 个成功。"""
    set_available_rooms(1, 1)
    barrier = threading.Barrier(2)
    results = {}

    def attempt(name):
        barrier.wait()  # 两个线程在此对齐，同时发起
        results[name] = try_book_room(1, name)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(attempt, ["alice", "bob"]))

    successes = [name for name, (ok, _, _) in results.items() if ok]
    failures = [name for name, (ok, _, _) in results.items() if not ok]
    assert len(successes) == 1, f"应只有一人抢到，实际: {results}"
    assert len(failures) == 1
    assert get_available_rooms(1) == 0, "最后一间被抢后余量必须为 0"
    assert count_bookings(1) == 1, "成功预订数必须等于扣减数，不能超卖"


def test_ten_threads_race_for_three_rooms_no_oversell(db):
    """10 人抢 3 间：只能 3 人成功，余量归零，流水恰好 3 条。"""
    set_available_rooms(2, 3)
    n = 10
    barrier = threading.Barrier(n)
    results = []

    def attempt(i):
        barrier.wait()
        return try_book_room(2, f"user-{i}")

    with ThreadPoolExecutor(max_workers=n) as pool:
        results = list(pool.map(attempt, range(n)))

    successes = [r for r in results if r[0]]
    assert len(successes) == 3, f"3 间房应恰好 3 人成功，实际 {len(successes)}"
    assert get_available_rooms(2) == 0
    assert count_bookings(2) == 3
    # 失败者的提示必须明确，且不会返回负余量
    for ok, remaining, msg in results:
        assert remaining >= 0
        if not ok:
            assert msg == "房间已订完"


def test_booking_rejected_when_sold_out(db):
    set_available_rooms(3, 0)
    ok, remaining, msg = try_book_room(3, "alice")
    assert ok is False
    assert remaining == 0
    assert msg == "房间已订完"
    assert count_bookings(3) == 0


def test_booking_unknown_listing(db):
    ok, remaining, msg = try_book_room(9999, "alice")
    assert ok is False
    assert msg == "房源不存在"


def test_bookings_api_success_and_sold_out(client):
    set_available_rooms(4, 1)
    ci, co = _dates()
    resp = client.post("/api/bookings", json={
        "listing_id": 4, "check_in": ci, "check_out": co, "client_id": "alice",
    })
    assert resp.status_code == 201
    data = resp.json()
    assert data["remaining_rooms"] == 0
    assert data["status"] == "pending_payment"
    assert data["payment_no"].startswith("PAY")
    assert data["payment_amount"] == data["total_price"] * 100
    assert data["nights"] == 1 and data["rooms"] == 1

    resp2 = client.post("/api/bookings", json={
        "listing_id": 4, "check_in": ci, "check_out": co, "client_id": "bob",
    })
    assert resp2.status_code == 409
    assert resp2.json()["detail"]["message"] == "房间已订完"


def test_bookings_api_concurrent(client):
    """通过 HTTP 接口并发抢房，验证 API 层同样不超卖。"""
    set_available_rooms(5, 1)
    ci, co = _dates()
    barrier = threading.Barrier(2)
    codes = {}

    def attempt(name):
        barrier.wait()
        with TestClient(app) as c:
            r = c.post("/api/bookings", json={
                "listing_id": 5, "check_in": ci, "check_out": co, "client_id": name,
            })
            codes[name] = r.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(attempt, ["alice", "bob"]))

    assert sorted(codes.values()) == [201, 409], f"应一个 201 一个 409，实际 {codes}"
    assert get_available_rooms(5) == 0
    assert count_bookings(5) == 1


def test_bookings_api_404_for_unknown_listing(client):
    ci, co = _dates()
    resp = client.post("/api/bookings", json={"listing_id": 9999, "check_in": ci, "check_out": co})
    assert resp.status_code == 404


def test_listings_and_recommendations_expose_rooms(client):
    """房源列表、详情、推荐结果都要展示实时余量。"""
    set_available_rooms(1, 2)
    listing = client.get("/api/listings/1").json()
    assert listing["available_rooms"] == 2

    all_listings = client.get("/api/listings").json()
    assert all("available_rooms" in item for item in all_listings)

    recs = client.post("/api/recommend", json={
        "preference": {"destination": "大理", "tags": [], "budget_max": 100000},
        "limit": 5,
    }).json()
    assert all("available_rooms" in item["listing"] for item in recs)

    agent = client.post("/api/recommend-agent", json={
        "preference": {"destination": "大理", "tags": [], "budget_max": 100000},
        "limit": 5,
    }).json()
    assert all("available_rooms" in item["listing"] for item in agent["recommendations"])


def test_booking_reflected_in_listings_after_purchase(client):
    """预订成功后，房源列表里的余量应立即反映扣减。"""
    before = client.get("/api/listings/6").json()["available_rooms"]
    ci, co = _dates()
    resp = client.post("/api/bookings", json={
        "listing_id": 6, "check_in": ci, "check_out": co, "client_id": "alice",
    })
    assert resp.status_code == 201
    after = client.get("/api/listings/6").json()["available_rooms"]
    assert after == before - 1
