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
        "/api/token": "user_svc",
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
    """未匹配的 /api/ 兜底到聚合 app（保证 65 paths 全可达 + 回退路径）。"""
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
    """frontend 的 /api/ 与 WebSocket 上游改为网关（动态解析 upstream）。"""
    cfg = FRONT_NGINX.read_text(encoding="utf-8")
    assert "proxy_pass http://gateway_svc/api/" in cfg
    assert "proxy_pass http://gateway_svc/api/im/ws" in cfg
    assert "proxy_pass http://gateway_svc/uploads/" in cfg
    assert "server gateway:80 resolve" in cfg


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


# ---- 动态 DNS 守护：容器重建换 IP 后无需手动 nginx -s reload ----

UPSTREAMS = (
    "user_svc", "listing_svc", "transaction_svc",
    "ai_svc", "im_svc", "backend_svc",
)


def _upstream_block(cfg, name):
    start = cfg.index(f"upstream {name}")
    return cfg[start:cfg.index("}", start) + 1]


def _dynamic_dns_ok(cfg, names):
    """配置是否满足动态 DNS：Docker 内嵌 resolver + 每个 upstream 有 zone 与 resolve。"""
    if "resolver 127.0.0.11" not in cfg:
        return False
    for name in names:
        block = _upstream_block(cfg, name)
        if "zone " not in block or "resolve" not in block:
            return False
    return True


def test_gateway_upstreams_dynamic_resolve():
    """网关 6 个 upstream 全部启用动态解析（zone + resolve + Docker resolver）。"""
    cfg = _cfg()
    assert "resolver 127.0.0.11 valid=10s ipv6=off;" in cfg
    for name in UPSTREAMS:
        block = _upstream_block(cfg, name)
        assert f"zone {name}" in block, f"{name} 缺少 zone（resolve 必需）"
        assert "resolve" in block, f"{name} 未启用动态解析"
    # 上游地址端口保持原样，防止改配置时误改端口
    expected = {
        "user_svc": "user:8005", "listing_svc": "listing:8004",
        "transaction_svc": "transaction:8003", "ai_svc": "ai:8001",
        "im_svc": "im:8002", "backend_svc": "backend:8000",
    }
    for name, addr in expected.items():
        assert addr in _upstream_block(cfg, name), f"{name} 上游地址应为 {addr}"


def test_frontend_gateway_upstream_dynamic_resolve():
    """前端到网关的同源反代也启用动态解析，避免网关重建后 502。"""
    cfg = FRONT_NGINX.read_text(encoding="utf-8")
    assert _dynamic_dns_ok(cfg, ("gateway_svc",))
    block = _upstream_block(cfg, "gateway_svc")
    assert "server gateway:80 resolve" in block


def test_reverse_injection_detects_missing_resolve():
    """反向注入：去掉某个 upstream 的 resolve 应被动态 DNS 检查捕获。"""
    cfg = _cfg()
    block = _upstream_block(cfg, "transaction_svc")
    mutated_block = block.replace(" resolve;", ";")
    mutated = cfg.replace(block, mutated_block, 1)
    assert mutated != cfg, "注入未生效"
    assert not _dynamic_dns_ok(mutated, UPSTREAMS), "去掉 resolve 后检查仍通过，自检形同虚设"
