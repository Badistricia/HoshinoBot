# -*- coding: utf-8 -*-
"""疯狂星期四文案插件（本地 60s KFC API 与本地 post.json 双源混抽 + 群级冷却）。"""
from __future__ import annotations

import json
import os
import random
from typing import List, Optional

import httpx

from hoshino import Service
from hoshino.typing import CQEvent, HoshinoBot
from hoshino.util import FreqLimiter

sv = Service('疯狂星期四')

KFC_API_URL = 'http://127.0.0.1:4399/v2/kfc'
KFC_API_TIMEOUT = 5.0
POST_JSON_PATH = os.path.join(os.path.dirname(__file__), 'post.json')

_flmt = FreqLimiter(3)
_local_posts_cache: Optional[List[str]] = None


def _load_local_posts() -> List[str]:
    """Read local post.json (cached in memory after first successful load)."""
    global _local_posts_cache
    if _local_posts_cache is not None:
        return _local_posts_cache

    try:
        with open(POST_JSON_PATH, 'r', encoding='utf-8') as f:
            raw = json.load(f)
    except Exception as exc:
        sv.logger.warning('读取本地 post.json 失败: %s', exc)
        return []

    items = raw.get('post') if isinstance(raw, dict) else raw
    if not isinstance(items, list):
        sv.logger.warning('本地 post.json 格式无效')
        return []

    posts = [str(item).strip() for item in items if str(item).strip()]
    if posts:
        _local_posts_cache = posts
    return posts


def _pick_local_post() -> Optional[str]:
    posts = _load_local_posts()
    if not posts:
        return None
    return random.choice(posts)


async def _fetch_kfc_from_api() -> Optional[str]:
    try:
        async with httpx.AsyncClient(timeout=KFC_API_TIMEOUT) as client:
            resp = await client.get(KFC_API_URL)
            if resp.status_code != 200:
                sv.logger.warning('KFC API 返回非 200 状态码: %s', resp.status_code)
                return None
            payload = resp.json()
    except Exception as exc:
        sv.logger.warning('KFC API 请求失败，回退本地题库: %s', exc)
        return None

    if not isinstance(payload, dict) or payload.get('code') != 200:
        return None
    data = payload.get('data')
    if not isinstance(data, dict):
        return None
    text = str(data.get('kfc') or '').strip()
    return text or None


async def _get_kfc_copy() -> Optional[str]:
    """50% 概率优先走本地 API（失败无缝回退本地 post.json），50% 走本地 post.json。"""
    if random.random() < 0.5:
        text = await _fetch_kfc_from_api()
        if text:
            return text
        return _pick_local_post()

    text = _pick_local_post()
    if text:
        return text
    return await _fetch_kfc_from_api()


@sv.on_fullmatch(('来点疯狂星期四文案', '疯狂星期四', 'v我50', 'V我50'))
async def random_post(bot: HoshinoBot, ev: CQEvent):
    gid = ev.group_id
    if not _flmt.check(gid):
        return
    _flmt.start_cd(gid)

    text = await _get_kfc_copy()
    if not text:
        await bot.send(ev, '疯狂星期四文案暂时缺货，晚点再 v 我 50 吧~')
        return
    await bot.send(ev, text)
