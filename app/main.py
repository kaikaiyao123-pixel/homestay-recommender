"""民宿推荐系统 API 入口。"""

import os
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import auth
from app.agent import AgentRecommendation, run_agent
from app.chat import ChatResponse, run_chat
from app.database import (
    all_order_listing_ids,
    append_chat_message,
    count_bookings,
    count_orders,
    create_chat_session,
    create_user,
    ensure_inventory,
    get_all_available_rooms,
    get_available_rooms,
    get_user_by_name,
    init_db,
    list_orders,
    load_all_feedback,
    load_chat_history,
    load_feedback,
    migrate_guest_feedback,
    save_feedback,
    session_belongs_to,
    try_book_room,
    user_exists,
)
from app.models import (
    Feedback,
    Listing,
    OrderItem,
    OrderListResponse,
    OrderStatsResponse,
    UserPreference,
)
from app.recommender import Recommendation, recommend
from app.seed import DESTINATIONS, TAGS, get_listing_by_id, load_listings


@asynccontextmanager
async def lifespan(app: FastAPI):
    auth.require_secure_secret()  # 生产禁用开发密钥，防止 token 被伪造
    init_db()
    ensure_inventory()
    yield


app = FastAPI(title="民宿房源智能推荐系统", version="0.1.0", lifespan=lifespan)

# 前后端分离：允许的前端来源由 CORS_ORIGINS 配置（逗号分隔）。
# 未设置时保留 ["*"]，兼容本地单端口启动与开发调试；生产应显式配置具体域名。
_cors_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "*").split(",")
    if origin.strip()
] or ["*"]

# 前端要靠 HttpOnly Cookie 携带游客凭证，跨域时前端需设置 credentials:'include'，
# 因此服务端必须允许凭证。注意：allow_origins 为 "*" 时不能开凭证（CORS 规范禁止），
# 本地同源开发仍可正常使用 Cookie，生产应显式配置具体域名。
_allow_credentials = "*" not in _cors_origins

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=_allow_credentials,
    allow_methods=["*"],
    allow_headers=["*"],
)


class RecommendRequest(BaseModel):
    preference: UserPreference
    limit: int = Field(default=10, ge=1, le=40)
    client_id: str = Field(default="anonymous", description="游客标识，登录后由 token 决定")


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=6, max_length=128)
    guest_client_id: str = Field(default="", description="游客标识，用于迁移历史反馈")


class LoginRequest(BaseModel):
    username: str
    password: str
    guest_client_id: str = Field(default="")


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user_id: int
    migrated: int = 0


def current_identity(request: Request, body_client_id: str = "") -> auth.Identity:
    """统一身份依赖：JWT > 签名游客 Cookie > legacy client_id。

    任何解析失败都返回 401，绝不静默降级为匿名，避免伪造身份串号。
    """
    try:
        return auth.parse_identity(
            authorization=request.headers.get("Authorization", ""),
            visitor_token=request.cookies.get(auth.VISITOR_COOKIE, ""),
            body_client_id=body_client_id,
            user_exists=user_exists,
        )
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc))


def resolve_client_id(request: Request, body_client_id: str) -> str:
    """兼容既有调用点：返回统一身份的隔离键。"""
    return current_identity(request, body_client_id).client_id


@app.get("/api/visitor")
def get_visitor(request: Request, response: Response):
    """签发/复用服务端签名的游客凭证（HttpOnly Cookie）。

    前端首次加载调用一次，后续请求由浏览器自动携带 Cookie，
    客户端无法读取或伪造他人的 v_ 身份。
    """
    existing = request.cookies.get(auth.VISITOR_COOKIE, "")
    if existing:
        try:
            vid = auth.decode_visitor_token(existing)
            return {"client_id": vid, "source": "visitor"}
        except Exception:
            pass  # 凭证损坏/过期，重新签发
    vid = auth.new_visitor_id()
    response.set_cookie(
        key=auth.VISITOR_COOKIE,
        value=auth.issue_visitor_token(vid),
        max_age=auth.VISITOR_TTL_SECONDS,
        httponly=True,
        samesite="lax",
        secure=os.getenv("COOKIE_SECURE", "0") == "1",
        path="/",
    )
    return {"client_id": vid, "source": "visitor"}


