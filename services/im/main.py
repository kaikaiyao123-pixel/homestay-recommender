"""IM 微服务独立入口（方案 B2）。

把即时通讯从主 backend 剥离为独立服务，通过 Redis pub/sub 做跨实例广播，
支持水平扩展多副本。ticket 存于共享数据库（im_issue_ticket/im_consume_ticket），
主服务签发、IM 服务消费天然互通；JWT 共享密钥本地验签，无需中心 auth。

启动：
    uvicorn services.im.main:app --host 0.0.0.0 --port 8002
    # 配置 IM_REDIS_URL=redis://redis:6379/0 启用跨实例广播

前端 WS 地址用 window.__WS_BASE__ 指向本服务（如 wss://host/api/im/ws 的反代）。
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import auth, im
from app.database import init_db


@asynccontextmanager
async def lifespan(app: FastAPI):
    auth.require_secure_secret()
    init_db()
    yield


app = FastAPI(
    title="民宿 IM 服务",
    version="0.1.0",
    description="即时通讯 WebSocket 与会话接口，Redis pub/sub 跨实例广播",
    lifespan=lifespan,
)

# im.router 已带 prefix="/api"，与主服务挂载方式一致（路径逐字不变）。
app.include_router(im.router)


@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "im",
        "redis": "enabled" if os.getenv("IM_REDIS_URL", "").strip() else "local",
    }
