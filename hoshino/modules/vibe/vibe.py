"""Lightweight, non-intrusive group chat micro-interaction plugin for HoshinoBot."""
from __future__ import annotations

import asyncio

from hoshino import Service
from hoshino.typing import CQEvent

from ._engine import VibeEngine, pick_recent_quote

SV_HELP = """[群聊微互动 vibe]
克制、不刷屏的轻量群聊互动：
- 偶尔给群友消息贴个 QQ 表情回应
- 偶尔轻复读（连续 2 人发同一短句时略提高概率）
- 偶尔自然插一句近 3 天群友说过的有趣短句

指令：
- vibe状态 / 互动状态：查看本群今日互动统计与冷却状态
""".strip()

sv = Service(
    "vibe",
    enable_on_default=False,
    bundle="娱乐",
    help_=SV_HELP,
)

_engine = VibeEngine()


def _format_cd(seconds: int) -> str:
    if seconds <= 0:
        return "就绪"
    if seconds >= 60:
        mins, secs = divmod(seconds, 60)
        return f"剩余 {mins} 分 {secs} 秒" if secs else f"剩余 {mins} 分钟"
    return f"剩余 {seconds} 秒"


@sv.on_fullmatch(("vibe状态", "互动状态"))
async def vibe_status(bot, ev: CQEvent):
    status = _engine.get_status(ev.group_id)
    msg = (
        f"[vibe 状态] ({status['day_key']})\n"
        f"今日贴表情：{status['today_emoji_count']} / {status['daily_emoji_limit']} 次\n"
        f"今日插嘴/复读：{status['today_speak_count']} / {status['daily_speak_limit']} 次\n"
        f"贴表情冷却：{_format_cd(status['emoji_cooldown_left'])}\n"
        f"发言冷却：{_format_cd(status['speak_cooldown_left'])}"
    )
    await bot.send(ev, msg)


@sv.on_message("group")
async def on_group_vibe(bot, ev: CQEvent):
    self_id = int(getattr(ev, "self_id", 0) or 0)
    if self_id and int(ev.user_id) == self_id:
        return

    raw_text = str(getattr(ev, "raw_message", "") or ev.message or "")
    decision = _engine.decide_action(ev.group_id, ev.user_id, raw_text)
    if decision is None:
        return

    if decision.kind == "emoji" and decision.emoji_id is not None:
        success = False
        try:
            await bot.call_action(
                "set_msg_emoji_like",
                message_id=int(ev.message_id),
                emoji_id=str(decision.emoji_id),
                set=True,
            )
            success = True
        except Exception as exc:
            sv.logger.debug(
                f"[vibe] set_msg_emoji_like failed (gid={ev.group_id}, eid={decision.emoji_id}): {exc}"
            )
        _engine.mark_emoji_result(ev.group_id, success=success)
        return

    if decision.kind == "echo":
        try:
            await bot.send(ev, decision.text)
            _engine.mark_speak_sent(ev.group_id)
        except Exception as exc:
            sv.logger.debug(f"[vibe] echo send failed (gid={ev.group_id}): {exc}")
        return

    if decision.kind == "quote":
        recent_quotes = _engine.get_recent_quotes(ev.group_id)
        try:
            quote = await asyncio.to_thread(
                pick_recent_quote,
                ev.group_id,
                decision.text,
                recent_quotes,
                self_id,
            )
        except Exception as exc:
            sv.logger.debug(f"[vibe] pick_recent_quote failed (gid={ev.group_id}): {exc}")
            return

        if not quote:
            return

        try:
            await bot.send(ev, quote)
            _engine.mark_speak_sent(ev.group_id, quote_text=quote)
        except Exception as exc:
            sv.logger.debug(f"[vibe] quote send failed (gid={ev.group_id}): {exc}")
