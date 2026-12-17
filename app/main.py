"""民宿推荐系统 API 入口。"""

import os
import uuid
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from app import auth, images
from app.agent import AgentRecommendation, run_agent
from app.chat import ChatResponse, run_chat
from app.database import (
    MAX_NIGHTS,
    add_listing_image,
    ORDER_STATUSES,
    all_order_listing_ids,
    allowed_actions,
    append_chat_message,
    apply_payment_result,
    cancel_booking,
    check_in_booking,
    check_out_booking,
    count_bookings,
    count_listing_images,
    count_orders,
    create_booking,
    create_chat_session,
    create_user,
    cover_for_listings,
    delete_listing_image,
    ensure_admin_user,
    ensure_inventory,
    expire_no_shows,
    expire_unpaid_bookings,
    get_all_available_rooms,
    get_available_rooms,
    get_booking_detail,
    get_calendar,
    get_order_stats as db_order_stats,
    get_payment,
    get_user_by_name,
    init_db,
    is_admin_user,
    list_listing_images,
    list_orders,
    load_all_feedback,
    load_chat_history,
    load_feedback,
    migrate_guest_feedback,
    record_payment_event,
    reorder_listing_images,
    save_feedback,
    session_belongs_to,
    set_cover_image,
    today_local,
    try_book_room,
    user_exists,
)
from app.models import (
    Feedback,
    Listing,
    ListingImage,
    OrderDetailResponse,
    OrderEvent,
    OrderItem,
    OrderListResponse,
    OrderStatsResponse,
    PaymentEvent,
    UserPreference,
)
from app.payments import current_provider_name, get_provider
from app.recommender import Recommendation, recommend
from app.seed import DESTINATIONS, TAGS, get_listing_by_id, load_listings


@asynccontextmanager
async def lifespan(app: FastAPI):
    auth.require_secure_secret()  # 生产禁用开发密钥，防止 token 被伪造
    init_db()
    ensure_inventory()
    # 管理员账号由 .env 自动创建/提升，仓库不含默认弱口令
    _admin_name = os.getenv("ADMIN_USERNAME", "").strip()
    _admin_pwd = os.getenv("ADMIN_PASSWORD", "")
    if _admin_name and len(_admin_pwd) >= 8:
        ensure_admin_user(_admin_name, auth.hash_password(_admin_pwd))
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
    is_admin: bool = False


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


def require_admin(request: Request) -> auth.Identity:
    """管理接口依赖：必须持有有效登录凭证，且该用户 is_admin=1。"""
    identity = current_identity(request, "")
    if not identity.authenticated or identity.user_id is None:
        raise HTTPException(status_code=401, detail="请先登录管理员账号")
    if not is_admin_user(identity.user_id):
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return identity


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
    """把实时余量与封面图注入房源对象（批量查询，避免 N+1）。"""
    rooms = get_all_available_rooms()
    covers = cover_for_listings([item.id for item in items])
    return [
        item.model_copy(update={
            "available_rooms": rooms.get(item.id, 0),
            "cover_url": covers.get(item.id, ""),
        })
        for item in items
    ]


def _listing_image_models(rows: list[dict]) -> list[ListingImage]:
    return [
        ListingImage(
            id=r["id"], url=r["url"], width=r["width"], height=r["height"],
            size_bytes=r["size_bytes"], original_name=r.get("original_name", ""),
            is_cover=r["is_cover"], sort_order=r["sort_order"],
        )
        for r in rows
    ]


def _recommendations_with_rooms(items) -> list:
    """推荐结果的 listing 注入实时余量与管理员上传的封面图。"""
    rooms = get_all_available_rooms()
    covers = cover_for_listings([item.listing.id for item in items])
    for item in items:
        item.listing.available_rooms = rooms.get(item.listing.id, 0)
        item.listing.cover_url = covers.get(item.listing.id, "")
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
    rows = list_listing_images(listing_id)
    listing.images = _listing_image_models(rows)
    listing.cover_url = next(
        (r["url"] for r in rows if r["is_cover"]),
        rows[0]["url"] if rows else "",
    )
    return listing


