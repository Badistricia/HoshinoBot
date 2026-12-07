# -*- coding: utf-8 -*-
"""Daily omikuji / fortune plugin with 2x Retina Japanese card rendering."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Dict, Optional, Tuple

from hoshino import Service, priv
from hoshino.typing import CQEvent, HoshinoBot, MessageSegment
from hoshino.util import DailyNumberLimiter

from ._card_renderer import (
    build_daily_fortune,
    format_fortune_text,
    render_fortune_card,
)

sv_help = """
[抽签 | 运势 | 今日运势 | 人品 | 每日运势] 抽取今日御神签
[抽凯露签 | 抽镜华签 | 抽小仓唯签 | 抽露娜签] 抽取指定角色御神签
每人每天限抽一次，次日零点重置。
""".strip()

sv = Service(
    name="抽签",
    use_priv=priv.NORMAL,
    manage_priv=priv.ADMIN,
    visible=True,
    enable_on_default=True,
    bundle="抽签",
    help_=sv_help,
)

lmt = DailyNumberLimiter(1)
_drawn_record: Dict[Tuple[str, int, int], str] = {}
_drawn_record_date: str = ""


def _extract_nickname(ev: CQEvent) -> str:
    sender = getattr(ev, "sender", None) or {}
    if isinstance(sender, dict):
        name = (sender.get("card") or sender.get("nickname") or "").strip()
        if name:
            return name
    return str(ev.user_id)


def _prune_record_if_new_day(today_iso: str) -> None:
    global _drawn_record_date
    if _drawn_record_date != today_iso:
        _drawn_record.clear()
        _drawn_record_date = today_iso


async def _handle_draw(bot: HoshinoBot, ev: CQEvent, chara_hint: Optional[str] = None) -> None:
    gid = int(getattr(ev, "group_id", 0) or 0)
    uid = int(ev.user_id)
    lmt_key = f"{gid}-{uid}"
    now = datetime.now(timezone(timedelta(hours=8)))
    today_iso = now.strftime("%Y-%m-%d")
    _prune_record_if_new_day(today_iso)

    if not lmt.check(lmt_key):
        prev_luck = _drawn_record.get((today_iso, gid, uid))
        if prev_luck:
            await bot.finish(
                ev,
                f"你今天已经抽过签了，今日运势为【{prev_luck}】，欢迎明天再来~",
                at_sender=True,
            )
        await bot.finish(ev, "你今天已经抽过签了，欢迎明天再来~", at_sender=True)

    nickname = _extract_nickname(ev)
    fortune = build_daily_fortune(
        uid=uid,
        nickname=nickname,
        date_obj=now,
        chara_hint=chara_hint,
    )

    lmt.increase(lmt_key)
    _drawn_record[(today_iso, gid, uid)] = fortune["luck_name"]

    try:
        b64 = await render_fortune_card(fortune)
        await bot.send(ev, MessageSegment.image(f"base64://{b64}"), at_sender=True)
    except Exception as exc:
        sv.logger.warning("portune card render failed, falling back to text: %s", exc)
        await bot.send(ev, format_fortune_text(fortune), at_sender=True)


@sv.on_fullmatch(("帮助运势",))
async def portune_help(bot: HoshinoBot, ev: CQEvent):
    await bot.send(ev, sv_help, at_sender=True)


@sv.on_fullmatch(("抽签", "运势", "今日运势", "人品", "每日运势"))
async def portune_default(bot: HoshinoBot, ev: CQEvent):
    await _handle_draw(bot, ev, chara_hint=None)


@sv.on_fullmatch(("抽镜华签", "抽小仓唯签"))
async def portune_kyoka(bot: HoshinoBot, ev: CQEvent):
    await _handle_draw(bot, ev, chara_hint="镜华")


@sv.on_fullmatch(("抽露娜签",))
async def portune_luna(bot: HoshinoBot, ev: CQEvent):
    await _handle_draw(bot, ev, chara_hint="露娜")


@sv.on_fullmatch(("抽凯露签",))
async def portune_kyaru(bot: HoshinoBot, ev: CQEvent):
    await _handle_draw(bot, ev, chara_hint="凯露")
