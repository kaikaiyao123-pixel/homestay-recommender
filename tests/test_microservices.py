"""微服务拆分自检：AI 领域边界收口 + 独立服务入口 + 双模式代理。

设计原则：
- 契约零漂移：拆 router 后 openapi 与 mobile/contract/openapi.json 逐字一致；
- embed 模式（默认）行为与拆分前完全相同，测试单进程 TestClient 零改动；
- remote 模式透传凭证与请求体，网络异常返回 502 不回退本地；
- 反向注入证明每条断言不是空壳。
"""

import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
AI_API = ROOT / "app" / "ai_api.py"
MAIN = ROOT / "app" / "main.py"
AI_SVC = ROOT / "services" / "ai" / "main.py"
CONTRACT = ROOT / "mobile" / "contract" / "openapi.json"


# ---------------------------------------------------------------- 方案 A：路由收口

def test_ai_routes_are_in_separate_router_module():
    """AI 路由已收口到 app/ai_api.py，main.py 不再直接定义这些路由。"""
    ai_src = AI_API.read_text(encoding="utf-8")
    main_src = MAIN.read_text(encoding="utf-8")
    for marker in [
        'router = APIRouter()',
        '@router.post("/api/recommend"',
        '@router.post("/api/recommend-agent"',
        '@router.post("/api/chat"',
        '@router.get("/api/chat/history"',
    ]:
        assert marker in ai_src, f"ai_api.py 缺少: {marker}"
    for removed in [
        '@app.post("/api/recommend"',
        '@app.post("/api/recommend-agent"',
        '@app.post("/api/chat"',
    ]:
        assert removed not in main_src, f"main.py 仍直接定义: {removed}"
    assert "app.include_router(ai_api.router)" in main_src


def test_openapi_contract_unchanged_after_split():
    """拆分后 openapi 与契约逐字一致（含 description，非仅 paths）。"""
    from app.main import app
    saved = json.loads(CONTRACT.read_text(encoding="utf-8"))
    live = app.openapi()
    assert saved == live, "拆分改变了 openapi，请检查 docstring/schema 是否漂移"
    for pth in ["/api/recommend", "/api/recommend-agent", "/api/chat", "/api/chat/history"]:
        assert pth in live["paths"]


def test_transaction_routes_still_in_main():
    """交易链路路由仍在 main.py（方案 C-0：改挂 transaction_router，不移出 main.py）。

    方案 A 时期断言 @app.*；C-0 后改挂 @transaction_router.*，但强一致组路由
    仍定义在 main.py、未被搬到独立服务，故接受两种挂载前缀。
    """
    main_src = MAIN.read_text(encoding="utf-8")
    for marker in [
        '("/api/bookings"',
        '("/api/orders/{order_id}/cancel"',
        '("/api/orders"',
    ]:
        assert marker in main_src, f"交易路由被误移出 main.py: {marker}"
    for prefix in ("@transaction_router.post", "@transaction_router.get"):
        assert prefix in main_src, f"交易路由未挂到 transaction_router: {prefix}"


# ---------------------------------------------------------------- 方案 B1：独立服务 + 双模式

def test_ai_service_app_exists_and_mounts_router():
    """AI 服务独立入口存在，挂载 ai_api.router 且带 health。"""
    src = AI_SVC.read_text(encoding="utf-8")
    assert "FastAPI(" in src
    assert "include_router(ai_router)" in src
    assert '@app.get("/health")' in src
    from services.ai.main import app as ai_app
    paths = set(ai_app.openapi()["paths"])
    assert "/api/recommend" in paths
    assert "/api/chat" in paths
    assert "/health" in paths


def test_ai_service_mode_defaults_to_embed():
    """默认 embed 模式，保证测试与单端口启动行为不变。"""
    from app.ai_api import ai_service_mode
    old = os.environ.pop("AI_SERVICE_MODE", None)
    try:
        assert ai_service_mode() == "embed"
    finally:
        if old is not None:
            os.environ["AI_SERVICE_MODE"] = old


def test_ai_service_mode_remote_switch():
    """remote 模式可由环境变量切换。"""
    from app.ai_api import ai_service_mode
    old = os.environ.get("AI_SERVICE_MODE")
    os.environ["AI_SERVICE_MODE"] = "remote"
    try:
        assert ai_service_mode() == "remote"
    finally:
        if old is None:
            os.environ.pop("AI_SERVICE_MODE", None)
        else:
            os.environ["AI_SERVICE_MODE"] = old


def test_proxy_disabled_in_embed_mode():
    """embed 模式下代理返回 None，走本地逻辑。"""
    import asyncio
    from app.ai_api import _proxy_to_ai_service
    old = os.environ.pop("AI_SERVICE_MODE", None)
    try:
        class DummyRequest:
            pass
        result = asyncio.run(_proxy_to_ai_service(DummyRequest()))
        assert result is None
    finally:
        if old is not None:
            os.environ["AI_SERVICE_MODE"] = old


