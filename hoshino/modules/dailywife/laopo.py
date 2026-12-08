"""今日老婆：活跃群友优先池 + 清爽头像展示 + 群隔离互动玩法。"""
from __future__ import annotations

import asyncio
import random
from typing import Any, Dict, List, Optional, Set, Tuple

import hoshino
from hoshino import Service
from hoshino.typing import CQEvent, MessageSegment
from hoshino.util import chat_history

from . import _store

_store.init_db()

sv = Service(
    name="今日老婆",
    visible=True,
    enable_on_default=True,
    bundle="娱乐",
    help_=(
        "【今日老婆 / 抽老婆 / 娶群友】每天抽取一位群老婆（优先近14天活跃群友）\n"
        "【换老婆】每天限换 1 次\n"
        "【抢老婆 @某人】每天限试 1 次，25% 概率抢走对方的今日老婆\n"
        "【谁抽了我 / 我的归属】查看今天群里谁抽到了自己\n"
        "【免抽老婆 / 退出老婆池】退出本群被抽名单\n"
        "【加入老婆池 / 恢复被抽】重新加入本群被抽名单"
    ),
)

_ACTIVE_HOURS = 336  # 近 14 天
_ACTIVE_LIMIT = 150
_STEAL_SUCCESS_RATE = 0.25

_STEAL_FAIL_LINES = (
    "偷家失败！对方把老婆护得死死的，你灰溜溜地空手回来了~",
    "牛头人计划破产，你刚伸手就被群友抓了个现行！",
    "差一点就得手了，可惜脚滑摔了一跤，今天还是老老实实守着自己吧~",
    "抢亲失败！对方表示：想抢我老婆？先过我这关再说！",
    "行动败露，你被当场请出了礼堂，明天再来试试手气吧~",
)


def _member_name(member: Optional[Dict[str, Any]], fallback_uid: int) -> str:
    if not member:
        return str(fallback_uid)
    card = (member.get("card") or "").strip()
    nick = (member.get("nickname") or "").strip()
    return card or nick or str(fallback_uid)


def _avatar_segment(user_id: int) -> MessageSegment:
    return MessageSegment.image(f"https://q1.qlogo.cn/g?b=qq&nk={int(user_id)}&s=640")


def _build_wife_message(wife_id: int, wife_name: str, caption: str) -> Any:
    return _avatar_segment(wife_id) + f"\n{caption}"


async def _fetch_member_map(bot, group_id: int) -> Dict[int, Dict[str, Any]]:
    members = await bot.get_group_member_list(group_id=group_id)
    result: Dict[int, Dict[str, Any]] = {}
    for m in members or []:
        try:
            uid = int(m["user_id"])
            result[uid] = m
        except (KeyError, TypeError, ValueError):
            continue
    return result


async def _pick_wife(
    bot,
    group_id: int,
    user_id: int,
    bot_id: int,
    date_key: str,
    exclude_extra: Optional[Set[int]] = None,
) -> Optional[Tuple[int, str]]:
    member_map = await _fetch_member_map(bot, group_id)
    if not member_map:
        return None

    try:
        active_rows = await asyncio.to_thread(
            chat_history.get_active_users,
            group_id=group_id,
            hours=_ACTIVE_HOURS,
            min_messages=1,
            limit=_ACTIVE_LIMIT,
        )
    except Exception as exc:
        hoshino.logger.warning(f"[dailywife] 获取活跃群友失败，回退全群池: {exc}")
        active_rows = []

    opt_out_ids = await asyncio.to_thread(_store.get_opt_out_users, group_id)
    taken_ids = await asyncio.to_thread(_store.get_taken_wives, group_id, date_key)

    base_exclude: Set[int] = {int(user_id), int(bot_id)} | opt_out_ids
    if exclude_extra:
        base_exclude |= {int(x) for x in exclude_extra}

    all_ids = [uid for uid in member_map.keys() if uid not in base_exclude]
    active_ids = [
        int(row["user_id"])
        for row in active_rows
        if int(row["user_id"]) in member_map and int(row["user_id"]) not in base_exclude
    ]

    # 优先近 14 天活跃且未被抽走 -> 放宽去重 -> 全群未被抽走 -> 全群在群成员
    pools: List[List[int]] = [
        [uid for uid in active_ids if uid not in taken_ids],
        active_ids,
        [uid for uid in all_ids if uid not in taken_ids],
        all_ids,
    ]

    chosen_id: Optional[int] = None
    for pool in pools:
        if pool:
            chosen_id = random.choice(pool)
            break

    if chosen_id is None:
        return None

    return chosen_id, _member_name(member_map.get(chosen_id), chosen_id)


