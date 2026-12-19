"""交易领域微服务独立入口（方案 C-1）。

订单 / 预订 / 支付 / 库存强一致组路由从聚合 app 复用 transaction_router，
独立进程部署。强一致组 6 张表保持同库同事务——本服务不拆事务，
只做到进程隔离与独立扩缩，绝不引入跨服务 Saga。

启动：
    uvicorn services.transaction.main:app --host 0.0.0.0 --port 8003

网关按前缀转发交易域路径到本服务；对外契约（64 paths）由聚合 app 守护。
"""
from __future__ import annotations

import os

# 必须在 import app.main 前设置：独立服务只做 API，不挂载静态前端
os.environ.setdefault("SERVE_FRONTEND", "0")

from fastapi import FastAPI

from app.main import lifespan, transaction_router

app = FastAPI(
    title="民宿交易服务",
    version="0.1.0",
    description="订单 / 预订 / 支付 / 库存的独立微服务（强一致组单事务）",
    lifespan=lifespan,
)

app.include_router(transaction_router)


@app.get("/health")
def health():
    return {"status": "ok", "service": "transaction"}
