"""方案 C-3：Nginx API 网关守护。

网关按领域前缀分流、透传身份头、WebSocket Upgrade、AI 服务不自转发循环、compose 编排完整。
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NGINX = ROOT / "gateway" / "nginx.conf"
DOCKERFILE = ROOT / "gateway" / "Dockerfile"
COMPOSE = ROOT / "docker-compose.yml"
FRONT_NGINX = ROOT / "frontend" / "nginx.conf"


def _cfg():
    return NGINX.read_text(encoding="utf-8")


def test_gateway_files_exist():
    assert NGINX.exists(), "缺少网关 nginx.conf"
    assert DOCKERFILE.exists(), "缺少网关 Dockerfile"


def test_gateway_defines_all_upstreams():
    cfg = _cfg()
    for upstream in (
        "user_svc", "listing_svc", "transaction_svc",
        "ai_svc", "im_svc", "backend_svc",
    ):
        assert f"upstream {upstream}" in cfg, f"缺少上游: {upstream}"


def test_gateway_routes_each_domain():
    """每个领域前缀都分流到正确的上游。"""
    cfg = _cfg()
    routes = {
        "/api/im/ws": "im_svc",
        "/api/im/": "im_svc",
        "/api/recommend": "ai_svc",
        "/api/chat": "ai_svc",
        "/api/bookings": "transaction_svc",
        "/api/orders": "transaction_svc",
        "/api/payments": "transaction_svc",
        "/api/admin/orders": "transaction_svc",
        "/api/admin/payments": "transaction_svc",
        "/api/admin/finance": "transaction_svc",
        "/api/listings": "listing_svc",
        "/api/map": "listing_svc",
        "/api/tags": "listing_svc",
        "/api/destinations": "listing_svc",
        "/api/register": "user_svc",
        "/api/login": "user_svc",
        "/api/me": "user_svc",
        "/api/mobile": "user_svc",
        "/api/feedback": "user_svc",
        "/api/admin/users": "user_svc",
    }
    for prefix, upstream in routes.items():
        marker = f"location {prefix}"
        assert marker in cfg, f"网关缺少路由: {marker}"
        # 取该 location 块内的 proxy_pass 目标
        start = cfg.index(marker)
        block = cfg[start:cfg.index("}", start) + 1]
        assert f"proxy_pass http://{upstream}" in block, \
            f"{prefix} 应分流到 {upstream}，实际块: {block}"


def test_gateway_fallback_to_backend():
    """未匹配的 /api/ 兜底到聚合 app（保证 64 paths 全可达 + 回退路径）。"""
    cfg = _cfg()
    start = cfg.index("location /api/ {")
    block = cfg[start:cfg.index("}", start) + 1]
    assert "proxy_pass http://backend_svc" in block


def test_gateway_passthrough_identity_headers():
    """网关透传身份头（各服务本地验签，网关不验签）。"""
    cfg = _cfg()
    for header in ("Authorization", "Cookie", "X-Real-IP", "X-Forwarded-For"):
        # 网关依赖 nginx 默认透传请求头；至少显式设置来源头
        if header in ("X-Real-IP", "X-Forwarded-For"):
            assert header in cfg, f"网关缺少来源头透传: {header}"
    # 网关不做 auth 校验（不应出现 auth_request）
    assert "auth_request" not in cfg, "网关不应做鉴权（下沉各服务本地验签）"


def test_gateway_websocket_upgrade():
    """WebSocket 显式 Upgrade + 关缓冲。"""
    cfg = _cfg()
    start = cfg.index("location /api/im/ws")
    block = cfg[start:cfg.index("}", start) + 1]
    assert "proxy_http_version 1.1" in block
    assert "Upgrade $http_upgrade" in block
    assert 'Connection "upgrade"' in block
    assert "proxy_buffering off" in block


def test_ai_service_not_remote_to_avoid_loop():
    """AI 服务必须 embed 模式，避免 remote 自转发到 http://ai:8001 循环。"""
    compose = COMPOSE.read_text(encoding="utf-8")
    # 定位 ai 服务块
    ai_start = compose.index("  ai:")
    ai_block = compose[ai_start:compose.index("\n  im:", ai_start)]
    assert 'AI_SERVICE_MODE: "embed"' in ai_block, "AI 服务应 embed 模式（终点，不自转发）"
    assert 'AI_SERVICE_MODE: "remote"' not in ai_block


def test_compose_has_all_domain_services():
    """compose 编排包含全部微服务。"""
    compose = COMPOSE.read_text(encoding="utf-8")
    for svc in ("db", "redis", "backend", "ai", "im",
                "transaction", "listing", "user", "gateway", "frontend"):
        assert f"\n  {svc}:" in compose, f"compose 缺少服务: {svc}"


def test_frontend_upstream_is_gateway():
    """frontend 的 /api/ 与 WebSocket 上游改为网关。"""
    cfg = FRONT_NGINX.read_text(encoding="utf-8")
    assert "proxy_pass http://gateway:80/api/" in cfg
    assert "proxy_pass http://gateway:80/api/im/ws" in cfg
    assert "proxy_pass http://gateway:80/uploads/" in cfg


def test_gateway_health_endpoint():
    cfg = _cfg()
    assert "/gateway/health" in cfg


def test_reverse_injection_detects_wrong_upstream():
    """反向注入：把交易域上游改错应被 test_gateway_routes_each_domain 捕获。"""
    cfg = _cfg()
    start = cfg.index("location /api/bookings")
    block = cfg[start:cfg.index("}", start) + 1]
    mutated = block.replace("transaction_svc", "listing_svc")
    assert mutated != block, "注入未生效"
    assert "proxy_pass http://transaction_svc" not in mutated, "注入后仍正确，自检形同虚设"
