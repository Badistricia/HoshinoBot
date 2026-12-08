# -*- coding: utf-8 -*-
"""Daily 60s morning news plugin for HoshinoBot."""
from __future__ import annotations

import asyncio
import time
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
    help_="""每日早报（启用后每天 08:30 自动推送，含摸鱼人日历）
[早报 / 每日新闻 / 今日新闻 / 60s / 60秒 / 今日早报 / 摸鱼 / 摸鱼日历] 获取今日早报
[刷新早报] 强制重新拉取并渲染今日早报""".strip(),
)

STALE_CACHE_TTL_SEC = 300.0  # 上游尚未更新当日新闻时，仅短缓存 5 分钟

_cache: Dict[str, Any] = {
    "news_date": "",
    "fetched_ts": 0.0,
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


def _is_cache_usable(today: str) -> bool:
    if not _cache["b64"]:
        return False
    # 实际新闻日期等于今天：全天有效
    if _cache["news_date"] == today:
        return True
    # 上游暂未出今日稿件时，仅短缓存 5 分钟防高频重复渲染
    return (time.monotonic() - float(_cache["fetched_ts"])) < STALE_CACHE_TTL_SEC


async def _get_dailynews_payload(force_refresh: bool = False) -> Tuple[Any, bool, str]:
    """Return (MessageSegment | str, from_cache, news_date)."""
    today = _today_key()
    if not force_refresh and _is_cache_usable(today):
        return MessageSegment.image(f"base64://{_cache['b64']}"), True, str(_cache["news_date"])

    async with _get_cache_lock():
        today = _today_key()
        if not force_refresh and _is_cache_usable(today):
            return MessageSegment.image(f"base64://{_cache['b64']}"), True, str(_cache["news_date"])

        data = await fetch_60s_news()
        news_date = str(data.get("date") or "").strip()
        try:
            b64 = await render_dailynews_card(data)
            _cache["news_date"] = news_date
            _cache["fetched_ts"] = time.monotonic()
            _cache["data"] = data
            _cache["b64"] = b64
            return MessageSegment.image(f"base64://{b64}"), False, news_date
        except Exception as exc:
            sv.logger.warning("dailynews card render failed, falling back to text: %s", exc)
            return format_news_text(data), False, news_date


@sv.scheduled_job("cron", hour="08", minute="30")
async def autonews():
    try:
        today = _today_key()
        msg = None
        for attempt in range(3):
            msg, _, news_date = await _get_dailynews_payload(force_refresh=True)
            if news_date == today:
                break
            sv.logger.info(
                "dailynews upstream not updated for %s yet (got %s), retry %d/2 in 10m",
                today,
                news_date,
                attempt + 1,
            )
            if attempt < 2:
                await asyncio.sleep(600)
        if msg is not None:
            await sv.broadcast(msg, "dailynews")
    except CQHttpError as exc:
        sv.logger.error("dailynews broadcast CQHttpError: %s", exc)
    except Exception as exc:
        sv.logger.error("dailynews scheduled job error: %s", exc)


@sv.on_fullmatch(("早报", "每日新闻", "今日新闻", "60s", "60秒", "今日早报", "摸鱼", "摸鱼日历"))
async def handnews(bot: HoshinoBot, ev: CQEvent):
    try:
        msg, _, _ = await _get_dailynews_payload(force_refresh=False)
        await bot.send(ev, msg)
    except Exception as exc:
        sv.logger.error("dailynews command error: %s", exc)
        await bot.send(ev, f"获取今日早报失败：{exc}")


@sv.on_fullmatch(("刷新早报", "强制刷新早报"))
async def refresh_news(bot: HoshinoBot, ev: CQEvent):
    try:
        msg, _, _ = await _get_dailynews_payload(force_refresh=True)
        await bot.send(ev, msg)
    except Exception as exc:
        sv.logger.error("dailynews refresh error: %s", exc)
        await bot.send(ev, f"刷新今日早报失败：{exc}")