def _with_rooms(items: list[Listing]) -> list[Listing]:
    """把实时余量注入房源对象（一次批量查询，避免 N+1）。"""
    rooms = get_all_available_rooms()
    return [item.model_copy(update={"available_rooms": rooms.get(item.id, 0)}) for item in items]


def _recommendations_with_rooms(items) -> list:
    """推荐结果的 listing  field 同样注入实时余量。"""
    rooms = get_all_available_rooms()
    for item in items:
        item.listing.available_rooms = rooms.get(item.listing.id, 0)
    return items


@app.get("/api/health")
def health():
    return {"status": "ok", "message": "民宿房源智能推荐系统 API"}


@app.get("/api/listings", response_model=list[Listing])
def list_listings(destination: str = "", tag: str = ""):
    """房源列表，可按目的地或标签筛选。"""
    results = load_listings()
    if destination:
        results = [item for item in results if item.location.split("·")[0] == destination]
    if tag:
        results = [item for item in results if tag in item.tags]
    return _with_rooms(results)


@app.get("/api/listings/{listing_id}", response_model=Listing)
def get_listing(listing_id: int):
    """房源详情。"""
    listing = get_listing_by_id(listing_id)
    if listing is None:
        raise HTTPException(status_code=404, detail="房源不存在")
    listing.available_rooms = get_available_rooms(listing_id)
    return listing


@app.get("/api/tags")
def get_tags():
    return {"tags": TAGS}


@app.get("/api/destinations")
def get_destinations():
    return {"destinations": DESTINATIONS}


def _migration_source(request: Request, body_guest_id: str) -> str:
    """确定游客迁移来源：只信任服务端签发的 v_ 凭证或 legacy 游客 id。

    攻击者传入 u_ 开头的 id 一律忽略，防止把他人反馈迁移到自己名下。
    """
    cookie = request.cookies.get(auth.VISITOR_COOKIE, "")
    if cookie:
        try:
            return auth.decode_visitor_token(cookie)
        except Exception:
            pass
    candidate = (body_guest_id or "").strip()
    if candidate.startswith(auth.USER_PREFIX) or candidate.startswith(auth.VISITOR_PREFIX):
        return ""
    return candidate


@app.post("/api/register", response_model=TokenResponse)
def register(request: Request, payload: RegisterRequest):
    """注册并登录：创建用户、迁移游客反馈、签发 JWT。"""
    uid = create_user(payload.username, auth.hash_password(payload.password))
    if uid is None:
        raise HTTPException(status_code=409, detail="用户名已存在")
    migrated = 0
    guest_id = _migration_source(request, payload.guest_client_id)
    if guest_id:
        migrated = migrate_guest_feedback(guest_id, uid)
    return TokenResponse(
        access_token=auth.issue_token(uid), user_id=uid, migrated=migrated
    )


@app.post("/api/login", response_model=TokenResponse)
def login(request: Request, payload: LoginRequest):
    """校验密码、迁移游客反馈、签发 JWT；失败统一返回 401。"""
    row = get_user_by_name(payload.username)
    if row is None or not auth.verify_password(payload.password, row[1]):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    uid = row[0]
    migrated = 0
    guest_id = _migration_source(request, payload.guest_client_id)
    if guest_id:
        migrated = migrate_guest_feedback(guest_id, uid)
    return TokenResponse(
        access_token=auth.issue_token(uid), user_id=uid, migrated=migrated
    )


@app.get("/api/me")
def me(request: Request):
    """返回当前凭证对应的登录身份（前端恢复登录态用）。游客凭证不算登录。"""
    identity = current_identity(request, "")
    if not identity.authenticated or identity.user_id is None:
        raise HTTPException(status_code=401, detail="未登录")
    return {"client_id": identity.client_id, "user_id": identity.user_id}