def _extract_target_qq(ev: CQEvent) -> Optional[int]:
    for seg in ev.message:
        if seg.type == "at":
            qq = seg.data.get("qq")
            if qq and str(qq).isdigit():
                return int(qq)
    text = ev.message.extract_plain_text().strip()
    if text.isdigit():
        return int(text)
    return None


@sv.on_fullmatch(("今日老婆", "抽老婆", "娶群友"))
async def cmd_daily_wife(bot, ev: CQEvent):
    gid = int(ev.group_id)
    uid = int(ev.user_id)
    bot_id = int(ev.self_id)
    date_key = _store.today_date_key()

    existing = await asyncio.to_thread(_store.get_user_wife, gid, uid, date_key)
    if existing is not None:
        wife_id = existing["wife_id"]
        wife_name = existing["wife_name"]
        try:
            member_map = await _fetch_member_map(bot, gid)
            if wife_id in member_map:
                wife_name = _member_name(member_map[wife_id], wife_id)
        except Exception:
            pass
        msg = _build_wife_message(
            wife_id,
            wife_name,
            f"你今天的群老婆已经是 {wife_name} ({wife_id}) 啦，好好珍惜哦~",
        )
        await bot.send(ev, msg, at_sender=True)
        return

    picked = await _pick_wife(bot, gid, uid, bot_id, date_key)
    if picked is None:
        await bot.send(ev, "群里暂时没有可抽取的群友哦，大家都在潜水或开了免抽吗~", at_sender=True)
        return

    wife_id, wife_name = picked
    await asyncio.to_thread(_store.set_user_wife, gid, uid, wife_id, wife_name, date_key)
    msg = _build_wife_message(
        wife_id,
        wife_name,
        f"你今天的群老婆是 {wife_name} ({wife_id}) 哦~",
    )
    await bot.send(ev, msg, at_sender=True)


@sv.on_fullmatch("换老婆")
async def cmd_swap_wife(bot, ev: CQEvent):
    gid = int(ev.group_id)
    uid = int(ev.user_id)
    bot_id = int(ev.self_id)
    date_key = _store.today_date_key()

    existing = await asyncio.to_thread(_store.get_user_wife, gid, uid, date_key)
    if existing is None:
        await bot.send(ev, "你今天还没有群老婆呢，先发一句【今日老婆】抽一位吧~", at_sender=True)
        return

    if existing["swap_used"] >= 1:
        await bot.send(ev, "今天已经换过一次老婆啦，做人可不能太花心哦~", at_sender=True)
        return

    current_wife_id = existing["wife_id"]
    picked = await _pick_wife(
        bot,
        gid,
        uid,
        bot_id,
        date_key,
        exclude_extra={current_wife_id},
    )
    if picked is None:
        await bot.send(ev, "群里已经没有其他可选群友啦，就好好陪着当前这位吧~", at_sender=True)
        return

    new_wife_id, new_wife_name = picked
    await asyncio.to_thread(
        _store.set_user_wife,
        gid,
        uid,
        new_wife_id,
        new_wife_name,
        date_key,
        swap_used=1,
    )
    msg = _build_wife_message(
        new_wife_id,
        new_wife_name,
        f"换妻成功！你今天的新群老婆是 {new_wife_name} ({new_wife_id}) 哦~",
    )
    await bot.send(ev, msg, at_sender=True)


