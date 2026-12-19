"""AI 微服务独立入口。

方案 B1：AI 能力（推荐 / Agent / 语义 / 客服）从主 backend 剥离为独立服务，
可单独部署、扩容、限流。复用 app/ai_api.py 的 router 与 app/ 下的全部 AI 模块，
共享同一数据库与 JWT 密钥（本地验签，无中心 auth 往返）。

启动：
    uvicorn services.ai.main:app --host 0.0.0.0 --port 8001

主 backend 通过 AI_SERVICE_MODE=remote + AI_SERVICE_URL 转发到本服务；
默认 embed 模式（本地直连）保持测试与单端口启动不变。
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import auth
from app.ai_api import router as ai_router
from app.database import ensure_inventory, init_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    auth.require_secure_secret()
    init_db()
    ensure_inventory()
    yield


app = FastAPI(
    title="民宿 AI 服务",
    version="0.1.0",
    description="推荐 / Agent / 语义检索 / 智能客服的独立微服务",
    lifespan=lifespan,
)

app.include_router(ai_router)


@app.get("/health")
def health():
    return {"status": "ok", "service": "ai", "mode": os.getenv("AI_SERVICE_MODE", "remote")}