@app.post("/api/recommend", response_model=list[Recommendation])
def post_recommend(request: Request, payload: RecommendRequest):
    """根据偏好返回推荐，仅叠加当前身份的历史反馈。

    带有效 token 时身份由 token 决定（请求体 client_id 被忽略）；
    不带 token 时回退游客标识，保持向后兼容。
    """
    client_id = resolve_client_id(request, payload.client_id)
    results = recommend(
        pref=payload.preference,
        listings=load_listings(),
        limit=payload.limit,
        feedback=load_feedback(client_id),
    )
    return _recommendations_with_rooms(results)


@app.post("/api/recommend-agent", response_model=AgentRecommendation)
def post_recommend_agent(request: Request, payload: RecommendRequest):
    """大模型 Agent loop 推荐：思考→工具→观察→再决策，返回完整决策轨迹。

    未配置 LLM_API_KEY 时由启发式策略驱动同一循环（mode=heuristic）；
    模型调用或输出异常时安全降级到规则推荐（mode=fallback），不返回 500。
    """
    client_id = resolve_client_id(request, payload.client_id)
    try:
        result = run_agent(
            pref=payload.preference,
            listings=load_listings(),
            feedback=load_feedback(client_id),
            limit=payload.limit,
            all_feedback=load_all_feedback(),
        )
        result.recommendations = _recommendations_with_rooms(result.recommendations)
        return result
    except Exception as exc:  # 兜底：任何意外都不影响推荐可用性
        return AgentRecommendation(
            recommendations=_recommendations_with_rooms(recommend(
                pref=payload.preference,
                listings=load_listings(),
                limit=payload.limit,
                feedback=load_feedback(client_id),
            )),
            agent_trace=[
                {
                    "round": 0,
                    "type": "error",
                    "thought": "Agent 异常，已降级到规则推荐",
                    "error": str(exc)[:200],
                }
            ],
            llm_used=False,
            mode="fallback",
            model="none",
            rounds=0,
            fallback=True,
        )


class BookingRequest(BaseModel):
    listing_id: int = Field(gt=0, description="要预订的房源 id")
    client_id: str = Field(default="anonymous", description="游客标识，登录后由 token 决定")


class BookingResponse(BaseModel):
    status: str
    listing_id: int
    remaining_rooms: int
    message: str
    client_id: str


@app.post("/api/bookings", response_model=BookingResponse)
def post_booking(request: Request, payload: BookingRequest):
    """预订一间房：原子扣减库存，库存不足返回 409，两人争抢只有一人成功。"""
    if get_listing_by_id(payload.listing_id) is None:
        raise HTTPException(status_code=404, detail="房源不存在")
    client_id = resolve_client_id(request, payload.client_id)
    ok, remaining, message = try_book_room(payload.listing_id, client_id)
    if not ok:
        raise HTTPException(status_code=409, detail={"message": message, "remaining_rooms": remaining})
    return BookingResponse(
        status="ok",
        listing_id=payload.listing_id,
        remaining_rooms=remaining,
        message=message,
        client_id=client_id,
    )


@app.get("/api/bookings/count")
def get_bookings_count(listing_id: int | None = None):
    """预订流水条数（运营/验收用）。"""
    return {"count": count_bookings(listing_id)}


def _ns_to_datetime(value: int) -> datetime:
    """把纳秒时间戳转成 UTC datetime；兼容历史秒级值，异常值回退 epoch。"""
    try:
        seconds = value / 1_000_000_000 if value > 10_000_000_000 else float(value)
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (ValueError, OSError, OverflowError):
        return datetime.fromtimestamp(0, tz=timezone.utc)