@app.get("/api/listings/{listing_id}/images")
def get_listing_images(listing_id: int):
    """公开只读：房源图片列表（按展示顺序，含封面标记）。"""
    if get_listing_by_id(listing_id) is None:
        raise HTTPException(status_code=404, detail="房源不存在")
    return {"listing_id": listing_id, "items": list_listing_images(listing_id)}


@app.get("/api/listings/{listing_id}/calendar")
def get_listing_calendar(
    listing_id: int,
    start: date | None = Query(default=None, alias="from"),
    end: date | None = Query(default=None, alias="to"),
):
    """按天返回房源容量与剩余（默认今天起 30 天），供前端日历禁用售罄日期。"""
    if get_listing_by_id(listing_id) is None:
        raise HTTPException(status_code=404, detail="房源不存在")
    today = today_local()
    start = start or today
    end = end or today + timedelta(days=30)
    if end <= start:
        raise HTTPException(status_code=422, detail="结束日期必须晚于开始日期")
    if (end - start).days > 180:
        raise HTTPException(status_code=422, detail="日历查询区间不能超过 180 天")
    return {
        "listing_id": listing_id,
        "from": start.isoformat(),
        "to": end.isoformat(),
        "days": get_calendar(listing_id, start, end),
    }


@app.get("/api/listings/{listing_id}/availability")
def get_listing_availability(
    listing_id: int,
    check_in: date,
    check_out: date,
    rooms: int = 1,
):
    """查询指定日期区间的可订性、最低余量与总价。"""
    listing = get_listing_by_id(listing_id)
    if listing is None:
        raise HTTPException(status_code=404, detail="房源不存在")
    nights = (check_out - check_in).days
    if nights < 1:
        raise HTTPException(status_code=422, detail="离店日期必须晚于入住日期")
    if nights > MAX_NIGHTS:
        raise HTTPException(status_code=422, detail=f"单次最多预订 {MAX_NIGHTS} 晚")
    if not 1 <= rooms <= 10:
        raise HTTPException(status_code=422, detail="间数须在 1~10 之间")
    days = get_calendar(listing_id, check_in, check_out)
    min_remaining = min((d["remaining"] for d in days), default=0)
    return {
        "listing_id": listing_id,
        "check_in": check_in.isoformat(),
        "check_out": check_out.isoformat(),
        "nights": nights,
        "rooms": rooms,
        "available": all(d["remaining"] >= rooms for d in days),
        "min_remaining": min_remaining,
        "unit_price": listing.price_per_night,
        "total_price": listing.price_per_night * nights * rooms,
        "days": days,
    }


