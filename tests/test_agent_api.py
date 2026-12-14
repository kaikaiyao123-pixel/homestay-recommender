"""Agent 推荐接口集成测试：响应结构、身份覆盖、异常降级与降级推荐。"""

import pytest
from fastapi.testclient import TestClient

from app import agent as agent_module
from app import database
from app.llm import OpenAIChatModel
from app.main import app


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(
        agent_module, "OpenAIChatModel", lambda: OpenAIChatModel(api_key="")
    )
    with TestClient(app) as c:
        yield c


def payload(**overrides):
    preference = {
        "destination": "大理",
        "budget_min": 0,
        "budget_max": 800,
        "guests": 2,
        "tags": ["湖景"],
    }
    preference.update(overrides.pop("preference", {}))
    data = {"preference": preference, "limit": 3, "client_id": "guest-1"}
    data.update(overrides)
    return data


def test_agent_endpoint_returns_trace_and_recommendations(client):
    resp = client.post("/api/recommend-agent", json=payload())
    assert resp.status_code == 200
    data = resp.json()
    assert set(["recommendations", "agent_trace", "llm_used", "mode", "rounds", "fallback"]) <= set(data)
    assert data["mode"] == "heuristic"
    assert data["llm_used"] is False
    assert data["fallback"] is False
    assert len(data["agent_trace"]) >= 2
    assert len(data["recommendations"]) == 3
    assert all(item["listing"]["id"] > 0 for item in data["recommendations"])


def test_token_identity_overrides_body_client_id(client):
    token = client.post(
        "/api/register",
        json={"username": "agentuser", "password": "secret123", "guest_client_id": ""},
    ).json()["access_token"]
    # 登录用户留下反馈，Loop 应读到历史（多出 get_user_feedback 一轮）
    client.post(
        "/api/feedback",
        json={"listing_id": 1, "action": "favorite", "client_id": "attacker"},
        headers={"Authorization": "Bearer " + token},
    )
    resp = client.post(
        "/api/recommend-agent",
        json=payload(client_id="attacker"),
        headers={"Authorization": "Bearer " + token},
    )
    data = resp.json()
    assert resp.status_code == 200
    assert any(step.get("tool") == "get_user_feedback" for step in data["agent_trace"])


def test_invalid_token_is_rejected(client):
    resp = client.post(
        "/api/recommend-agent",
        json=payload(),
        headers={"Authorization": "Bearer forged.token.value"},
    )
    assert resp.status_code == 401


def test_model_failure_degrades_instead_of_500(client, monkeypatch):
    class BrokenModel:
        used_llm = True
        name = "broken"

        def decide(self, system, user):
            raise RuntimeError("模型不可用")

    monkeypatch.setattr(agent_module, "OpenAIChatModel", lambda: BrokenModel())
    resp = client.post("/api/recommend-agent", json=payload())
    assert resp.status_code == 200
    data = resp.json()
    assert data["fallback"] is True
    assert data["mode"] == "fallback"
    assert len(data["recommendations"]) == 3


def test_unknown_destination_still_returns_hot_listings(client):
    resp = client.post(
        "/api/recommend-agent",
        json=payload(preference={"destination": "不存在的城市", "tags": []}),
    )
    data = resp.json()
    assert resp.status_code == 200
    assert data["recommendations"]
    assert any("未找到" in reason for reason in data["recommendations"][0]["reasons"])
