"""穿搭规则引擎：把天气字段翻译成可执行的穿衣建议。

设计原则（课程设计报告 2.4）：模型只负责理解问题和组织语言，
体感温度分档、紫外线、降水、风力这些关键判断全部放在这里，
保证结果可测试、可解释，不随模型自由发挥。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Band:
    name: str
    max_feels_like: float
    upper: str
    lower: str
    accessories: tuple[str, ...]
    note: str


# 按体感温度从冷到热排列，boundary 用「<=」比较
BANDS: tuple[Band, ...] = (
    Band(
        "极寒", 0,
        "羽绒服或厚棉服，内搭加绒毛衣",
        "加绒长裤或保暖秋裤",
        ("毛线帽", "围巾", "手套"),
        "尽量缩短户外停留时间",
    ),
    Band(
        "寒冷", 10,
        "羽绒服、呢大衣或厚夹克，内搭毛衣",
        "加绒长裤或厚牛仔裤",
        ("围巾",),
        "早晚风大，注意脖子和脚踝保暖",
    ),
    Band(
        "微凉", 18,
        "夹克、风衣或薄羽绒，内搭长袖",
        "长裤",
        (),
        "适合叠穿，中午热了可以脱一层",
    ),
    Band(
        "舒适", 24,
        "长袖T恤、薄衬衫或薄针织",
        "长裤或牛仔裤",
        (),
        "体感最舒服，留意早晚温差",
    ),
    Band(
        "温热", 30,
        "短袖T恤或薄衬衫",
        "薄长裤或长裙",
        ("太阳镜",),
        "出汗较多，记得补水",
    ),
    Band(
        "炎热", 999,
        "短袖、背心或速干衣",
        "短裤或薄裙",
        ("遮阳帽", "太阳镜"),
        "避开正午时段户外活动",
    ),
)


def band_for(feels_like_c: float) -> Band:
    """按体感温度返回分档；边界值归入更冷的一档（如 0℃ 算极寒）。"""
    for band in BANDS:
        if feels_like_c <= band.max_feels_like:
            return band
    return BANDS[-1]


def _append_unique(items: list[str], value: str) -> None:
    if value not in items:
        items.append(value)


def _dedupe(items: list[str]) -> list[str]:
    result: list[str] = []
    for item in items:
        if item and item not in result:
            result.append(item)
    return result


def render_outfit(weather: dict) -> dict:
    """输入归一化后的天气，输出结构化穿搭卡。

    只读取需要的字段，缺字段时用安全默认值，保证不会因为上游少一个
    字段就抛异常。
    """
    feels = float(weather.get("feels_like_c") or 0)
    temp = float(weather.get("temp_c") or feels)
    humidity = float(weather.get("humidity") or 0)
    wind = float(weather.get("wind_scale") or 0)
    rain = float(weather.get("rain_chance") or 0)
    uv = float(weather.get("uv_index") or 0)
    condition = str(weather.get("condition") or "")

    band = band_for(feels)
    accessories = list(band.accessories)
    carry: list[str] = []
    tips: list[str] = [band.note]

    if rain >= 40:
        _append_unique(carry, "折叠伞")
        tips.append("降水概率偏高，出门前再看一眼实时雷达")
    if rain >= 70:
        tips.append("雨势可能较大，建议穿防滑鞋")

    if uv >= 6:
        _append_unique(carry, "防晒霜")
        _append_unique(accessories, "遮阳帽")
        tips.append("紫外线较强，尽量走阴凉处")
    if uv >= 8:
        tips.append("紫外线很强，每两小时补涂一次防晒")

    if wind >= 5:
        tips.append("风力较大，外套选防风款")
    if wind >= 7:
        tips.append("大风天别打伞，优先穿连帽外套")

    if humidity >= 80 and feels >= 26:
        tips.append("闷热潮湿，选透气速干面料")

    if any(word in condition for word in ("雨", "雪", "雷")):
        # 已经因为降水概率带了伞，就不再重复一个「雨具」
        if "折叠伞" not in carry:
            _append_unique(carry, "雨具")

    temp_max = weather.get("temp_max_c")
    temp_min = weather.get("temp_min_c")
    if temp_max is not None and temp_min is not None:
        try:
            diff = float(temp_max) - float(temp_min)
        except (TypeError, ValueError):
            diff = 0
        if diff >= 8:
            tips.append(f"早晚温差约 {diff:.0f}℃，带一件薄外套")

    if feels <= 0:
        tips.append("路面可能结冰，注意防滑")

    upper_short = band.upper.split("，")[0].split("或")[0]
    lower_short = band.lower.split("，")[0].split("或")[0]
    summary = f"体感{feels:.0f}℃，{upper_short}配{lower_short}"
    if "折叠伞" in carry or "雨具" in carry:
        summary += "，记得带伞"
    elif uv >= 6:
        summary += "，注意防晒"
    summary = summary[:60]

    basis_bits = [f"体感{feels:.0f}℃", f"气温{temp:.0f}℃"]
    if rain:
        basis_bits.append(f"降水{rain:.0f}%")
    if uv:
        basis_bits.append(f"紫外线{uv:.0f}级")
    if wind:
        basis_bits.append(f"风力{wind:.0f}级")
    if humidity:
        basis_bits.append(f"湿度{humidity:.0f}%")

    return {
        "band": band.name,
        "summary": summary,
        "upper": band.upper,
        "lower": band.lower,
        "accessories": _dedupe(accessories),
        "carry": _dedupe(carry),
        "tips": _dedupe(tips),
        "basis": "，".join(basis_bits),
    }


if __name__ == "__main__":  # 手动快速查看效果
    import json

    sample = {
        "condition": "多云",
        "temp_c": 26,
        "feels_like_c": 28,
        "humidity": 72,
        "wind_scale": 3,
        "rain_chance": 45,
        "uv_index": 7,
        "temp_max_c": 30,
        "temp_min_c": 21,
    }
    print(json.dumps(render_outfit(sample), ensure_ascii=False, indent=2))
