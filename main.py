"""
代理池 API 服务
返回美国有效代理，供 codex-console 动态代理使用

GET /random   - 返回一个随机美国代理 {"proxy": "IP:PORT"}
GET /status   - 查看池状态
POST /refresh - 手动刷新
GET /health   - 健康检查
"""

import logging
import sys
from pathlib import Path

project_root = Path(__file__).parent
sys.path.insert(0, str(project_root))

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from proxy_pool import get_pool, ProxyItem

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

app = FastAPI(
    title="美国代理池 API",
    description="返回美国有效代理 IP:PORT",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class RandomProxyResponse(BaseModel):
    success: bool
    proxy: str          # IP:PORT
    latency_ms: int
    pool_size: int


class PoolStatusResponse(BaseModel):
    success: bool
    pool_size: int
    proxies: list[str]


class RefreshResponse(BaseModel):
    success: bool
    message: str
    pool_size: int


class HealthResponse(BaseModel):
    status: str
    pool_size: int


class ProxyFeedback(BaseModel):
    proxy: str
    success: bool


class FeedbackResponse(BaseModel):
    success: bool
    message: str


@app.on_event("startup")
async def startup():
    pool = get_pool()
    logger.info(f"代理池已启动，当前池大小: {pool.get_size()}")


@app.get("/random", response_model=RandomProxyResponse)
async def random_proxy():
    """随机返回一个美国代理，格式 IP:PORT"""
    pool = get_pool()
    item = pool.get_random()
    if not item:
        raise HTTPException(status_code=503, detail="当前没有可用代理，请稍后重试")
    return RandomProxyResponse(
        success=True,
        proxy=item.address,
        latency_ms=item.ms,
        pool_size=pool.get_size(),
    )


@app.get("/status", response_model=PoolStatusResponse)
async def status():
    """查看代理池状态"""
    pool = get_pool()
    proxies = [p.address for p in pool._pool] if pool._pool else []
    return PoolStatusResponse(
        success=True,
        pool_size=pool.get_size(),
        proxies=proxies,
    )


@app.post("/refresh", response_model=RefreshResponse)
async def refresh():
    """手动刷新代理池"""
    pool = get_pool()
    pool.force_refresh()
    return RefreshResponse(
        success=True,
        message="刷新任务已触发",
        pool_size=pool.get_size(),
    )


@app.get("/health", response_model=HealthResponse)
async def health():
    """健康检查"""
    pool = get_pool()
    return HealthResponse(
        status="ok",
        pool_size=pool.get_size(),
    )


@app.post("/feedback", response_model=FeedbackResponse)
async def feedback(f: ProxyFeedback):
    """接收注册结果反馈，更新代理权重"""
    pool = get_pool()
    pool.record_feedback(f.proxy, f.success)
    return FeedbackResponse(success=True, message="反馈已记录")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8001, log_level="info")
