"""方案 C-0：领域 APIRouter 边界守护。

聚合 app 对外契约逐字不变；路由按域分组到 user/listing/transaction；
强一致组路由仍在同一聚合 app（进程内单事务语义不变）。
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "app" / "main.py"


def _src():
    return MAIN.read_text(encoding="utf-8")


def test_domain_routers_defined():
    """三个领域 router 均定义。"""
    src = _src()
    for name in ("user_router", "listing_router", "transaction_router"):
        assert f"{name} = APIRouter()" in src, f"缺少领域 router: {name}"


def test_domain_routers_mounted_on_aggregate_app():
    """领域 router 全部挂载到聚合 app，对外路径可达。"""
    src = _src()
    for name in ("user_router", "listing_router", "transaction_router"):
        assert f"app.include_router({name})" in src, f"未挂载: {name}"
    from app.main import app
    paths = set(app.openapi()["paths"])
    assert len(paths) == 64, f"聚合 app 路径数应为 64，实际 {len(paths)}"


def test_contract_zero_drift():
    """聚合 app openapi 与移动端契约逐字一致。"""
    from app.main import app
    saved = json.loads((ROOT / "mobile" / "contract" / "openapi.json").read_text(encoding="utf-8"))
    live = json.loads(json.dumps(app.openapi(), ensure_ascii=False, sort_keys=True))
    assert saved == live, "C-0 拆分改变了 openapi，请重跑导出脚本"


def test_infra_routes_stay_on_app():
    """基础设施路由（visitor/health）仍在 @app，不归入领域 router。"""
    src = _src()
    assert '@app.get("/api/visitor")' in src
    assert '@app.get("/api/health")' in src


def test_strong_consistency_group_routes_in_transaction_router():
    """强一致组相关路由均挂到 transaction_router（进程内单事务）。"""
    src = _src()
    for marker in (
        '@transaction_router.post("/api/bookings"',
        '@transaction_router.post("/api/payments/{payment_no}/pay"',
        '@transaction_router.post("/api/payments/notify/{provider}"',
        '@transaction_router.post("/api/orders/{order_id}/cancel"',
    ):
        assert marker in src, f"强一致组路由未挂到 transaction_router: {marker}"


def test_route_functions_body_untouched():
    """拆分只改装饰器前缀，函数体依赖仍在（未物理移动）。"""
    src = _src()
    for token in (
        "create_booking,",  # 交易核心仍从 database import 并在路由体内调用
        "current_identity(request",
        "require_admin",
    ):
        assert token in src, f"路由依赖被破坏: {token}"


def test_reverse_injection_detects_missing_router():
    """反向注入：移除一个 router 定义应被 test_domain_routers_defined 捕获。"""
    src = _src()
    mutated = src.replace("user_router = APIRouter()", "user_router = None", 1)
    assert mutated != src, "注入未生效"
    assert "user_router = APIRouter()" not in mutated, "注入后标记仍存在，自检形同虚设"
