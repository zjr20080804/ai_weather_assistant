"""集中配置：全部来自环境变量 / .env，不散落在代码里。"""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

root_dir = Path(__file__).resolve().parent.parent
load_dotenv(root_dir / ".env")


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


# ── LLM ──
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")
DEEPSEEK_API_URL = os.getenv("DEEPSEEK_API_URL", "https://api.deepseek.com/v1")
MODEL = os.getenv("MODEL", "deepseek-flash")

# ── Redis：只做会话快照 + 天气缓存，不存业务数据库 ──
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
# LangGraph 的 RedisSaver 以「分钟」为单位；7 天 = 10080 分钟
REDIS_TTL_MINUTES = _env_int("REDIS_TTL_MINUTES", 7 * 24 * 60)

# ── 天气工具 ──
# wttr.in 从容器里访问实测 6~7 秒，3 秒会稳定超时
WEATHER_TIMEOUT = _env_float("WEATHER_TIMEOUT", 12.0)
WEATHER_RETRIES = _env_int("WEATHER_RETRIES", 1)
WEATHER_CACHE_TTL = _env_int("WEATHER_CACHE_TTL", 600)

# ── 对话记忆 ──
# 只把最近 12 条（约 6 轮）原文送进模型，更早的压成摘要
RECENT_WINDOW = _env_int("RECENT_WINDOW", 12)
# 未压缩的消息每积累 12 条，触发一次摘要
SUMMARY_STEP = _env_int("SUMMARY_STEP", 12)

# ── 其它 ──
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
PROMPT_PATH = root_dir / "src" / "prompts" / "xiaoqing.md"