@app.get("/api/orders", response_model=OrderListResponse)
def get_orders(request: Request, limit: int = 20, offset: int = 0, client_id: str = ""):
    """当前身份的订单列表：分页、按时间倒序，只返回本人订单。

    身份解析与预订接口（POST /api/bookings）保持同一条链路：JWT > 游客 Cookie >
    legacy client_id。多带一个可选 client_id 入参，是为了让"游客凭证尚未建立"
    的场景也能读到刚刚预订的订单（预订写入用的就是同一个 client_id）。
    防串号不受影响：parse_identity 会拒绝自报 u_/v_ 前缀，且 JWT/Cookie 一旦存在
    就优先于该入参，无法靠传他人 id 查单。
    """
    if not 1 <= limit <= 100:
        raise HTTPException(status_code=422, detail="limit 须在 1~100 之间")
    if offset < 0:
        raise HTTPException(status_code=422, detail="offset 不能为负")
    identity = current_identity(request, client_id)
    rows = list_orders(identity.client_id, limit=limit, offset=offset)

    items: list[OrderItem] = []
    for row in rows:
        listing = get_listing_by_id(row["listing_id"])
        items.append(OrderItem(
            id=row["id"],
            listing_id=row["listing_id"],
            title=listing.title if listing else "房源已下架",
            location=listing.location if listing else "",
            price_per_night=listing.price_per_night if listing else 0,
            tags=listing.tags if listing else [],
            booked_at=_ns_to_datetime(int(row["created_at"])),
        ))
    return OrderListResponse(
        total=count_orders(identity.client_id),
        limit=limit,
        offset=offset,
        items=items,
    )


@app.get("/api/orders/stats", response_model=OrderStatsResponse)
def get_order_stats(request: Request, client_id: str = ""):
    """当前身份的订单统计：累计预订间数与消费金额（身份链同订单列表）。"""
    identity = current_identity(request, client_id)
    listing_ids = all_order_listing_ids(identity.client_id)
    total_spent = 0
    for lid in listing_ids:
        listing = get_listing_by_id(lid)
        if listing:
            total_spent += listing.price_per_night
    return OrderStatsResponse(total_orders=len(listing_ids), total_spent=total_spent)


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    session_id: str = Field(default="", description="留空则新建会话")
    client_id: str = Field(default="anonymous", description="游客标识，登录后由 token 决定")


@app.post("/api/chat", response_model=ChatResponse)
def post_chat(request: Request, payload: ChatRequest):
    """智能客服：自然语言对话，客服可查房源/余量/反馈但不会替用户预订。"""
    client_id = resolve_client_id(request, payload.client_id)

    session_id = payload.session_id.strip()
    if session_id:
        # 会话归属校验：不允许跨用户读写对话
        if not session_belongs_to(session_id, client_id):
            raise HTTPException(status_code=403, detail="会话不存在或无权访问")
    else:
        session_id = str(uuid.uuid4())
        create_chat_session(client_id, session_id)

    history = load_chat_history(session_id)
    append_chat_message(session_id, "user", payload.message)
    result = run_chat(payload.message, client_id, history=history, session_id=session_id)
    append_chat_message(session_id, "assistant", result.reply)
    return result


@app.get("/api/chat/history")
def get_chat_history(request: Request, session_id: str, client_id: str = "anonymous"):
    """读取指定会话的对话历史；必须属于当前用户。"""
    resolved = resolve_client_id(request, client_id)
    if not session_belongs_to(session_id, resolved):
        raise HTTPException(status_code=403, detail="会话不存在或无权访问")
    return {"session_id": session_id, "messages": load_chat_history(session_id)}


@app.post("/api/feedback")
def post_feedback(request: Request, feedback: Feedback):
    """记录反馈；身份以 token 为准，未登录才用请求体 client_id。"""
    if not Feedback.is_valid_action(feedback.action):
        raise HTTPException(status_code=400, detail="无效的反馈类型")
    feedback.client_id = resolve_client_id(request, feedback.client_id)
    save_feedback(feedback)
    return {
        "status": "ok", "listing_id": feedback.listing_id,
        "action": feedback.action, "client_id": feedback.client_id,
    }


@app.get("/api/feedback", response_model=list[Feedback])
def list_feedback(request: Request, client_id: str = "anonymous"):
    """查看当前身份的反馈；带 token 时以 token 为准。"""
    return load_feedback(resolve_client_id(request, client_id))


# 静态前端放在最后挂载，避免拦截 API 路由。
# 前后端分离模式下设置 SERVE_FRONTEND=0 关闭挂载，后端变为纯 API 服务。
# 默认挂载以保持本地单端口启动与既有测试兼容。
if os.getenv("SERVE_FRONTEND", "1") != "0":
    frontend_dir = Path(__file__).parent.parent / "frontend"
    if frontend_dir.exists():
        app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")
