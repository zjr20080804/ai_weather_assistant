"""对话接口：同步问答 + SSE 流式。

没有鉴权、没有限流、没有数据库：会话隔离只靠 ``session_id``，
历史状态全部由 LangGraph 的 Redis checkpointer 负责。
"""
from __future__ import annotations

import asyncio
import json
import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage, HumanMessage

from src import config
from src.api.schemas import ChatRequest, ChatResponse, OutfitCard
from src.weather_graph import (
    CHAT_NODE,
    extract_weather_payload,
    get_llm,
    latest_answer,
    maybe_summarize,
)

logger = logging.getLogger("xiaoqing.chat")

router = APIRouter(tags=["chat"])

CHAT_TIMEOUT = 60


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _run_config(session_id: str) -> dict:
    return {
        "configurable": {"thread_id": f"weather:{session_id}"},
        "recursion_limit": 20,
    }


def _initial_state(question: str) -> dict:
    return {"messages": [HumanMessage(content=question)]}


def _text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    return "" if content is None else str(content)


def _require_api_key() -> None:
    if not config.DEEPSEEK_API_KEY:
        raise HTTPException(status_code=503, detail="服务端未配置 DEEPSEEK_API_KEY")


async def _summarize_quietly(request: Request, run_config: dict) -> None:
    """对话摘要属于锦上添花，任何失败都不应该影响这一轮回答。"""
    try:
        await maybe_summarize(
            request.app.state.graph,
            run_config,
            getattr(request.app.state, "summary_llm", None),
        )
    except Exception:  # noqa: BLE001
        logger.warning("对话摘要更新失败", exc_info=True)


@router.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest, request: Request) -> ChatResponse:
    _require_api_key()
    graph = request.app.state.graph
    run_config = _run_config(req.session_id)

    try:
        result = await asyncio.wait_for(
            graph.ainvoke(_initial_state(req.question), run_config),
            timeout=CHAT_TIMEOUT,
        )
    except asyncio.TimeoutError:
        logger.warning("对话超时 session=%s", req.session_id)
        raise HTTPException(status_code=504, detail="模型响应超时，请稍后重试")
    except Exception:  # noqa: BLE001
        logger.exception("对话失败 session=%s", req.session_id)
        raise HTTPException(status_code=502, detail="天气助手暂时不可用，请稍后再试")

    messages = result.get("messages") or []
    answer = latest_answer(messages) or "抱歉，这次没有组织出回答，请再问一次。"
    _, outfit, data_time = extract_weather_payload(messages)

    await _summarize_quietly(request, run_config)

    return ChatResponse(
        answer=answer,
        card=OutfitCard(**outfit) if outfit else None,
        data_time=data_time,
    )


@router.post("/chat/stream")
async def chat_stream(req: ChatRequest, request: Request):
    _require_api_key()
    graph = request.app.state.graph
    run_config = _run_config(req.session_id)

    async def event_generator():
        emitted = 0
        try:
            async for chunk, meta in graph.astream(
                _initial_state(req.question),
                config=run_config,
                stream_mode="messages",
            ):
                if meta.get("langgraph_node") != CHAT_NODE:
                    continue
                if not isinstance(chunk, AIMessage):
                    continue
                # 工具调用本身不是给用户看的文本
                if getattr(chunk, "tool_call_chunks", None):
                    continue

                text = _text(chunk.content)
                if not text:
                    continue
                if await request.is_disconnected():
                    return

                emitted += 1
                yield _sse({"type": "delta", "content": text})

            # 流结束后从状态里取出这一轮的工具结果，补发穿搭卡
            state = await graph.aget_state(run_config)
            messages = (state.values or {}).get("messages") or []
            _, outfit, data_time = extract_weather_payload(messages)

            if outfit:
                yield _sse(
                    {"type": "card", "card": outfit, "data_time": data_time}
                )

            if emitted == 0:
                fallback = latest_answer(messages) or "抱歉，这次没有组织出回答，请再问一次。"
                yield _sse({"type": "delta", "content": fallback})

            yield _sse({"type": "done"})
            await _summarize_quietly(request, run_config)

        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("流式对话失败 session=%s", req.session_id)
            yield _sse({"type": "error", "message": "生成中断，请重试"})

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
