# -*- coding: utf-8 -*-
"""Daily 60s morning news plugin for HoshinoBot."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional, Tuple

from hoshino import Service
from hoshino.typing import CQEvent, CQHttpError, HoshinoBot, MessageSegment

from ._fetcher import fetch_60s_news, format_news_text
from ._renderer import render_dailynews_card

sv = Service(
    "dailynews",
    enable_on_default=False,
    bundle="订阅",
    help_="""每日早报（启用后每天 08:00 自动推送，含摸鱼人日历）
[早报 / 每日新闻 / 今日新闻 / 60s / 60秒 / 今日早报 / 摸鱼 / 摸鱼日历] 获取今日早报
[刷新早报] 强制重新拉取并渲染今日早报""".strip(),
)

_cache: Dict[str, Any] = {
    "date": "",
    "data": None,
    "b64": "",
}
_cache_lock: Optional[asyncio.Lock] = None
_cache_lock_loop: Optional[asyncio.AbstractEventLoop] = None


def _get_cache_lock() -> asyncio.Lock:
    global _cache_lock, _cache_lock_loop
    loop = asyncio.get_running_loop()
    if _cache_lock is None or _cache_lock_loop is not loop:
        _cache_lock = asyncio.Lock()
        _cache_lock_loop = loop
    return _cache_lock


_CN_TZ = timezone(timedelta(hours=8))


def _today_key() -> str:
    return datetime.now(_CN_TZ).strftime("%Y-%m-%d")


async def _get_dailynews_payload(force_refresh: bool = False) -> Tuple[Any, bool]:
    """Return (MessageSegment | str, from_cache)."""
    today = _today_key()
    if not force_refresh and _cache["date"] == today and _cache["b64"]:
        return MessageSegment.image(f"base64://{_cache['b64']}"), True

    async with _get_cache_lock():
        today = _today_key()
        if not force_refresh and _cache["date"] == today and _cache["b64"]:
            return MessageSegment.image(f"base64://{_cache['b64']}"), True

        data = await fetch_60s_news()
        try:
            b64 = await render_dailynews_card(data)
            _cache["date"] = today
            _cache["data"] = data
            _cache["b64"] = b64
            return MessageSegment.image(f"base64://{b64}"), False
        except Exception as exc:
            sv.logger.warning("dailynews card render failed, falling back to text: %s", exc)
            return format_news_text(data), False


@sv.scheduled_job("cron", hour="08", minute="00")
async def autonews():
    try:
        msg, _ = await _get_dailynews_payload(force_refresh=True)
        await sv.broadcast(msg, "dailynews")
    except CQHttpError as exc:
        sv.logger.error("dailynews broadcast CQHttpError: %s", exc)
    except Exception as exc:
        sv.logger.error("dailynews scheduled job error: %s", exc)


@sv.on_fullmatch(("早报", "每日新闻", "今日新闻", "60s", "60秒", "今日早报", "摸鱼", "摸鱼日历"))
async def handnews(bot: HoshinoBot, ev: CQEvent):
    try:
        msg, _ = await _get_dailynews_payload(force_refresh=False)
        await bot.send(ev, msg)
    except Exception as exc:
        sv.logger.error("dailynews command error: %s", exc)
        await bot.send(ev, f"获取今日早报失败：{exc}")


@sv.on_fullmatch(("刷新早报", "强制刷新早报"))
async def refresh_news(bot: HoshinoBot, ev: CQEvent):
    try:
        msg, _ = await _get_dailynews_payload(force_refresh=True)
        await bot.send(ev, msg)
    except Exception as exc:
        sv.logger.error("dailynews refresh error: %s", exc)
        await bot.send(ev, f"刷新今日早报失败：{exc}")
