"""民宿推荐系统 API 入口。"""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import auth
from app.agent import AgentRecommendation, run_agent
from app.database import (
    create_user,
    get_user_by_name,
    init_db,
    load_all_feedback,
    load_feedback,
    migrate_guest_feedback,
    save_feedback,
    user_exists,
)
from app.models import Feedback, Listing, UserPreference
from app.recommender import Recommendation, recommend
from app.seed import DESTINATIONS, TAGS, get_listing_by_id, load_listings


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="民宿房源智能推荐系统", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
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


def resolve_client_id(request: Request, body_client_id: str) -> str:
    """从请求头解析身份；无 token 时回退游客标识（向后兼容）。

    有 Authorization 头但无效时明确拒绝 401，避免伪造 token 静默降级。
    """
    header = request.headers.get("Authorization", "")
    if not header:
        return body_client_id or "anonymous"
    if not header.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="认证格式错误")
    try:
        uid = auth.decode_token(header[len("Bearer "):].strip())
    except Exception:
        raise HTTPException(status_code=401, detail="凭证无效或已过期")
    if not user_exists(uid):
        raise HTTPException(status_code=401, detail="用户不存在")
    return auth.client_id_for_user(uid)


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
    return results


@app.get("/api/listings/{listing_id}", response_model=Listing)
def get_listing(listing_id: int):
    """房源详情。"""
    listing = get_listing_by_id(listing_id)
    if listing is None:
        raise HTTPException(status_code=404, detail="房源不存在")
    return listing


@app.get("/api/tags")
def get_tags():
    return {"tags": TAGS}


@app.get("/api/destinations")
def get_destinations():
    return {"destinations": DESTINATIONS}


@app.post("/api/register", response_model=TokenResponse)
def register(payload: RegisterRequest):
    """注册并登录：创建用户、迁移游客反馈、签发 JWT。"""
    uid = create_user(payload.username, auth.hash_password(payload.password))
    if uid is None:
        raise HTTPException(status_code=409, detail="用户名已存在")
    migrated = 0
    if payload.guest_client_id:
        migrated = migrate_guest_feedback(payload.guest_client_id, uid)
    return TokenResponse(
        access_token=auth.issue_token(uid), user_id=uid, migrated=migrated
    )


@app.post("/api/login", response_model=TokenResponse)
def login(payload: LoginRequest):
    """校验密码、迁移游客反馈、签发 JWT；失败统一返回 401。"""
    row = get_user_by_name(payload.username)
    if row is None or not auth.verify_password(payload.password, row[1]):
        raise HTTPException(status_code=401, detail="用户名或密码错误")
    uid = row[0]
    migrated = 0
    if payload.guest_client_id:
        migrated = migrate_guest_feedback(payload.guest_client_id, uid)
    return TokenResponse(
        access_token=auth.issue_token(uid), user_id=uid, migrated=migrated
    )


@app.get("/api/me")
def me(request: Request):
    """返回当前 token 对应的身份（前端恢复登录态用）。"""
    client_id = resolve_client_id(request, "")
    if client_id == "anonymous":
        raise HTTPException(status_code=401, detail="未登录")
    return {"client_id": client_id, "user_id": int(client_id[2:])}


@app.post("/api/recommend", response_model=list[Recommendation])
def post_recommend(request: Request, payload: RecommendRequest):
    """根据偏好返回推荐，仅叠加当前身份的历史反馈。

    带有效 token 时身份由 token 决定（请求体 client_id 被忽略）；
    不带 token 时回退游客标识，保持向后兼容。
    """
    client_id = resolve_client_id(request, payload.client_id)
    return recommend(
        pref=payload.preference,
        listings=load_listings(),
        limit=payload.limit,
        feedback=load_feedback(client_id),
    )


@app.post("/api/recommend-agent", response_model=AgentRecommendation)
def post_recommend_agent(request: Request, payload: RecommendRequest):
    """大模型 Agent loop 推荐：思考→工具→观察→再决策，返回完整决策轨迹。

    未配置 LLM_API_KEY 时由启发式策略驱动同一循环（mode=heuristic）；
    模型调用或输出异常时安全降级到规则推荐（mode=fallback），不返回 500。
    """
    client_id = resolve_client_id(request, payload.client_id)
    try:
        return run_agent(
            pref=payload.preference,
            listings=load_listings(),
            feedback=load_feedback(client_id),
            limit=payload.limit,
            all_feedback=load_all_feedback(),
        )
    except Exception as exc:  # 兜底：任何意外都不影响推荐可用性
        return AgentRecommendation(
            recommendations=recommend(
                pref=payload.preference,
                listings=load_listings(),
                limit=payload.limit,
                feedback=load_feedback(client_id),
            ),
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


# 静态前端放在最后挂载，避免拦截 API 路由
frontend_dir = Path(__file__).parent.parent / "frontend"
app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")