@app.get("/api/map/listings")
def map_listings(
    destination: str = "",
    tags: str = "",
    price_min: int | None = Query(default=None, ge=0),
    price_max: int | None = Query(default=None, ge=0),
    bounds: str = "",
    check_in: date | None = None,
    check_out: date | None = None,
):
    """地图找房：返回带 GCJ-02 坐标的房源标记，支持视野/目的地/标签/价格/日期余量过滤。

    bounds 格式为 ``min_lat,max_lat,min_lng,max_lng``；tags 为逗号分隔且需全部命中；
    未传日期时按「今天→明天」计算余量，与下单默认口径一致。
    """
    if price_min is not None and price_max is not None and price_min > price_max:
        raise HTTPException(status_code=422, detail="最低价不能高于最高价")
    box = None
    if bounds:
        parts = bounds.split(",")
        if len(parts) != 4:
            raise HTTPException(status_code=422, detail="bounds 格式应为 min_lat,max_lat,min_lng,max_lng")
        try:
            min_lat, max_lat, min_lng, max_lng = (float(p) for p in parts)
        except ValueError:
            raise HTTPException(status_code=422, detail="bounds 含非法数字")
        if not (-90 <= min_lat <= max_lat <= 90 and -180 <= min_lng <= max_lng <= 180):
            raise HTTPException(status_code=422, detail="bounds 超出合法经纬度范围")
        box = (min_lat, max_lat, min_lng, max_lng)
    if (check_in is None) != (check_out is None):
        raise HTTPException(status_code=422, detail="check_in 与 check_out 需同时提供")
    today = today_local()
    if check_in is None:
        check_in, check_out = today, today + timedelta(days=1)
    nights = (check_out - check_in).days
    if nights < 1:
        raise HTTPException(status_code=422, detail="离店日期必须晚于入住日期")
    if nights > MAX_NIGHTS:
        raise HTTPException(status_code=422, detail=f"单次最多预订 {MAX_NIGHTS} 晚")
    want_tags = [t.strip() for t in tags.split(",") if t.strip()]
    items = []
    for listing in load_listings():
        if listing.lat is None or listing.lng is None:
            continue
        if destination and listing.location.split("·")[0] != destination:
            continue
        if want_tags and not all(t in listing.tags for t in want_tags):
            continue
        if price_min is not None and listing.price_per_night < price_min:
            continue
        if price_max is not None and listing.price_per_night > price_max:
            continue
        if box is not None:
            min_lat, max_lat, min_lng, max_lng = box
            if not (min_lat <= listing.lat <= max_lat and min_lng <= listing.lng <= max_lng):
                continue
        days = get_calendar(listing.id, check_in, check_out)
        remaining = min((d["remaining"] for d in days), default=0)
        items.append({
            "id": listing.id,
            "title": listing.title,
            "location": listing.location,
            "lat": listing.lat,
            "lng": listing.lng,
            "price_per_night": listing.price_per_night,
            "rating": listing.rating,
            "tags": listing.tags,
            "available_rooms": remaining,
        })
    covers = cover_for_listings([item["id"] for item in items])
    for item in items:
        item["cover_url"] = covers.get(item["id"], "")
    return {
        "count": len(items[:200]),
        "check_in": check_in.isoformat(),
        "check_out": check_out.isoformat(),
        "nights": nights,
        "items": items[:200],
    }



# ---------------------------------------------------------------- 管理后台：房源图片

@app.get("/api/admin/listings")
def admin_listings(admin=Depends(require_admin)):
    """后台房源列表：附带图片数量与封面缩略图。"""
    items = load_listings()
    covers = cover_for_listings([item.id for item in items])
    counts = {}
    for item in items:
        counts[item.id] = count_listing_images(item.id)
    return {
        "count": len(items),
        "items": [{
            "id": item.id,
            "title": item.title,
            "location": item.location,
            "price_per_night": item.price_per_night,
            "tags": item.tags,
            "image_count": counts[item.id],
            "cover_url": covers.get(item.id, ""),
        } for item in items],
    }


@app.get("/api/admin/listings/{listing_id}/images")
def admin_listing_images(listing_id: int, admin=Depends(require_admin)):
    if get_listing_by_id(listing_id) is None:
        raise HTTPException(status_code=404, detail="房源不存在")
    return {"listing_id": listing_id, "items": list_listing_images(listing_id)}


