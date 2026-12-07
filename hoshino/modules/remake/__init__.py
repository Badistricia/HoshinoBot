# -*- coding: utf-8 -*-
"""HoshinoBot plugin: 人生重开模拟器 v2 (Permanent Talents + 6-choose-3 + 2x Retina Archive Card)."""
from __future__ import annotations

import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from nonebot import MessageSegment

from hoshino import Service
from hoshino.typing import CQEvent

from .engine import (
    MAX_SINGLE_STAT,
    TOTAL_STAT_POINTS,
    check_talent_conflicts,
    get_talent_items,
    roll_candidate_talents,
    roll_initial_talents,
    simulate_life,
)
from .renderer import render_remake_card
from .store import (
    get_or_create_player,
    get_roll_session,
    init_db,
    record_remake_run,
    save_roll_session,
    update_player_talents,
)

COOLDOWN_SECONDS = 15.0
DAILY_ROLL_LIMIT = 5
SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")

_PICK_THREE_RE = re.compile(r"^\d+(?:[\s,，、]+\d+){2}$")

sv_help = (
    "人生重开模拟器 v2（2x 高清档案卡 · 永久天赋与 6 选 3）：\n"
    "- [人生重开 / 重开 / remake] 携带当前永久天赋开启新人生\n"
    "- [人生重开 颜 智 体 家] 自定义四项初始属性（每项 0~10，总和为 20），例：人生重开 6 6 4 4\n"
    "- 每日有 5 次新天赋池机会（评级越高越易出史诗/传说），引用回复结算图发送 3 个编号（如 1 2 5）即可更换下世永久天赋"
)

sv = Service("remake", enable_on_default=True, bundle="娱乐", help_=sv_help)

init_db()

_user_cooldowns: Dict[int, float] = {}


def _today_str() -> str:
    return datetime.now(SHANGHAI_TZ).strftime("%Y-%m-%d")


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


def _extract_reply_id(ev: CQEvent) -> Optional[int]:
    for seg in ev.message:
        if seg.type == "reply":
            raw_id = seg.data.get("id")
            if raw_id is not None:
                try:
                    return int(raw_id)
                except (TypeError, ValueError):
                    return None
    return None


async def _run_and_send(
    bot,
    ev: CQEvent,
    stats: Optional[Tuple[int, int, int, int]] = None,
) -> None:
    _mark_cooldown(ev.user_id)
    player_name = _get_player_name(ev)
    group_id = int(ev.group_id)
    user_id = int(ev.user_id)
    today_str = _today_str()
    out_path: Optional[Path] = None
    try:
        player = get_or_create_player(group_id, user_id, roll_initial_talents)
        current_talent_ids: List[int] = list(player["talent_ids"])
        next_tms = int(player["tms"]) + 1

        summary = simulate_life(
            player_name=player_name,
            stats=stats,
            fixed_talent_ids=current_talent_ids,
            tms=next_tms,
        )

        used_today = int(player["daily_roll_count"]) if player["daily_roll_date"] == today_str else 0
        want_pool = used_today < DAILY_ROLL_LIMIT

        run_state = record_remake_run(
            group_id=group_id,
            user_id=user_id,
            today_str=today_str,
            sum_score=summary.sum_score,
            final_age=summary.final_age,
            consume_roll=want_pool,
            daily_limit=DAILY_ROLL_LIMIT,
        )

        talent_pool: Optional[List[Dict[str, Any]]] = None
        if run_state["consumed"]:
            cur_items = get_talent_items(current_talent_ids)
            new_candidates = roll_candidate_talents(summary.rank, current_talent_ids, count=3)
            talent_pool = [
                {
                    "id": t.id,
                    "name": t.name,
                    "description": t.description,
                    "grade": t.grade,
                    "grade_label": t.grade_label,
                    "source": t.source,
                    "is_current": True,
                }
                for t in cur_items
            ] + [
                {
                    **cand,
                    "is_current": False,
                }
                for cand in new_candidates
            ]

        out_path = await render_remake_card(
            summary,
            talent_pool=talent_pool,
            daily_roll_count=run_state["daily_roll_count"],
            daily_roll_limit=DAILY_ROLL_LIMIT,
            tms=run_state["tms"],
        )
        res = await bot.send(ev, MessageSegment.image(out_path.as_uri()))

        if talent_pool and isinstance(res, dict) and res.get("message_id") is not None:
            try:
                msg_id = int(res["message_id"])
                pool_ids = [int(item["id"]) for item in talent_pool]
                save_roll_session(msg_id, group_id, user_id, pool_ids)
            except Exception as save_exc:
                sv.logger.warning("Failed to save remake roll session: %s", save_exc)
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


@sv.on_message("group")
async def on_reply_pick_talents(bot, ev: CQEvent) -> None:
    reply_id = _extract_reply_id(ev)
    if reply_id is None:
        return

    plain = ev.message.extract_plain_text().strip()
    if not _PICK_THREE_RE.fullmatch(plain):
        return

    session = get_roll_session(reply_id)
    if session is None:
        return

    if session["user_id"] != int(ev.user_id):
        await bot.send(ev, "只能选择自己人生档案里的天赋哦~")
        return

    nums = [int(tok) for tok in re.split(r"[\s,，、]+", plain)]
    if any(n < 1 or n > 6 for n in nums) or len(set(nums)) != 3:
        await bot.send(ev, "请发送 3 个 1~6 之间且互不相同的编号哦~ 例如：1 2 5")
        return

    pool_ids = session["pool_talent_ids"]
    if len(pool_ids) != 6:
        await bot.send(ev, "该次天赋池数据已失效，请重新发送「人生重开」获取新天赋池~")
        return

    selected_ids = [pool_ids[n - 1] for n in nums]
    conflict = check_talent_conflicts(selected_ids)
    if conflict is not None:
        await bot.send(
            ev,
            f"天赋「{conflict[0]}」与「{conflict[1]}」互斥，不能同时携带，请重新回复 3 个编号选择~",
        )
        return

    update_player_talents(int(ev.group_id), int(ev.user_id), selected_ids)
    items = get_talent_items(selected_ids)
    summary_str = " / ".join(
        f"[{t.source}·{t.grade_label}]{t.name}" if t.source else f"[{t.grade_label}]{t.name}"
        for t in items
    )
    await bot.send(
        ev,
        f"✅ 已锁定新天赋：{summary_str}\n发送「人生重开」或「人生重开 颜 智 体 财」开启下一世~",
    )
