# -*- coding: utf-8 -*-
"""HoshinoBot plugin: 人生重开模拟器 (2x Retina Archive Card)."""
from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Dict, Optional, Tuple

from nonebot import MessageSegment

from hoshino import Service
from hoshino.typing import CQEvent

from .engine import MAX_SINGLE_STAT, TOTAL_STAT_POINTS, simulate_life
from .renderer import render_remake_card

COOLDOWN_SECONDS = 15.0

sv_help = (
    "人生重开模拟器（2x 高清档案卡）：\n"
    "- [人生重开 / 重开 / remake] 随机天赋与属性开启新人生\n"
    "- [人生重开 颜 智 体 家] 自定义四项初始属性（每项 0~10，总和为 20）\n"
    "  例：人生重开 6 6 4 4"
)

sv = Service("remake", enable_on_default=True, bundle="娱乐", help_=sv_help)

_user_cooldowns: Dict[int, float] = {}


def _get_cooldown_remain(user_id: int) -> int:
    now = time.monotonic()
    last = _user_cooldowns.get(user_id, 0.0)
    remain = COOLDOWN_SECONDS - (now - last)
    if remain > 0:
        return max(1, int(remain + 0.99))
    return 0


def _mark_cooldown(user_id: int) -> None:
    _user_cooldowns[user_id] = time.monotonic()


def _parse_custom_stats(raw_args: str) -> Tuple[Optional[Tuple[int, int, int, int]], Optional[str]]:
    tokens = [t for t in re.split(r"[\s,，、/]+", raw_args.strip()) if t]
    if len(tokens) != 4:
        return None, (
            f"请提供 4 个整数（颜值 智力 体质 家境），每项 0~{MAX_SINGLE_STAT} 且总和为 {TOTAL_STAT_POINTS}，"
            "例如：人生重开 5 5 5 5"
        )

    values = []
    for tok in tokens:
        if not re.fullmatch(r"[+-]?\d+", tok):
            return None, "属性必须是整数哦~ 例如：人生重开 6 6 4 4"
        values.append(int(tok))

    if any(v < 0 or v > MAX_SINGLE_STAT for v in values):
        return None, f"每项属性必须在 0~{MAX_SINGLE_STAT} 之间哦~ 例如：人生重开 8 6 4 2"

    total = sum(values)
    if total != TOTAL_STAT_POINTS:
        return None, f"四项属性总和必须恰好为 {TOTAL_STAT_POINTS}（当前为 {total}），请重新分配~"

    return (values[0], values[1], values[2], values[3]), None


def _get_player_name(ev: CQEvent) -> str:
    sender = ev.sender or {}
    return str(sender.get("card") or sender.get("nickname") or ev.user_id)


async def _run_and_send(
    bot,
    ev: CQEvent,
    stats: Optional[Tuple[int, int, int, int]] = None,
) -> None:
    _mark_cooldown(ev.user_id)
    player_name = _get_player_name(ev)
    out_path: Optional[Path] = None
    try:
        summary = simulate_life(player_name=player_name, stats=stats)
        out_path = await render_remake_card(summary)
        await bot.send(ev, MessageSegment.image(out_path.as_uri()))
    except Exception as exc:
        sv.logger.exception("Remake simulation/render failed for user %s: %s", ev.user_id, exc)
        await bot.send(ev, "人生重开通道暂时拥堵，请稍后再试~")
    finally:
        if out_path is not None:
            out_path.unlink(missing_ok=True)


@sv.on_fullmatch(("人生重开", "remake", "重开"))
async def cmd_remake_random(bot, ev: CQEvent) -> None:
    remain = _get_cooldown_remain(ev.user_id)
    if remain > 0:
        await bot.send(ev, f"人生重开冷却中，请 {remain} 秒后再试~")
        return
    await _run_and_send(bot, ev, stats=None)


@sv.on_prefix(("人生重开", "remake"))
async def cmd_remake_custom(bot, ev: CQEvent) -> None:
    raw_args = ev.message.extract_plain_text().strip()
    if not raw_args:
        return  # Handled by on_fullmatch

    remain = _get_cooldown_remain(ev.user_id)
    if remain > 0:
        await bot.send(ev, f"人生重开冷却中，请 {remain} 秒后再试~")
        return

    stats, err_msg = _parse_custom_stats(raw_args)
    if err_msg is not None:
        await bot.send(ev, err_msg)
        return

    await _run_and_send(bot, ev, stats=stats)
