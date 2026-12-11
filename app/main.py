"""民宿推荐系统 API 入口。"""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.database import init_db, load_feedback, save_feedback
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
    client_id: str = Field(default="anonymous", description="用户标识")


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


@app.post("/api/recommend", response_model=list[Recommendation])
def post_recommend(request: RecommendRequest):
    """根据偏好返回推荐，仅叠加当前用户的历史反馈。"""
    return recommend(
        pref=request.preference,
        listings=load_listings(),
        limit=request.limit,
        feedback=load_feedback(request.client_id),
    )


@app.post("/api/feedback")
def post_feedback(feedback: Feedback):
    """记录用户反馈。"""
    if not Feedback.is_valid_action(feedback.action):
        raise HTTPException(status_code=400, detail="无效的反馈类型")
    save_feedback(feedback)
    return {"status": "ok", "listing_id": feedback.listing_id, "action": feedback.action}


@app.get("/api/feedback", response_model=list[Feedback])
def list_feedback(client_id: str = "anonymous"):
    """查看指定用户的反馈（调试用）。"""
    return load_feedback(client_id)


# 静态前端放在最后挂载，避免拦截 API 路由
frontend_dir = Path(__file__).parent.parent / "frontend"
app.mount("/", StaticFiles(directory=str(frontend_dir), html=True), name="frontend")
