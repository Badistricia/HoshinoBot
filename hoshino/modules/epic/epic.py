# -*- coding: utf-8 -*-
"""Epic Games weekly freebies plugin for HoshinoBot."""
from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, Optional, Tuple

from hoshino import Service
from hoshino.typing import CQEvent, CQHttpError, HoshinoBot, MessageSegment

from ._fetcher import fetch_epic_games, format_epic_text
from ._renderer import render_epic_card

CACHE_TTL_SEC = 15 * 60
COOLDOWN_SEC = 5.0

sv = Service(
    "epic",
    enable_on_default=True,
    bundle="查询",
    help_="""Epic 每周喜加一查询
[epic / Epic / EPIC / 喜加一 / epic免费 / Epic免费 / epic喜加一] 查看本周限免与即将免费游戏""".strip(),
)

sv_push = Service(
    "epic-push",
    enable_on_default=False,
    bundle="订阅",
    help_="Epic 每周五 12:00 喜加一自动推送",
)

_cache: Dict[str, Any] = {
    "ts": 0.0,
    "data": None,
    "b64": "",
}
_cache_lock: Optional[asyncio.Lock] = None
_cache_lock_loop: Optional[asyncio.AbstractEventLoop] = None
_group_last_trigger: Dict[int, float] = {}


def _get_cache_lock() -> asyncio.Lock:
    global _cache_lock, _cache_lock_loop
    loop = asyncio.get_running_loop()
    if _cache_lock is None or _cache_lock_loop is not loop:
        _cache_lock = asyncio.Lock()
        _cache_lock_loop = loop
    return _cache_lock


def _is_cache_valid(now: float) -> bool:
    return bool(_cache["b64"]) and (now - float(_cache["ts"])) < CACHE_TTL_SEC


def _check_group_cooldown(ev: CQEvent) -> bool:
    """Return True if allowed, False if still within per-group 5s cooldown."""
    group_key = int(getattr(ev, "group_id", 0) or getattr(ev, "user_id", 0) or 0)
    now = time.monotonic()
    last = _group_last_trigger.get(group_key, 0.0)
    if (now - last) < COOLDOWN_SEC:
        return False
    _group_last_trigger[group_key] = now
    return True


async def _get_epic_payload(force_refresh: bool = False) -> Tuple[Any, bool]:
    """Return (MessageSegment | str, from_cache)."""
    now = time.monotonic()
    if not force_refresh and _is_cache_valid(now):
        return MessageSegment.image(f"base64://{_cache['b64']}"), True

    async with _get_cache_lock():
        now = time.monotonic()
        if not force_refresh and _is_cache_valid(now):
            return MessageSegment.image(f"base64://{_cache['b64']}"), True

        data = await fetch_epic_games()
        try:
            b64 = await render_epic_card(data)
            _cache["ts"] = time.monotonic()
            _cache["data"] = data
            _cache["b64"] = b64
            return MessageSegment.image(f"base64://{b64}"), False
        except Exception as exc:
            sv.logger.warning("epic card render failed, falling back to text: %s", exc)
            return format_epic_text(data), False


@sv.on_fullmatch(("epic", "Epic", "EPIC", "喜加一", "epic免费", "Epic免费", "epic喜加一"))
async def query_epic_freebies(bot: HoshinoBot, ev: CQEvent):
    if not _check_group_cooldown(ev):
        return
    try:
        msg, _ = await _get_epic_payload(force_refresh=False)
        await bot.send(ev, msg)
    except Exception as exc:
        sv.logger.error("epic command error: %s", exc)
        await bot.send(ev, f"获取 Epic 喜加一信息失败：{exc}")


@sv_push.scheduled_job("cron", day_of_week="fri", hour="12", minute="00")
async def push_epic_freebies():
    try:
        msg, _ = await _get_epic_payload(force_refresh=True)
        await sv_push.broadcast(msg, "epic-push")
    except CQHttpError as exc:
        sv_push.logger.error("epic-push broadcast CQHttpError: %s", exc)
    except Exception as exc:
        sv_push.logger.error("epic-push scheduled job error: %s", exc)