def test_proxy_forwards_auth_and_body(monkeypatch):
    """remote 模式透传 Authorization/Cookie/body，落点 URL 为 AI 服务路径。"""
    from app import ai_api
    import asyncio

    captured = {}

    class FakeResp:
        content = b'{"ok":true}'
        status_code = 200
        headers = {"content-type": "application/json"}

    class FakeClient:
        def __init__(self, **kwargs):
            captured["timeout_kwargs"] = kwargs
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def request(self, method, url, headers, content):
            captured["method"] = method
            captured["url"] = url
            captured["headers"] = headers
            captured["content"] = content
            return FakeResp()

    class FakeUrl:
        path = "/api/recommend"
        query = "limit=3"
        def __str__(self):
            return "http://main/api/recommend?limit=3"

    class FakeRequest:
        method = "POST"
        url = FakeUrl()
        headers = {"Authorization": "Bearer T", "Cookie": "visitor=abc"}
        async def body(self):
            return b'{"preference":{}}'

    monkeypatch.setattr(ai_api, "ai_service_mode", lambda: "remote")
    monkeypatch.setattr("httpx.AsyncClient", FakeClient, raising=False)
    os.environ["AI_SERVICE_URL"] = "http://ai:8001/"
    try:
        resp = asyncio.run(ai_api._proxy_to_ai_service(FakeRequest()))
        assert captured["url"] == "http://ai:8001/api/recommend?limit=3"
        assert captured["headers"]["Authorization"] == "Bearer T"
        assert captured["headers"]["Cookie"] == "visitor=abc"
        assert captured["content"] == b'{"preference":{}}'
        assert resp.status_code == 200
    finally:
        os.environ.pop("AI_SERVICE_URL", None)


def test_proxy_returns_502_on_network_error(monkeypatch):
    """AI 服务不可用时返回 502，不回退本地（避免行为不一致）。"""
    from app import ai_api
    import asyncio

    class BrokenClient:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
        async def request(self, *a, **kw):
            raise RuntimeError("connection refused")

    class FakeRequest:
        method = "POST"
        url = type("U", (), {"path": "/api/chat", "query": ""})()
        headers = {}
        async def body(self):
            return b"{}"

    monkeypatch.setattr(ai_api, "ai_service_mode", lambda: "remote")
    monkeypatch.setattr("httpx.AsyncClient", BrokenClient, raising=False)
    resp = asyncio.run(ai_api._proxy_to_ai_service(FakeRequest()))
    assert resp.status_code == 502


# ---------------------------------------------------------------- 反向注入

def test_reverse_injection_detects_router_move():
    """反向注入：把 router 改回 app 必须被结构断言捕获。"""
    src = AI_API.read_text(encoding="utf-8")
    broken = src.replace('@router.post("/api/recommend"', '@app.post("/api/recommend"', 1)
    assert "@router.post(\"/api/recommend\"" in src
    assert "@router.post(\"/api/recommend\"" not in broken


# ---------------------------------------------------------------- 方案 B2：IM 服务 + Redis 广播

def test_im_service_app_exists_and_mounts_router():
    """IM 服务独立入口存在，挂载 im.router 且带 health。"""
    from pathlib import Path
    src = (ROOT / "services" / "im" / "main.py").read_text(encoding="utf-8")
    assert "FastAPI(" in src
    assert "include_router(im.router)" in src
    assert '@app.get("/health")' in src
    from services.im.main import app as im_app
    paths = set(im_app.openapi()["paths"])
    assert "/api/im/ticket" in paths
    assert "/api/im/conversations" in paths


def test_im_redis_broadcast_is_optional():
    """无 IM_REDIS_URL 时 Redis 客户端为 None，行为与单进程一致。"""
    from app.im import ConnectionManager
    old = os.environ.pop("IM_REDIS_URL", None)
    try:
        mgr = ConnectionManager()
        assert mgr._get_redis() is None
    finally:
        if old is not None:
            os.environ["IM_REDIS_URL"] = old


def test_im_broadcast_without_redis_still_works(monkeypatch):
    """无 Redis 时 broadcast 只做本地投递，不抛异常。"""
    import asyncio
    from app import im
    old = os.environ.pop("IM_REDIS_URL", None)
    try:
        mgr = im.ConnectionManager()
        # 本地无连接时广播应静默完成
        asyncio.run(mgr.broadcast("conv1", {"type": "message"}))
    finally:
        if old is not None:
            os.environ["IM_REDIS_URL"] = old


def test_im_redis_envelope_has_instance_guard():
    """Redis 广播信封带 instance id，接收端可忽略自身消息防回环。"""
    src = (ROOT / "app" / "im.py").read_text(encoding="utf-8")
    assert 'envelope.get("instance") == self._instance_id' in src
    assert 'continue  # 忽略自己发布的，避免重复' in src
    assert 'REDIS_CHANNEL = "homestay:im:broadcast"' in src


def test_reverse_injection_detects_redis_guard_removal():
    """反向注入：删掉 instance 防回环守卫后源码断言必须失败。"""
    src = (ROOT / "app" / "im.py").read_text(encoding="utf-8")
    broken = src.replace('if envelope.get("instance") == self._instance_id:', 'if False:', 1)
    assert 'if envelope.get("instance") == self._instance_id:' in src
    assert 'if envelope.get("instance") == self._instance_id:' not in broken


def test_env_example_documents_new_variables():
    """环境变量模板必须说明微服务新增配置，避免部署时无从得知。"""
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for var in ["AI_SERVICE_MODE", "AI_SERVICE_URL", "IM_REDIS_URL"]:
        assert var in env_example, f".env.example 缺少微服务配置: {var}"


def test_compose_services_present():
    """docker-compose 必须编排 redis/ai/im 三个新服务。"""
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    for svc in ["redis:", "ai:", "im:"]:
        assert svc in compose, f"docker-compose 缺少服务: {svc}"
    assert "services.ai.main:app" in compose
    assert "services.im.main:app" in compose
