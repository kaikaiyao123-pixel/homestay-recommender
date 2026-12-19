"""方案 C-1/C-2：transaction / listing / user 独立服务入口守护。

每个服务只挂载自己的领域 router + health，进程隔离；
强一致组仍在聚合 app 的单一 transaction_router 内（单事务语义不变）。
"""
import os

ROOT_SERVICES = ("transaction", "listing", "user")


def _load(name):
    from importlib import import_module
    return import_module("services." + name + ".main")


def test_all_domain_services_have_entrypoint():
    """三个领域服务入口文件存在。"""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    for name in ROOT_SERVICES:
        entry = root / "services" / name / "main.py"
        assert entry.exists(), f"缺少服务入口: {entry}"


def test_transaction_service_exposes_only_transaction_routes():
    """交易服务只暴露交易域路由 + health，不含 ai/listing 域。"""
    mod = _load("transaction")
    paths = set(mod.app.openapi()["paths"])
    assert "/health" in paths
    assert "/api/bookings" in paths
    assert "/api/orders" in paths
    assert "/api/payments/{payment_no}" in paths
    # 领域隔离：不含 listings / recommend / chat
    assert "/api/listings" not in paths
    assert "/api/recommend" not in paths
    assert "/api/chat" not in paths


def test_listing_service_exposes_only_listing_routes():
    """房源服务只暴露房源域路由 + health。"""
    mod = _load("listing")
    paths = set(mod.app.openapi()["paths"])
    assert "/health" in paths
    assert "/api/listings" in paths
    assert "/api/map/listings" in paths
    assert "/api/tags" in paths
    # 领域隔离
    assert "/api/bookings" not in paths
    assert "/api/orders" not in paths
    assert "/api/chat" not in paths


def test_user_service_exposes_only_user_routes():
    """用户服务只暴露用户域路由 + health。"""
    mod = _load("user")
    paths = set(mod.app.openapi()["paths"])
    assert "/health" in paths
    assert "/api/register" in paths
    assert "/api/login" in paths
    assert "/api/me" in paths
    assert "/api/feedback" in paths
    # 领域隔离
    assert "/api/bookings" not in paths
    assert "/api/listings" not in paths


def test_services_disable_static_frontend():
    """独立服务设置 SERVE_FRONTEND=0，避免挂载静态前端。"""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    for name in ROOT_SERVICES:
        src = (root / "services" / name / "main.py").read_text(encoding="utf-8")
        assert 'SERVE_FRONTEND", "0"' in src, f"{name} 未禁用静态前端挂载"


def test_services_reuse_lifespan():
    """独立服务复用聚合 app 的 lifespan（init_db / 管理员初始化一致）。"""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    for name in ROOT_SERVICES:
        src = (root / "services" / name / "main.py").read_text(encoding="utf-8")
        assert "from app.main import lifespan" in src, f"{name} 未复用 lifespan"


def test_strong_consistency_group_not_split_across_services():
    """强一致组路由全在 transaction 服务，未散落到 listing/user。"""
    tx = set(_load("transaction").app.openapi()["paths"])
    listing = set(_load("listing").app.openapi()["paths"])
    user = set(_load("user").app.openapi()["paths"])
    for p in ("/api/bookings", "/api/orders", "/api/payments/{payment_no}"):
        assert p in tx, f"强一致组路由 {p} 不在 transaction 服务"
        assert p not in listing and p not in user, f"强一致组路由 {p} 被拆散"
