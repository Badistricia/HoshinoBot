# -*- coding: utf-8 -*-
"""Unified multi-engine reverse image search & Coser finder plugin for HoshinoBot."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

from hoshino import Service
from hoshino.typing import CQEvent, HoshinoBot

from ._card_renderer import render_search_card
from ._config import COOLDOWN_SECONDS
from ._engines import EngineStatus, SearchHit, run_search_mode
from ._image_utils import (
    download_image,
    extract_reply_id,
    preprocess_image,
    resolve_image_url,
)
from ._llm_clues import analyze_coser_clues

logger = logging.getLogger("hoshino.modules.picsearch")

SV_HELP = """【多引擎搜图 / 搜番 / 找鸡】
支持「指令 + 图片」或「引用含图消息 + 指令」：
- 搜图 / 识图 / 以图搜图：SauceNAO + Ascii2D + Yandex 并发搜原图
- 搜番 / 查番 / 找番：Trace.moe 动画帧精准定位集数与时间点
- 找鸡 / kfc / 找cos / 找coser：Yandex + 百度识图 + SauceNAO + AI 线索研判找 Coser/原作者""".strip()

sv = Service("picsearch", enable_on_default=True, bundle="查询", help_=SV_HELP)

_PIC_CMDS = ("搜图", "识图", "以图搜图")
_ANIME_CMDS = ("搜番", "查番", "找番")
_COSER_CMDS = ("找鸡", "kfc", "KFC", "找cos", "找coser", "找Coser")

# (group_id, user_id) -> monotonic timestamp of last search
_USER_COOLDOWNS: Dict[Tuple[int, int], float] = {}


def _check_cooldown(group_id: int, user_id: int) -> float:
    """Return remaining cooldown seconds, or 0.0 if allowed."""
    now = time.monotonic()
    key = (group_id, user_id)
    last = _USER_COOLDOWNS.get(key)
    if last is not None:
        rem = COOLDOWN_SECONDS - (now - last)
        if rem > 0:
            return rem
    return 0.0


def _mark_cooldown(group_id: int, user_id: int) -> None:
    now = time.monotonic()
    _USER_COOLDOWNS[(group_id, user_id)] = now
    # Periodic lightweight cleanup to prevent unbounded growth
    if len(_USER_COOLDOWNS) > 1000:
        expired = [k for k, ts in _USER_COOLDOWNS.items() if (now - ts) > COOLDOWN_SECONDS * 4]
        for k in expired:
            _USER_COOLDOWNS.pop(k, None)


def _format_top_links(hits: List[SearchHit], limit: int = 3) -> str:
    """Format up to 3 high-confidence clickable links to accompany the card."""
    lines: List[str] = []
    seen = set()
    for hit in hits:
        url = (hit.url or "").strip()
        if not url.startswith(("http://", "https://")) or url in seen:
            continue
        seen.add(url)
        label_parts = [hit.engine]
        if hit.similarity is not None:
            label_parts.append(f"{hit.similarity:.1f}%")
        if hit.site:
            label_parts.append(hit.site)
        header = " · ".join(label_parts)
        lines.append(f"{len(lines) + 1}. [{header}] {url}")
        if len(lines) >= limit:
            break
    if not lines:
        return ""
    return "高置信度直达链接：\n" + "\n".join(lines)


def _format_fallback_text(
    mode: str,
    statuses: List[EngineStatus],
    hits: List[SearchHit],
    ai_clues: Optional[Dict[str, Any]],
) -> str:
    """Plain-text fallback when Playwright card rendering is unavailable."""
    mode_names = {"pic": "搜图", "anime": "搜番", "coser": "找鸡"}
    lines = [f"【{mode_names.get(mode, '搜图')}结果】"]
    status_parts = []
    for st in statuses:
        if st.ok:
            status_parts.append(f"{st.name}:{st.count}")
        else:
            status_parts.append(f"{st.name}:{st.error or '失败'}")
    if status_parts:
        lines.append("引擎状态：" + " | ".join(status_parts))

    if mode == "coser" and ai_clues:
        if ai_clues.get("summary"):
            lines.append(f"AI 研判：{ai_clues['summary']}")
        for idx, cand in enumerate(ai_clues.get("candidates") or [], start=1):
            handle = f" ({cand['handle']})" if cand.get("handle") else ""
            lines.append(
                f"  候选{idx}：{cand['name']}{handle} [{cand['platform']}·置信度{cand['confidence']}] - {cand.get('reason', '')}"
            )

    if hits:
        for idx, h in enumerate(hits[:4], start=1):
            sim_str = f" {h.similarity:.1f}%" if h.similarity is not None else ""
            extra = ""
            if mode == "anime" and h.extra:
                extra = f" {h.extra.get('episode', '')} {h.extra.get('time_from', '')}"
            lines.append(f"{idx}. [{h.engine}{sim_str}]{extra} {h.title}")
            if h.url:
                lines.append(f"   {h.url}")
    else:
        lines.append("未找到可靠出处，可尝试裁剪图片或切换模式重试。")

    return "\n".join(lines)


_MODE_WORKING_HINT = {
    "pic": "🔍 正在多引擎搜图中，请稍候...",
    "anime": "🎬 正在搜番定位中，请稍候...",
    "coser": "🕵️ 正在多引擎找鸡 + AI 线索研判中，请稍候...",
}


async def _handle_search(bot: HoshinoBot, ev: CQEvent, mode: str, cmd_hint: str) -> None:
    image_url = await resolve_image_url(bot, ev)
    if not image_url:
        await bot.send(
            ev,
            f"请引用一张图片发送「{cmd_hint}」，或直接发送「{cmd_hint} + 图片」哦~",
            at_sender=True,
        )
        return

    group_id = int(getattr(ev, "group_id", 0) or 0)
    user_id = int(getattr(ev, "user_id", 0) or 0)
    rem = _check_cooldown(group_id, user_id)
    if rem > 0:
        await bot.send(ev, f"搜图冷却中，请 {rem:.0f} 秒后再试~", at_sender=True)
        return
    _mark_cooldown(group_id, user_id)

    try:
        await bot.send(ev, _MODE_WORKING_HINT.get(mode, "🔍 正在搜索中，请稍候..."))
    except Exception:
        pass

    t0 = time.monotonic()
    try:
        raw_bytes = await download_image(image_url)
    except Exception as exc:
        logger.warning("Failed to download query image: %s", exc)
        await bot.send(ev, f"图片下载失败：{exc}", at_sender=True)
        return

    try:
        prepared = await asyncio.to_thread(preprocess_image, raw_bytes)
    except Exception as exc:
        logger.warning("Failed to preprocess query image: %s", exc)
        await bot.send(ev, "图片格式解析失败，请换一张常见格式图片重试~", at_sender=True)
        return

    statuses, hits, tags = await run_search_mode(mode, prepared.jpeg_bytes)

    ai_clues: Optional[Dict[str, Any]] = None
    if mode == "coser" and (hits or tags):
        ai_clues = await analyze_coser_clues(hits, tags)

    elapsed = time.monotonic() - t0
    dims = f"{prepared.orig_width}×{prepared.orig_height}"

    card_b64 = await render_search_card(
        mode=mode,
        query_thumb_b64=prepared.thumb_b64,
        image_dims=dims,
        elapsed_sec=elapsed,
        statuses=statuses,
        hits=hits,
        tags=tags,
        ai_clues=ai_clues,
    )

    if card_b64:
        links_text = _format_top_links(hits, limit=3)
        msg = f"[CQ:image,file=base64://{card_b64}]"
        if links_text:
            msg = f"{msg}\n{links_text}"
        await bot.send(ev, msg, at_sender=True)
    else:
        fallback = _format_fallback_text(mode, statuses, hits, ai_clues)
        await bot.send(ev, fallback, at_sender=True)


_ALL_CMD_MAP = (
    (_PIC_CMDS, "pic", "搜图"),
    (_ANIME_CMDS, "anime", "搜番"),
    (_COSER_CMDS, "coser", "找鸡"),
)


def _match_command(plain_text: str) -> Optional[Tuple[str, str]]:
    text = (plain_text or "").strip()
    if not text:
        return None
    for cmds, mode, hint in _ALL_CMD_MAP:
        for cmd in cmds:
            if text == cmd:
                return mode, hint
    return None


@sv.on_message("group")
async def on_group_picsearch(bot: HoshinoBot, ev: CQEvent) -> None:
    plain = ev.message.extract_plain_text().strip()
    matched = _match_command(plain)
    if not matched:
        return
    mode, cmd_hint = matched
    await _handle_search(bot, ev, mode=mode, cmd_hint=cmd_hint)
