# -*- coding: utf-8 -*-
"""HoshinoBot weather forecast card plugin powered by Open-Meteo."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from hoshino import Service
from hoshino.typing import CQEvent, MessageSegment

from .renderer import render_weather_card
from .weather_api import fetch_weather

sv = Service(
    "weather",
    enable_on_default=True,
    bundle="通用",
    help_="天气预报卡片：\n天气 <城市>\n查天气 <城市>\n<城市>天气",
)

WEATHER_PATTERN = re.compile(r"^(?:查?天气\s+(.{1,20})|(.{2,10})天气)$")

_FALSE_POSITIVE_WORDS = (
    "今天",
    "明天",
    "昨天",
    "什么",
    "怎么",
    "真",
    "好",
    "坏",
    "热",
    "冷",
    "这",
    "那",
    "的",
    "啊",
    "吗",
    "呢",
)


def _is_false_positive(city: str) -> bool:
    return any(word in city for word in _FALSE_POSITIVE_WORDS)


@sv.on_rex(WEATHER_PATTERN)
async def handle_weather(bot, ev: CQEvent):
    plain = ev.message.extract_plain_text().strip()
    match = WEATHER_PATTERN.match(plain) or ev.get("match")
    if not match:
        return

    city = (match.group(1) or match.group(2) or "").strip()
    if not city or _is_false_positive(city):
        return

    try:
        report = await fetch_weather(city)
    except Exception as exc:
        sv.logger.exception("Weather lookup failed for %s: %s", city, exc)
        await bot.send(ev, f"查询「{city}」天气失败，请稍后再试~")
        return

    if report is None:
        await bot.send(ev, f"未找到城市「{city}」的天气信息，请检查城市名称~")
        return

    card_path: Optional[Path] = None
    try:
        card_path = await render_weather_card(report)
        await bot.send(ev, MessageSegment.image(f"file:///{card_path.resolve()}"))
    except Exception as exc:
        sv.logger.exception("Weather card render/send failed for %s: %s", city, exc)
        await bot.send(ev, f"生成「{report.city}」天气卡片失败，请稍后再试~")
    finally:
        if card_path is not None:
            card_path.unlink(missing_ok=True)
