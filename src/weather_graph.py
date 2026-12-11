"""天气对话图：一个只有单个工具的 ReAct 循环。

结构参考 demo 的 rag_graph，但去掉了检索、重排、Map-Reduce，
只保留：

    START → chat_node → (tools_condition) → tools → chat_node → END

记忆由 LangGraph 的 Redis checkpointer 负责；这里额外做一层
「滑动窗口 + 滚动摘要」，避免长对话把 prompt 撑爆。
"""
from __future__ import annotations

import json
import logging
from typing import Annotated, TypedDict

from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode, tools_condition

from src import config

logger = logging.getLogger("xiaoqing.graph")

CHAT_NODE = "chat_node"

_FALLBACK_PROMPT = "你是小晴，一个先给结论、再给理由的天气生活助手。只用工具返回的数据回答。"


class WeatherState(TypedDict):
    """图状态。

    messages  ：完整对话（由 checkpointer 持久化）
    summary   ：早期对话的滚动摘要
    summary_upto：已经被压缩进摘要的消息条数，避免重复摘要
    """

    messages: Annotated[list[AnyMessage], add_messages]
    summary: str
    summary_upto: int


def load_system_prompt() -> str:
    try:
        return config.PROMPT_PATH.read_text(encoding="utf-8").strip()
    except OSError:
        logger.warning("提示词文件不存在：%s，使用兜底提示词", config.PROMPT_PATH)
        return _FALLBACK_PROMPT


def get_llm(streaming: bool = False, temperature: float = 0.3) -> ChatOpenAI:
    kwargs = {
        "model": config.MODEL,
        "api_key": config.DEEPSEEK_API_KEY,
        "base_url": config.DEEPSEEK_API_URL,
        "temperature": temperature,
        "streaming": streaming,
        "timeout": 30,
        "max_retries": 2,
    }
    # DeepSeek 的思考模式会增加首 token 延迟，天气场景不需要
    if "deepseek" in config.MODEL.lower():
        kwargs["extra_body"] = {"thinking": {"type": "disabled"}}
    return ChatOpenAI(**kwargs)


def _content_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text"
        )
    return "" if content is None else str(content)


def build_weather_graph(weather_tool, checkpointer=None):
    """编译天气对话图。``weather_tool`` 必须是 create_weather_tool 的产物。"""
    system_prompt = load_system_prompt()
    tools = [weather_tool]
    tool_node = ToolNode(tools)

    chat_llm = get_llm(streaming=True)
    chat_llm_with_tools = chat_llm.bind_tools(tools)

    async def chat_node(state: WeatherState):
        messages = state.get("messages") or []
        summary = (state.get("summary") or "").strip()
        system = (
            system_prompt
            if not summary
            else f"{system_prompt}\n\n## 之前对话的摘要\n{summary}"
        )
        # 只把最近若干条原文送进模型，更早的内容已经在 summary 里
        recent = messages[-config.RECENT_WINDOW :]
        response = await chat_llm_with_tools.ainvoke(
            [SystemMessage(content=system), *recent]
        )
        return {"messages": [response]}

    builder = StateGraph(WeatherState)
    builder.add_node(CHAT_NODE, chat_node)
    builder.add_node("tools", tool_node)

    builder.add_edge(START, CHAT_NODE)
    builder.add_conditional_edges(
        CHAT_NODE,
        tools_condition,
        {"tools": "tools", END: END},
    )
    builder.add_edge("tools", CHAT_NODE)

    return builder.compile(checkpointer=checkpointer)


def extract_weather_payload(messages: list[AnyMessage]):
    """从最后一条 ToolMessage 里取出 (weather, outfit, data_time)。

    工具返回的是 JSON 字符串，这里只做反序列化，不重新计算，
    保证「接口返回的卡片」和「模型看到的卡片」是同一份。
    """
    for message in reversed(messages):
        # 只认本轮的工具结果：遇到最后一条用户消息就停，
        # 否则工具查询失败时会把上一轮的旧穿搭卡当成本轮结果
        if isinstance(message, HumanMessage):
            break
        if not isinstance(message, ToolMessage):
            continue
        content = _content_text(message.content)
        try:
            data = json.loads(content)
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict) and "outfit" in data:
            weather = data.get("weather") or {}
            return weather, data.get("outfit"), weather.get("data_time")
    return None, None, None


def latest_answer(messages: list[AnyMessage]) -> str:
    for message in reversed(messages):
        if isinstance(message, AIMessage) and not getattr(message, "tool_calls", None):
            text = _content_text(message.content).strip()
            if text:
                return text
    return ""


async def maybe_summarize(graph, run_config: dict, llm: ChatOpenAI | None) -> bool:
    """消息积压到阈值后，把窗口外的旧对话压成一段摘要。

    只在确实需要时调用一次 LLM；失败只记日志，不影响用户这一轮的回答。
    """
    if llm is None:
        return False

    state = await graph.aget_state(run_config)
    values = state.values or {}
    messages = values.get("messages") or []
    upto = int(values.get("summary_upto") or 0)

    if len(messages) - upto <= config.RECENT_WINDOW + config.SUMMARY_STEP:
        return False

    cutoff = len(messages) - config.RECENT_WINDOW
    older = messages[upto:cutoff]
    lines: list[str] = []
    for message in older:
        text = _content_text(message.content).strip()
        if not text:
            continue
        if isinstance(message, HumanMessage):
            lines.append(f"用户：{text}")
        elif isinstance(message, AIMessage):
            lines.append(f"小晴：{text}")
    if not lines:
        return False

    previous = (values.get("summary") or "").strip()
    body = "\n".join(lines)[:6000]
    instruction = (
        "你是对话压缩器。把下面的天气对话压缩成不超过 120 字的中文摘要，"
        "必须保留：用户提到的城市、日期、时段、穿衣偏好，以及已经给出的结论。"
        "只输出摘要，不要解释，不要编造新信息。"
    )
    user_content = f"已有摘要：{previous or '（无）'}\n\n新增对话：\n{body}"

    try:
        response = await llm.ainvoke(
            [SystemMessage(content=instruction), HumanMessage(content=user_content)]
        )
    except Exception:  # noqa: BLE001
        logger.warning("对话摘要失败，跳过本轮压缩", exc_info=True)
        return False

    summary = _content_text(response.content).strip()
    if not summary:
        return False

    await graph.aupdate_state(
        run_config,
        {"summary": summary[:500], "summary_upto": cutoff},
    )
    logger.info("对话摘要已更新：upto=%s summary_len=%s", cutoff, len(summary))
    return True
