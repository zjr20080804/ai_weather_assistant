"""天气工具：整个应用唯一的取数入口。

对外只暴露一个 LangChain 工具 ``get_weather(city, date, period)``：

1. 城市解析：中文别名 → wttr.in 能识别的查询名（带地点后缀回退）
2. 调 wttr.in 的 ``format=j1``（实况 + 未来 3 天分时）
3. 字段归一化：只保留回答需要的少量字段，原始数据不塞给模型
4. 调 ``rules.render_outfit`` 生成穿搭卡
5. 结果按「城市 + 日期 + 时段」缓存 10 分钟

失败时不抛堆栈，而是返回带 ``error`` / ``hint`` 的 JSON，
让模型可以自然地兜底追问，而不是把异常暴露给用户。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import date, datetime, timedelta
from urllib.parse import quote

import httpx
from langchain_core.tools import tool

from src import config
from src.rules import render_outfit

logger = logging.getLogger("xiaoqing.weather")

WEATHER_URL = "https://wttr.in/{city}"

# 常用中文城市 → wttr.in 查询名。没命中的会把原文透传，由 wttr.in 自己解析。
CITY_ALIASES: dict[str, str] = {
    "北京": "Beijing",
    "上海": "Shanghai",
    "广州": "Guangzhou",
    "深圳": "Shenzhen",
    "杭州": "Hangzhou",
    "南京": "Nanjing",
    "苏州": "Suzhou",
    "无锡": "Wuxi",
    "常州": "Changzhou",
    "宁波": "Ningbo",
    "温州": "Wenzhou",
    "合肥": "Hefei",
    "福州": "Fuzhou",
    "厦门": "Xiamen",
    "泉州": "Quanzhou",
    "南昌": "Nanchang",
    "济南": "Jinan",
    "青岛": "Qingdao",
    "郑州": "Zhengzhou",
    "武汉": "Wuhan",
    "长沙": "Changsha",
    "成都": "Chengdu",
    "重庆": "Chongqing",
    "昆明": "Kunming",
    "贵阳": "Guiyang",
    "南宁": "Nanning",
    "海口": "Haikou",
    "三亚": "Sanya",
    "西安": "Xi'an",
    "兰州": "Lanzhou",
    "太原": "Taiyuan",
    "石家庄": "Shijiazhuang",
    "天津": "Tianjin",
    "沈阳": "Shenyang",
    "大连": "Dalian",
    "长春": "Changchun",
    "哈尔滨": "Harbin",
    "呼和浩特": "Hohhot",
    "乌鲁木齐": "Urumqi",
    "拉萨": "Lhasa",
    "西宁": "Xining",
    "银川": "Yinchuan",
    "珠海": "Zhuhai",
    "东莞": "Dongguan",
    "佛山": "Foshan",
    "中山": "Zhongshan",
    "惠州": "Huizhou",
    "汕头": "Shantou",
    "香港": "Hong Kong",
    "澳门": "Macau",
    "台北": "Taipei",
}

# 地点后缀：模型可能把「深圳湾」「南山公园」整段传进来
_PLACE_SUFFIXES = (
    "湾", "公园", "广场", "机场", "火车站", "高铁站", "大学",
    "校区", "小镇", "海滩", "海边", "景区", "步行街",
)

_PERIODS = {
    "上午": "上午", "早上": "上午", "早晨": "上午", "morning": "上午",
    "下午": "下午", "中午": "下午", "afternoon": "下午",
    "晚上": "晚上", "晚间": "晚上", "夜里": "晚上", "evening": "晚上", "night": "晚上",
    "全天": "全天", "all": "全天", "day": "全天", "today": "全天",
}

_PERIOD_TIMES = {
    "上午": {"600", "900"},
    "下午": {"1200", "1500"},
    "晚上": {"1800", "2100"},
}

# wttr.in / WWO 天气代码 → 中文描述。
# 实测 lang=zh 时 lang_zh 仍然是英文，所以不能依赖它的翻译。
WEATHER_CODE_ZH: dict[str, str] = {
    "113": "晴",
    "116": "多云",
    "119": "阴",
    "122": "阴天",
    "143": "薄雾",
    "176": "局部有雨",
    "179": "局部有雪",
    "182": "局部雨夹雪",
    "185": "局部冻毛毛雨",
    "200": "雷阵雨",
    "227": "风吹雪",
    "230": "暴风雪",
    "248": "雾",
    "260": "冻雾",
    "263": "局部小毛毛雨",
    "266": "小毛毛雨",
    "281": "冻毛毛雨",
    "284": "强冻毛毛雨",
    "293": "局部小雨",
    "296": "小雨",
    "299": "间歇中雨",
    "302": "中雨",
    "305": "间歇大雨",
    "308": "大雨",
    "311": "小冻雨",
    "314": "中到大冻雨",
    "317": "小雨夹雪",
    "320": "中到大雨夹雪",
    "323": "局部小雪",
    "326": "小雪",
    "329": "局部中雪",
    "332": "中雪",
    "335": "局部大雪",
    "338": "大雪",
    "350": "冰粒",
    "353": "小阵雨",
    "356": "中到大阵雨",
    "359": "暴雨",
    "362": "小阵雨夹雪",
    "365": "中到大阵雨夹雪",
    "368": "小阵雪",
    "371": "中到大阵雪",
    "374": "小冰粒阵",
    "377": "中到大冰粒阵",
    "386": "局部雷雨",
    "389": "中到大雷雨",
    "392": "局部雷雪",
    "395": "中到大雷雪",
}


def _is_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


def _today() -> date:
    return datetime.now().date()


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M")


def resolve_city(raw: str) -> tuple[str, str]:
    """返回 ``(查询名, 展示名)``。

    展示名保留用户原话（中文更友好）；查询名优先用别名表，
    没命中就把去掉「市」之后的名字透传给 wttr.in。
    """
    name = (raw or "").strip().strip("，。,.!?？、 ")
    for prefix in ("去", "在", "到"):
        if name.startswith(prefix) and len(name) > 1:
            name = name[1:]
    if not name:
        return "", ""

    display = name
    key = name[:-1] if name.endswith("市") else name

    if key in CITY_ALIASES:
        return CITY_ALIASES[key], display

    for suffix in _PLACE_SUFFIXES:
        if key.endswith(suffix) and len(key) > len(suffix):
            base = key[: -len(suffix)]
            if base in CITY_ALIASES:
                return CITY_ALIASES[base], display
            key = base
            break

    return key, display


def _num(value, default: float = 0.0) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return default


def _wind_scale(kmph: float) -> int:
    """km/h → 蒲福风级（只取整数级）。"""
    thresholds = (1, 6, 12, 20, 29, 39, 50, 62, 75, 89, 103, 118)
    for scale, limit in enumerate(thresholds):
        if kmph < limit:
            return scale
    return 12


def _desc(item: dict) -> str:
    """天气描述：优先用天气代码映射中文，再退回原始文本。"""
    code = str(item.get("weatherCode") or "").strip()
    if code in WEATHER_CODE_ZH:
        return WEATHER_CODE_ZH[code]

    values = item.get("weatherDesc") or []
    if values and isinstance(values[0], dict):
        return str(values[0].get("value") or "")
    return ""


def _canonical_period(period: str) -> str:
    key = (period or "全天").strip().lower()
    return _PERIODS.get(key, "全天")


def _target_date(text: str) -> tuple[date, str]:
    raw = (text or "").strip().lower()
    today = _today()
    if raw in ("", "today", "今天", "今日", "现在", "now"):
        return today, "今天"
    if raw in ("tomorrow", "明天", "明日"):
        return today + timedelta(days=1), "明天"
    if raw in ("后天", "day after tomorrow"):
        return today + timedelta(days=2), "后天"
    try:
        return date.fromisoformat(raw), raw
    except ValueError:
        raise ValueError(f"不认识的日期：{text}")


def _pick_day(days: list[dict], target: date) -> dict:
    for day in days:
        if str(day.get("date")) == target.isoformat():
            return day
    offset = (target - _today()).days
    if 0 <= offset < len(days):
        return days[offset]
    raise ValueError(f"天气数据只覆盖未来 {len(days)} 天，查不到 {target.isoformat()}")


def _aggregate(day: dict, period: str, current: dict) -> dict:
    hourly = day.get("hourly") or []
    times = _PERIOD_TIMES.get(period)
    slots = [h for h in hourly if str(h.get("time")) in times] if times else []
    if not slots:
        slots = hourly

    if slots:
        temps = [_num(h.get("tempC")) for h in slots]
        feels = [_num(h.get("FeelsLikeC")) for h in slots]
        humidity = [_num(h.get("humidity")) for h in slots]
        winds = [_num(h.get("windspeedKmph")) for h in slots]
        rains = [_num(h.get("chanceofrain")) for h in slots]
        uvs = [_num(h.get("uvIndex")) for h in slots]
        desc = _desc(slots[len(slots) // 2])
    else:
        temps = feels = humidity = [0.0]
        winds = rains = uvs = [0.0]
        desc = _desc(current)

    if not desc:
        desc = _desc(current)

    temp_max = _num(day.get("maxtempC"), max(temps))
    temp_min = _num(day.get("mintempC"), min(temps))

    result = {
        "condition": desc or "未知",
        "temp_c": round(sum(temps) / len(temps), 1),
        "feels_like_c": round(sum(feels) / len(feels), 1),
        "humidity": round(sum(humidity) / len(humidity)),
        "wind_scale": _wind_scale(sum(winds) / len(winds)),
        "rain_chance": round(max(rains)),
        "uv_index": round(max(uvs)),
        "temp_max_c": round(temp_max, 1),
        "temp_min_c": round(temp_min, 1),
    }

    # 实况数据比预报的「当前时段」更准：用户问今天/现在时优先用实况
    if current and period == "全天":
        result["condition"] = _desc(current) or result["condition"]
        result["temp_c"] = round(_num(current.get("temp_C"), result["temp_c"]), 1)
        result["feels_like_c"] = round(
            _num(current.get("FeelsLikeC"), result["feels_like_c"]), 1
        )
        result["humidity"] = round(_num(current.get("humidity"), result["humidity"]))
        result["uv_index"] = round(_num(current.get("uvIndex"), result["uv_index"]))
        result["observed_at"] = current.get("observation_time") or ""

    return result


async def _fetch(client: httpx.AsyncClient, query: str) -> dict:
    url = WEATHER_URL.format(city=quote(query))
    last_error: Exception | None = None

    for attempt in range(config.WEATHER_RETRIES + 1):
        try:
            # lang=zh 实测翻译仍是英文，中文描述已由 weatherCode 映射，去掉可少传一点数据
            response = await client.get(url, params={"format": "j1"})
            response.raise_for_status()
            data = response.json()
            if not data.get("weather"):
                raise ValueError("天气数据为空")
            return data
        except Exception as exc:  # noqa: BLE001 - 这里就是要兜住所有取数异常
            last_error = exc
            if attempt < config.WEATHER_RETRIES:
                await asyncio.sleep(0.4)

    if last_error is None:
        raise RuntimeError("未知错误")
    # httpx 的超时异常 str() 是空字符串，必须把类型带出来，否则日志只有 err=
    raise RuntimeError(f"{type(last_error).__name__}: {last_error}")


def _error(message: str, hint: str) -> str:
    return json.dumps({"error": message, "hint": hint}, ensure_ascii=False)


def create_http_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        # connect 也必须给足：wttr.in 从容器里建连偶尔就要 7 秒，
        # 只放大 read timeout 会得到 ConnectTimeout
        timeout=httpx.Timeout(
            config.WEATHER_TIMEOUT, connect=config.WEATHER_TIMEOUT
        ),
        follow_redirects=True,
        limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
    )


def create_weather_tool(client: httpx.AsyncClient, redis_client=None):
    """构建唯一的 LangChain 工具。``redis_client`` 只用于 10 分钟天气缓存。"""

    @tool
    async def get_weather(city: str, date: str = "today", period: str = "全天") -> str:
        """查询指定城市、日期和时段的天气，并返回穿搭建议。

        参数：
        - city：中文城市名，只传城市，不要带「湾/公园/机场/校区」等地点后缀。
        - date：today / tomorrow / 后天，或 YYYY-MM-DD；用户没提就传 today。
        - period：全天 / 上午 / 下午 / 晚上；用户说晚上就传「晚上」。

        返回 JSON 字符串，包含 weather（归一化天气）和 outfit（穿搭卡）。
        查不到时返回 {"error": ..., "hint": ...}，请据此向用户说明并追问。
        """
        query, display = resolve_city(city)
        if not query:
            return _error("缺少城市", "先问用户「你在哪个城市？」，不要默认定位")

        try:
            target, date_label = _target_date(date)
            period = _canonical_period(period)
        except ValueError as exc:
            return _error(str(exc), "只支持今天、明天、后天，或 YYYY-MM-DD")

        cache_key = f"weather:{query}:{target.isoformat()}:{period}"
        if redis_client is not None:
            try:
                cached = await redis_client.get(cache_key)
                if cached:
                    return cached if isinstance(cached, str) else cached.decode("utf-8")
            except Exception:  # noqa: BLE001 - 缓存失败不能影响主流程
                logger.warning("天气缓存读取失败", exc_info=True)

        try:
            raw = await _fetch(client, query)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "天气查询失败 city=%s type=%s err=%r",
                query,
                type(exc).__name__,
                exc,
            )
            return _error(
                f"暂时查不到{display}的天气",
                "告诉用户稍后再试，或确认城市名；不要编造温度",
            )

        try:
            day = _pick_day(raw.get("weather") or [], target)
            current = (raw.get("current_condition") or [{}])[0]
            weather = _aggregate(day, period, current)
        except Exception as exc:  # noqa: BLE001
            logger.warning("天气数据解析失败 city=%s err=%s", query, exc)
            return _error("天气数据解析失败", "请用户换一个城市，或稍后再试")

        area = (raw.get("nearest_area") or [{}])[0]

        def _area_name() -> str:
            values = area.get("areaName") or []
            if values and isinstance(values[0], dict):
                return str(values[0].get("value") or "")
            return ""

        weather.update(
            {
                "city": display if _is_cjk(display) else (_area_name() or display),
                "query_city": query,
                "date": target.isoformat(),
                "date_label": date_label,
                "period": period,
                "source": "wttr.in",
                "data_time": _now_text(),
            }
        )

        outfit = render_outfit(weather)
        payload = json.dumps(
            {"weather": weather, "outfit": outfit}, ensure_ascii=False
        )

        if redis_client is not None:
            try:
                await redis_client.setex(cache_key, config.WEATHER_CACHE_TTL, payload)
            except Exception:  # noqa: BLE001
                logger.warning("天气缓存写入失败", exc_info=True)

        return payload

    return get_weather