@sv.on_prefix("抢老婆")
async def cmd_steal_wife(bot, ev: CQEvent):
    gid = int(ev.group_id)
    uid = int(ev.user_id)
    bot_id = int(ev.self_id)
    date_key = _store.today_date_key()

    target_id = _extract_target_qq(ev)
    if target_id is None:
        await bot.send(ev, "请指定要抢的对象哦，例如：抢老婆 @某人", at_sender=True)
        return
    if target_id == uid:
        await bot.send(ev, "自己抢自己是什么操作呀，快住手~", at_sender=True)
        return
    if target_id == bot_id:
        await bot.send(ev, "我可没有群老婆给你抢哦~", at_sender=True)
        return

    my_rec = await asyncio.to_thread(_store.get_user_record, gid, uid, date_key)
    if my_rec is not None and my_rec["steal_used"] >= 1:
        await bot.send(ev, "你今天已经尝试过抢老婆啦，每天只能作案一次哦~", at_sender=True)
        return

    target_wife = await asyncio.to_thread(_store.get_user_wife, gid, target_id, date_key)
    if target_wife is None:
        await bot.send(ev, "对方今天还是单身呢，抢了个寂寞~", at_sender=True)
        return

    if target_wife["wife_id"] == uid:
        await bot.send(ev, "对方今天抽到的本来就是你本人哦，不用自己抢自己啦~", at_sender=True)
        return

    if random.random() < _STEAL_SUCCESS_RATE:
        stolen = await asyncio.to_thread(_store.steal_wife, gid, uid, target_id, date_key)
        if stolen is None:
            await bot.send(ev, "晚了一步，对方的老婆刚刚已经溜走啦~", at_sender=True)
            return
        wife_id = stolen["wife_id"]
        wife_name = stolen["wife_name"]
        try:
            member_map = await _fetch_member_map(bot, gid)
            if wife_id in member_map:
                wife_name = _member_name(member_map[wife_id], wife_id)
        except Exception:
            pass
        msg = _build_wife_message(
            wife_id,
            wife_name,
            f"大成功！你一把把 {wife_name} ({wife_id}) 拐回了自己名下，今天就是你的群老婆啦~",
        )
        await bot.send(ev, msg, at_sender=True)
    else:
        await asyncio.to_thread(_store.mark_steal_used, gid, uid, date_key)
        await bot.send(ev, random.choice(_STEAL_FAIL_LINES), at_sender=True)


@sv.on_fullmatch(("谁抽了我", "我的归属"))
async def cmd_who_claimed_me(bot, ev: CQEvent):
    gid = int(ev.group_id)
    uid = int(ev.user_id)
    date_key = _store.today_date_key()

    claimers = await asyncio.to_thread(_store.get_claimers_of_wife, gid, uid, date_key)
    if not claimers:
        await bot.send(ev, "今天还没有群友抽到你哦，目前是自由身~", at_sender=True)
        return

    try:
        member_map = await _fetch_member_map(bot, gid)
    except Exception:
        member_map = {}

    names = [f"{_member_name(member_map.get(cid), cid)} ({cid})" for cid in claimers]
    if len(names) == 1:
        await bot.send(ev, f"今天把你抱回家的是：{names[0]} ~", at_sender=True)
    else:
        await bot.send(ev, f"今天的人气王！抽到你的群友有：{'、'.join(names)}", at_sender=True)


@sv.on_fullmatch(("免抽老婆", "退出老婆池"))
async def cmd_opt_out(bot, ev: CQEvent):
    gid = int(ev.group_id)
    uid = int(ev.user_id)
    added = await asyncio.to_thread(_store.set_opt_out, gid, uid)
    if added:
        await bot.send(ev, "已为你开启本群免抽老婆，之后不会被其他群友抽到啦~", at_sender=True)
    else:
        await bot.send(ev, "你本来就在本群免抽名单里哦~", at_sender=True)


@sv.on_fullmatch(("加入老婆池", "恢复被抽"))
async def cmd_opt_in(bot, ev: CQEvent):
    gid = int(ev.group_id)
    uid = int(ev.user_id)
    removed = await asyncio.to_thread(_store.clear_opt_out, gid, uid)
    if removed:
        await bot.send(ev, "已恢复本群被抽资格，欢迎回到老婆池~", at_sender=True)
    else:
        await bot.send(ev, "你本来就在本群老婆池里呀，不用重复加入哦~", at_sender=True)
