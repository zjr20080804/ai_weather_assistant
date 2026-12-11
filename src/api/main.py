"""FastAPI 入口：只做三件事——建连接、建图、挂路由。

没有鉴权、限流、数据库迁移、结构化日志。
"""
from __future__ import annotations

import logging
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from langgraph.checkpoint.redis import AsyncRedisSaver
from redis import asyncio as aioredis

from src import config
from src.api.routers import chat
from src.tools import create_http_client, create_weather_tool
from src.weather_graph import build_weather_graph, get_llm

logging.basicConfig(
    level=getattr(logging, config.LOG_LEVEL, logging.INFO),
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("xiaoqing")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("启动：连接 Redis（%s）并构建天气图", config.REDIS_URL)

    async with AsyncExitStack() as stack:
        redis_client = aioredis.from_url(config.REDIS_URL, decode_responses=True)
        stack.push_async_callback(redis_client.aclose)

        # RedisSaver 需要 Redis Stack（RedisJSON + RediSearch），TTL 单位是分钟
        memory = await stack.enter_async_context(
            AsyncRedisSaver.from_conn_string(
                config.REDIS_URL,
                ttl={"default_ttl": config.REDIS_TTL_MINUTES, "refresh_on_read": True},
            )
        )

        http_client = await stack.enter_async_context(create_http_client())
        weather_tool = create_weather_tool(http_client, redis_client)

        app.state.graph = build_weather_graph(weather_tool, checkpointer=memory)
        app.state.summary_llm = get_llm()
        app.state.redis = redis_client

        logger.info("就绪：/chat 与 /chat/stream 可用")
        yield

    logger.info("已释放 Redis / HTTP 连接")


app = FastAPI(
    title="小晴 · 天气对话助手",
    description="一个能记住对话、查天气并给出穿衣建议的轻量助手",
    version="0.1.0",
    lifespan=lifespan,
)

# 本地 H5 / 小程序调试方便；生产可收窄
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(chat.router)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("未处理异常 %s %s", request.method, request.url.path)
    return JSONResponse(
        status_code=500,
        content={"error": "服务器内部错误，请稍后再试"},
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("src.api.main:app", host="127.0.0.1", port=8000, reload=True)