@app.post("/api/admin/listings/{listing_id}/images", status_code=201)
async def admin_upload_images(listing_id: int, request: Request, admin=Depends(require_admin)):
    """一次上传多张图片：魔数+结构校验 → 服务端命名落盘 → 写库；失败不残留文件。"""
    if get_listing_by_id(listing_id) is None:
        raise HTTPException(status_code=404, detail="房源不存在")
    body = await request.body()
    try:
        files = images.parse_multipart_files(body, request.headers.get("content-type", ""))
    except images.ImageValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    if not files:
        raise HTTPException(status_code=422, detail="未选择文件")
    if len(files) > images.MAX_FILES_PER_REQUEST:
        raise HTTPException(status_code=422, detail="单次最多上传 10 张")

    prepared, errors = [], []
    for original, data in files:
        try:
            info = images.inspect_image(data)
            prepared.append((original, data, info))
        except images.ImageValidationError as exc:
            errors.append({"file": original, "message": str(exc)})
    if not prepared:
        raise HTTPException(status_code=422, detail={"message": "没有可用图片", "errors": errors})
    if count_listing_images(listing_id) + len(prepared) > images.MAX_IMAGES_PER_LISTING:
        raise HTTPException(status_code=413, detail="单个房源最多 12 张图片")

    created = []
    for original, data, info in prepared:
        filename = images.new_filename(info)
        images.write_file(filename, data)
        try:
            rec = add_listing_image(
                listing_id, filename, info.width, info.height,
                info.size_bytes, original, int(admin.user_id or 0),
            )
        except Exception:
            images.remove_file(filename)  # DB 失败时清理已写文件，避免孤儿
            raise HTTPException(status_code=500, detail="图片入库失败")
        created.append(rec)
    return {
        "listing_id": listing_id,
        "created": created,
        "errors": errors,
        "total": count_listing_images(listing_id),
    }


class ImagePatchRequest(BaseModel):
    is_cover: bool = False


@app.patch("/api/admin/images/{image_id}")
def admin_patch_image(image_id: int, payload: ImagePatchRequest, admin=Depends(require_admin)):
    """设为封面（同房源其它图片自动取消封面）。"""
    if payload.is_cover:
        rec = set_cover_image(image_id)
    else:
        rec = None
    if rec is None:
        raise HTTPException(status_code=404, detail="图片不存在")
    return {"status": "ok", "item": rec}


class ImageOrderRequest(BaseModel):
    ids: list[int]


@app.put("/api/admin/listings/{listing_id}/images/order")
def admin_reorder_images(listing_id: int, payload: ImageOrderRequest, admin=Depends(require_admin)):
    if not reorder_listing_images(listing_id, payload.ids):
        raise HTTPException(status_code=422, detail="排序列表必须包含该房源的全部图片")
    return {"status": "ok", "items": list_listing_images(listing_id)}


@app.delete("/api/admin/images/{image_id}")
def admin_delete_image(image_id: int, admin=Depends(require_admin)):
    """删除图片记录与磁盘文件；删除封面后自动顺延下一张。"""
    rec = delete_listing_image(image_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="图片不存在")
    images.remove_file(rec["filename"])
    return {"status": "ok", "id": image_id, "deleted_filename": rec["filename"]}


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
        access_token=auth.issue_token(uid), user_id=uid, migrated=migrated,
        is_admin=is_admin_user(uid)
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
        access_token=auth.issue_token(uid), user_id=uid, migrated=migrated,
        is_admin=is_admin_user(uid)
    )


@app.get("/api/me")
def me(request: Request):
    """返回当前凭证对应的登录身份（前端恢复登录态用）。游客凭证不算登录。"""
    identity = current_identity(request, "")
    if not identity.authenticated or identity.user_id is None:
        raise HTTPException(status_code=401, detail="未登录")
    return {"client_id": identity.client_id, "user_id": identity.user_id,
            "is_admin": is_admin_user(identity.user_id)}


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
    check_in: date = Field(description="入住日期 YYYY-MM-DD")
    check_out: date = Field(description="离店日期 YYYY-MM-DD（不占当晚）")
    rooms: int = Field(default=1, ge=1, le=10, description="间数")
    guests: int = Field(default=1, ge=1, le=50, description="入住人数")
    idempotency_key: str = Field(default="", max_length=100, description="幂等键，重复提交返回同一订单")
    client_id: str = Field(default="anonymous", description="兼容标识，登录后由 token 决定")

    @model_validator(mode="after")
    def validate_dates(self) -> "BookingRequest":
        if self.check_out <= self.check_in:
            raise ValueError("离店日期必须晚于入住日期")
        if (self.check_out - self.check_in).days > MAX_NIGHTS:
            raise ValueError(f"单次最多预订 {MAX_NIGHTS} 晚")
        return self


