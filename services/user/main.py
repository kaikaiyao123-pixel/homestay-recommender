"""用户领域微服务独立入口（方案 C-2）。

注册 / 登录 / 身份 / 设备 / 反馈 / 用户管理 / 设置 / 审计路由从聚合 app
复用 user_router，独立进程部署。共享 JWT HS256 密钥，各服务本地验签，无中心
auth 往返。

启动：
    uvicorn services.user.main:app --host 0.0.0.0 --port 8005
"""
from __future__ import annotations

import os

os.environ.setdefault("SERVE_FRONTEND", "0")

from fastapi import FastAPI

from app.main import lifespan, user_router

app = FastAPI(
    title="民宿用户服务",
    version="0.1.0",
    description="注册 / 登录 / 身份 / 设备 / 反馈的独立微服务",
    lifespan=lifespan,
)

app.include_router(user_router)


@app.get("/health")
def health():
    return {"status": "ok", "service": "user"}
