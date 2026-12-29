"""AI 领域路由：推荐 / Agent 推荐 / 智能客服 / 会话历史。

RAG P1 之后的微服务拆分第一步（方案 A，AI 领域边界收口）：
- 把 AI 相关路由从 main.py 收口到独立 APIRouter，交易链路一字不动；
- 对外路径逐字不变（/api/recommend、/api/recommend-agent、/api/chat、/api/chat/history），
  openapi 契约与移动端契约不受影响；
- 复用 app.database / auth 的同一批函数，helper 在本模块内实现，main.py 仅 include_router；
- 为方案 B1（剥离为独立服务）预留边界：本模块是 AI 服务的单一入口。
"""

from __future__ import annotations

import os
import uuid

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app import auth
from app.agent import AgentRecommendation, run_agent
from app.chat import ChatResponse, run_chat
from app.database import (
    append_chat_message,
    create_chat_session,
    load_all_feedback,
    load_chat_history,
    load_feedback,
    rooms_and_covers_for_listings,
    session_belongs_to,
    user_exists,
)
from app.models import UserPreference
from app.recommend_cache import CACHE
from app.recommender import Recommendation, recommend
from app.seed import load_listings
from app.semantic import SemanticRanker

router = APIRouter()


# ---------------------------------------------------------------- 请求模型

class RecommendRequest(BaseModel):
    preference: UserPreference
    limit: int = Field(default=10, ge=1, le=40)
    client_id: str = Field(default="anonymous", description="游客标识，登录后由 token 决定")
    semantic: bool = Field(default=False, description="是否启用离线语义排序（默认关闭，行为不变）")


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    session_id: str = Field(default="", description="留空则新建会话")
    client_id: str = Field(default="anonymous", description="游客标识，登录后由 token 决定")


# ---------------------------------------------------------------- 本地 helper（与原 main.py 逐字一致）

def _current_identity(request: Request, body_client_id: str = "") -> auth.Identity:
    """统一身份依赖：JWT > 签名游客 Cookie > legacy client_id。"""
    try:
        return auth.parse_identity(
            authorization=request.headers.get("Authorization", ""),
            visitor_token=request.cookies.get(auth.VISITOR_COOKIE, ""),
            body_client_id=body_client_id,
            user_exists=user_exists,
        )
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc))


def _resolve_client_id(request: Request, body_client_id: str) -> str:
    return _current_identity(request, body_client_id).client_id


def _recommendations_with_rooms(items) -> list:
    """推荐结果的 listing 注入实时余量与管理员上传的封面图（单连接批量查询）。"""
    rooms, covers = rooms_and_covers_for_listings([item.listing.id for item in items])
    for item in items:
        item.listing.available_rooms = rooms.get(item.listing.id, 0)
        item.listing.cover_url = covers.get(item.listing.id, "")
    return items


# ---------------------------------------------------------------- B1：远程服务代理

def ai_service_mode() -> str:
    """AI 服务模式：embed（默认，本地直连）/ remote（转发到独立 AI 服务）。"""
    return os.getenv("AI_SERVICE_MODE", "embed").strip().lower()


async def _proxy_to_ai_service(request: Request) -> Response | None:
    """remote 模式下把当前请求透传到独立 AI 服务，返回其响应；embed 模式返回 None。

    透传 Authorization / Cookie 以复用共享 JWT 本地验签；透传原始 body 与 query，
    保证对客户端完全透明。网络异常时返回 502，不回退本地（避免行为不一致）。
    """
    if ai_service_mode() != "remote":
        return None
    import httpx
    base = os.getenv("AI_SERVICE_URL", "http://ai:8001").rstrip("/")
    url = base + request.url.path
    if request.url.query:
        url += "?" + request.url.query
    headers: dict[str, str] = {}
    authorization = request.headers.get("Authorization")
    if authorization:
        headers["Authorization"] = authorization
    cookie = request.headers.get("Cookie")
    if cookie:
        headers["Cookie"] = cookie
    body = await request.body()
    try:
        async with httpx.AsyncClient(timeout=float(os.getenv("AI_SERVICE_TIMEOUT", "30"))) as client:
            resp = await client.request(request.method, url, headers=headers, content=body)
    except Exception:
        return Response(content='{"detail":"AI 服务不可用"}', status_code=502, media_type="application/json")
    return Response(content=resp.content, status_code=resp.status_code, media_type=resp.headers.get("content-type", "application/json"))


# ---------------------------------------------------------------- 推荐

@router.post("/api/recommend", response_model=list[Recommendation])
async def post_recommend(request: Request, payload: RecommendRequest):
    """根据偏好返回推荐，仅叠加当前身份的历史反馈。

    带有效 token 时身份由 token 决定（请求体 client_id 被忽略）；
    不带 token 时回退游客标识，保持向后兼容。
    """
    proxied = await _proxy_to_ai_service(request)
    if proxied is not None:
        return proxied
    client_id = _resolve_client_id(request, payload.client_id)
    feedback = load_feedback(client_id)
    key = CACHE.make_key(payload.preference, payload.limit, payload.semantic, client_id, feedback)
    results = CACHE.get(key)
    if results is None:
        listings = load_listings()
        ranker = SemanticRanker().fit(listings) if payload.semantic else None
        results = recommend(
            pref=payload.preference,
            listings=listings,
            limit=payload.limit,
            feedback=feedback,
            ranker=ranker,
        )
        CACHE.set(key, results)
    # 余量与封面始终按当前库存实时注入，绝不随排序结果一起缓存
    return _recommendations_with_rooms(results)


@router.post("/api/recommend-agent", response_model=AgentRecommendation)
async def post_recommend_agent(request: Request, payload: RecommendRequest):
    """大模型 Agent loop 推荐：思考→工具→观察→再决策，返回完整决策轨迹。

    未配置 LLM_API_KEY 时由启发式策略驱动同一循环（mode=heuristic）；
    模型调用或输出异常时安全降级到规则推荐（mode=fallback），不返回 500。
    """
    proxied = await _proxy_to_ai_service(request)
    if proxied is not None:
        return proxied
    client_id = _resolve_client_id(request, payload.client_id)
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


# ---------------------------------------------------------------- 智能客服

@router.post("/api/chat", response_model=ChatResponse)
async def post_chat(request: Request, payload: ChatRequest):
    """智能客服：自然语言对话，客服可查房源/余量/反馈但不会替用户预订。"""
    proxied = await _proxy_to_ai_service(request)
    if proxied is not None:
        return proxied
    client_id = _resolve_client_id(request, payload.client_id)

    session_id = payload.session_id.strip()
    if session_id:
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


@router.get("/api/chat/history")
async def get_chat_history(request: Request, session_id: str, client_id: str = "anonymous"):
    """读取指定会话的对话历史；必须属于当前用户。"""
    proxied = await _proxy_to_ai_service(request)
    if proxied is not None:
        return proxied
    resolved = _resolve_client_id(request, client_id)
    if not session_belongs_to(session_id, resolved):
        raise HTTPException(status_code=403, detail="会话不存在或无权访问")
    return {"session_id": session_id, "messages": load_chat_history(session_id)}