class BookingResponse(BaseModel):
    status: str
    id: int
    code: str
    listing_id: int
    check_in: str
    check_out: str
    nights: int
    rooms: int
    guests: int
    unit_price: int
    total_price: int
    remaining_rooms: int
    message: str
    client_id: str
    payment_no: str = ""
    payment_amount: int = 0
    hold_expires_at: datetime | None = None
    pay_url: str = ""


@app.post("/api/bookings", response_model=BookingResponse, status_code=201)
def post_booking(request: Request, payload: BookingRequest):
    """多日预订：按夜原子扣减库存并创建待支付订单与支付单（超时未支付自动释放）。

    任一晚不足整单回滚并返回 409（含冲突日期）；响应带支付单号与收银台地址。
    """
    client_id = resolve_client_id(request, payload.client_id)
    ok, result = create_booking(
        payload.listing_id,
        client_id,
        payload.check_in,
        payload.check_out,
        rooms=payload.rooms,
        guests=payload.guests,
        idempotency_key=payload.idempotency_key,
    )
    if not ok:
        raise HTTPException(status_code=int(result.get("status", 409)), detail=result)
    payment_no = str(result.get("payment_no") or "")
    hold_raw = result.get("hold_expires_at")
    return BookingResponse(
        status=result["status"],
        id=int(result["id"]),
        code=result["code"],
        listing_id=int(result["listing_id"]),
        check_in=result["check_in"],
        check_out=result["check_out"],
        nights=int(result["nights"]),
        rooms=int(result["rooms"]),
        guests=int(result["guests"]),
        unit_price=int(result["unit_price"]),
        total_price=int(result["total_price"]),
        remaining_rooms=int(result.get("remaining_rooms", 0)),
        message="预订成功，请尽快完成支付",
        client_id=client_id,
        payment_no=payment_no,
        payment_amount=int(result["total_price"]) * 100,
        hold_expires_at=_ns_to_datetime(int(hold_raw)) if hold_raw else None,
        pay_url=f"pay.html?payment_no={payment_no}" if payment_no else "",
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


def _order_item_from_row(row: dict) -> OrderItem:
    """把订单行组装成带房源展示信息、状态、支付与可执行动作的 OrderItem。"""
    listing = get_listing_by_id(row["listing_id"])
    if row.get("check_in") and row.get("check_out"):
        actions = allowed_actions(
            row.get("status", "confirmed"), row["check_in"], row["check_out"]
        )
    else:
        actions = {"can_pay": False, "can_check_in": False, "can_check_out": False, "can_cancel": False}
    paid_raw = row.get("payment_paid_at") or row.get("paid_at")
    hold_raw = row.get("hold_expires_at")
    return OrderItem(
        id=int(row["id"]),
        listing_id=int(row["listing_id"]),
        title=listing.title if listing else "房源已下架",
        location=listing.location if listing else "",
        price_per_night=listing.price_per_night if listing else 0,
        tags=listing.tags if listing else [],
        cover_url=cover_for_listings([int(row["listing_id"])]).get(int(row["listing_id"]), ""),
        booked_at=_ns_to_datetime(int(row["created_at"])),
        code=row.get("code") or "",
        check_in=row.get("check_in") or "",
        check_out=row.get("check_out") or "",
        nights=int(row.get("nights") or 0),
        rooms=int(row.get("rooms") or 1),
        guests=int(row.get("guests") or 1),
        unit_price=int(row.get("unit_price") or 0),
        total_price=int(row.get("total_price") or 0),
        status=row.get("status") or "confirmed",
        payment_no=row.get("payment_no") or "",
        payment_status=row.get("payment_status") or "",
        payment_amount=int(row.get("payment_amount") or 0),
        paid_at=_ns_to_datetime(int(paid_raw)) if paid_raw else None,
        hold_expires_at=_ns_to_datetime(int(hold_raw)) if hold_raw else None,
        **actions,
    )


@app.get("/api/orders", response_model=OrderListResponse)
def get_orders(
    request: Request,
    limit: int = 20,
    offset: int = 0,
    status: str = "",
    client_id: str = "",
):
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
    if status and status not in ORDER_STATUSES:
        raise HTTPException(status_code=422, detail="无效的订单状态筛选")
    expire_unpaid_bookings()
    expire_no_shows()
    identity = current_identity(request, client_id)
    rows = list_orders(identity.client_id, limit=limit, offset=offset, status=status)
    items = [_order_item_from_row(row) for row in rows]
    return OrderListResponse(
        total=count_orders(identity.client_id, status=status),
        limit=limit,
        offset=offset,
        items=items,
    )


@app.get("/api/orders/stats", response_model=OrderStatsResponse)
def get_order_stats(request: Request, client_id: str = ""):
    """当前身份的订单统计：有效订单数与累计消费（取消与待支付订单不计入）。"""
    expire_unpaid_bookings()
    expire_no_shows()
    identity = current_identity(request, client_id)
    total_orders, total_spent = db_order_stats(identity.client_id)
    return OrderStatsResponse(total_orders=total_orders, total_spent=total_spent)


@app.get("/api/orders/{order_id}", response_model=OrderDetailResponse)
def get_order(order_id: int, request: Request, client_id: str = ""):
    """订单详情 + 状态时间线 + 支付事件；非本人返回 404。"""
    expire_unpaid_bookings()
    expire_no_shows()
    identity = current_identity(request, client_id)
    ok, data = get_booking_detail(order_id, identity.client_id)
    if not ok:
        raise HTTPException(status_code=int(data.get("status", 404)), detail=data.get("message", "订单不存在"))
    events = [
        OrderEvent(
            from_status=e["from_status"],
            to_status=e["to_status"],
            actor=e["actor"],
            note=e["note"],
            created_at=_ns_to_datetime(int(e["created_at"])),
        )
        for e in data.get("events", [])
    ]
    payment_events = [
        PaymentEvent(
            type=e["type"],
            payload=e.get("payload", ""),
            created_at=_ns_to_datetime(int(e["created_at"])),
        )
        for e in data.get("payment_events", [])
    ]
    return OrderDetailResponse(
        order=_order_item_from_row(data), events=events, payment_events=payment_events
    )


class OrderActionResponse(BaseModel):
    status: str
    id: int
    message: str


class CancelRequest(BaseModel):
    reason: str = Field(default="", max_length=200)


@app.post("/api/orders/{order_id}/check-in", response_model=OrderActionResponse)
def post_check_in(order_id: int, request: Request, client_id: str = ""):
    """办理入住：仅订单本人，入住日当天至离店日前。"""
    identity = current_identity(request, client_id)
    ok, result = check_in_booking(order_id, identity.client_id)
    if not ok:
        raise HTTPException(status_code=int(result.get("status", 409)), detail=result)
    return OrderActionResponse(status=result["status"], id=order_id, message="入住成功")


@app.post("/api/orders/{order_id}/check-out", response_model=OrderActionResponse)
def post_check_out(order_id: int, request: Request, client_id: str = ""):
    """办理退房：仅订单本人，已入住状态；支持提前退房并释放剩余夜库存。"""
    identity = current_identity(request, client_id)
    ok, result = check_out_booking(order_id, identity.client_id)
    if not ok:
        raise HTTPException(status_code=int(result.get("status", 409)), detail=result)
    return OrderActionResponse(status=result["status"], id=order_id, message="退房成功")


@app.post("/api/orders/{order_id}/cancel", response_model=OrderActionResponse)
def post_cancel(
    order_id: int,
    request: Request,
    payload: CancelRequest | None = None,
    client_id: str = "",
):
    """取消订单：仅订单本人；待支付直接关闭释放库存，已支付入住日前取消全额退款。"""
    identity = current_identity(request, client_id)
    reason = payload.reason if payload else ""
    ok, result = cancel_booking(order_id, identity.client_id, reason=reason)
    if not ok:
        raise HTTPException(status_code=int(result.get("status", 409)), detail=result)
    message = "取消成功"
    if result.get("refunded"):
        message = f"取消成功，已全额退款 ¥{int(result.get('refund_amount', 0))}"
    return OrderActionResponse(status=result["status"], id=order_id, message=message)


class PaymentResponse(BaseModel):
    """支付单状态（收银台轮询 / 支付结果）。"""

    payment_no: str
    booking_id: int
    amount: int = Field(ge=0, description="支付金额（分）")
    currency: str = "CNY"
    provider: str = "mock"
    status: str
    method: str = ""
    provider_trade_no: str = ""
    paid_at: datetime | None = None
    closed_at: datetime | None = None
    refunded_at: datetime | None = None
    hold_expires_at: datetime | None = None
    booking_status: str = ""
    code: str = ""
    check_in: str = ""
    check_out: str = ""
    nights: int = 0
    rooms: int = 1
    booking_total_price: int = 0
    events: list[PaymentEvent] = Field(default_factory=list)
    message: str = ""


def _payment_response(data: dict, message: str = "") -> PaymentResponse:
    """把数据库支付单 dict 转为响应模型（纳秒时间戳 -> datetime）。"""
    def _dt(key):
        raw = data.get(key)
        return _ns_to_datetime(int(raw)) if raw else None

    return PaymentResponse(
        payment_no=str(data.get("payment_no") or ""),
        booking_id=int(data.get("booking_id") or 0),
        amount=int(data.get("amount") or 0),
        currency=str(data.get("currency") or "CNY"),
        provider=str(data.get("provider") or "mock"),
        status=str(data.get("status") or "pending"),
        method=str(data.get("method") or ""),
        provider_trade_no=str(data.get("provider_trade_no") or ""),
        paid_at=_dt("paid_at"),
        closed_at=_dt("closed_at"),
        refunded_at=_dt("refunded_at"),
        hold_expires_at=_dt("hold_expires_at"),
        booking_status=str(data.get("booking_status") or ""),
        code=str(data.get("code") or ""),
        check_in=str(data.get("check_in") or ""),
        check_out=str(data.get("check_out") or ""),
        nights=int(data.get("nights") or 0),
        rooms=int(data.get("rooms") or 1),
        booking_total_price=int(data.get("booking_total_price") or 0),
        events=[
            PaymentEvent(
                type=e.get("type", ""),
                payload=e.get("payload", ""),
                created_at=_ns_to_datetime(int(e.get("created_at") or 0)),
            )
            for e in data.get("events", [])
        ],
        message=message,
    )


@app.get("/api/payments/{payment_no}", response_model=PaymentResponse)
def get_payment_status(payment_no: str, request: Request, client_id: str = ""):
    """查询支付单状态（收银台轮询）；仅本人，非本人返回 404。"""
    identity = current_identity(request, client_id)
    ok, data = get_payment(payment_no, identity.client_id)
    if not ok:
        raise HTTPException(status_code=int(data.get("status", 404)), detail=data.get("message", "支付单不存在"))
    return _payment_response(data)


class PayRequest(BaseModel):
    result: str = Field(default="success", description="模拟支付结果：success / fail")


@app.post("/api/payments/{payment_no}/pay", response_model=PaymentResponse)
def post_mock_pay(
    payment_no: str,
    request: Request,
    payload: PayRequest | None = None,
    client_id: str = "",
):
    """自建模拟收银台确认支付：仅 PAYMENT_PROVIDER=mock 时可用，仅支付单本人。

    result=success 将支付单置 paid 并把订单从 pending_payment 置 confirmed（幂等）；
    result=fail 将支付单置 failed，订单仍待支付可重试。
    """
    if current_provider_name() != "mock":
        raise HTTPException(status_code=404, detail="模拟支付接口已禁用（当前为真实网关）")
    result = (payload.result if payload else "success").strip().lower()
    if result not in ("success", "fail"):
        raise HTTPException(status_code=422, detail="result 只能是 success 或 fail")
    identity = current_identity(request, client_id)
    ok, data = apply_payment_result(
        payment_no, identity.client_id, success=(result == "success"), actor=identity.client_id
    )
    if not ok:
        raise HTTPException(status_code=int(data.get("status", 409)), detail=data)
    message = "支付成功" if data.get("status") == "paid" else "支付失败，请重试"
    return _payment_response(data, message=message)


class NotifyRequest(BaseModel):
    payment_no: str
    amount: int = Field(ge=0, description="网关通知金额（分）")
    status: str = Field(description="paid / failed")
    provider_trade_no: str = ""
    sign: str = ""


@app.post("/api/payments/notify/{provider}")
def post_payment_notify(provider: str, payload: NotifyRequest):
    """支付网关异步回调入口：验签 -> 校验金额 -> 幂等应用结果；无需 JWT。

    真实网关接入后由网关服务端调用；Mock 网关用 HMAC-SHA256 签名模拟验签。
    """
    configured = current_provider_name()
    provider_obj = get_provider(provider)
    if provider_obj is None or provider.lower() != configured:
        raise HTTPException(status_code=404, detail="不支持的支付网关")
    raw = payload.model_dump()
    if not provider_obj.verify_notify(raw):
        raise HTTPException(status_code=400, detail="签名校验失败")
    ok, data = get_payment(payload.payment_no, "")
    if not ok:
        raise HTTPException(status_code=404, detail="支付单不存在")
    if int(payload.amount) != int(data.get("amount", -1)):
        record_payment_event(
            payload.payment_no, "notify_reject",
            f"回调金额不一致：通知 {payload.amount} 分 / 应付 {data.get('amount')} 分",
        )
        raise HTTPException(status_code=400, detail="金额不一致，拒绝确认")
    status = payload.status.strip().lower()
    if status not in ("paid", "failed"):
        raise HTTPException(status_code=422, detail="status 只能是 paid 或 failed")
    ok, result = apply_payment_result(
        payload.payment_no,
        "",
        success=(status == "paid"),
        actor=f"provider:{provider}",
        provider_trade_no=payload.provider_trade_no or provider_obj.trade_no(payload.payment_no),
    )
    if not ok:
        raise HTTPException(status_code=int(result.get("status", 409)), detail=result)
    return {"code": "SUCCESS", "payment_no": payload.payment_no, "status": result.get("status")}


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


# 上传图片：独立目录挂载，配合 nosniff 响应头，避免上传内容被当作脚本执行。
# 动态解析目录，让测试可把 UPLOAD_DIR 指向临时目录而不重建 app。
class _UploadStaticFiles(StaticFiles):
    def lookup_path(self, path: str):
        self.all_directories = self.get_directories(str(images.UPLOAD_DIR), None)
        return super().lookup_path(path)


images.ensure_upload_dir()
app.mount("/uploads", _UploadStaticFiles(directory=str(images.UPLOAD_DIR), check_dir=False), name="uploads")


@app.middleware("http")
async def _uploads_nosniff(request: Request, call_next):
    resp = await call_next(request)
    if request.url.path.startswith("/uploads/"):
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["Cache-Control"] = "public, max-age=86400"
    return resp


# 静态前端放在最后挂载，避免拦截 API 路由。
# 前后端分离模式下设置 SERVE_FRONTEND=0 关闭挂载，后端变为纯 API 服务。
# 默认挂载以保持本地单端口启动与既有测试兼容。
if os.getenv("SERVE_FRONTEND", "1") != "0":
    frontend_dir = Path(__file__).parent.parent / "frontend"
    if frontend_dir.exists():
        app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")
