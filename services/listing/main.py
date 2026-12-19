"""房源领域微服务独立入口（方案 C-2）。

房源 / 图片 / 地图 / 覆盖层路由从聚合 app 复用 listing_router，独立进程部署。
库存表 room_inventory 归属 transaction-svc（强一致组），listing-svc 只读共享库，
不持有库存写权限——日历/可售查询仍走进程内共享数据层，语义不变。

启动：
    uvicorn services.listing.main:app --host 0.0.0.0 --port 8004
"""
from __future__ import annotations

import os

os.environ.setdefault("SERVE_FRONTEND", "0")

from fastapi import FastAPI

from app.main import lifespan, listing_router

app = FastAPI(
    title="民宿房源服务",
    version="0.1.0",
    description="房源 / 图片 / 地图 / 覆盖层的独立微服务",
    lifespan=lifespan,
)

app.include_router(listing_router)


@app.get("/health")
def health():
    return {"status": "ok", "service": "listing"}
