"""Lightweight, non-intrusive group chat micro-interaction plugin for HoshinoBot."""
from __future__ import annotations

import asyncio
import random

from nonebot import on_command

from hoshino import R, Service, priv, util
from hoshino.typing import CQEvent

from ._engine import VibeEngine, pick_recent_quote

SV_HELP = """[群聊微互动 vibe]
克制、不刷屏的轻量群聊互动：
- 同群连续 ≥3 次相同消息时概率跟风复读（支持文字/图片/表情）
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

    if decision.kind == "repeat":
        try:
            await bot.send(ev, util.filt_message(ev.message))
        except Exception as exc:
            sv.logger.debug(f"[vibe] repeat send failed (gid={ev.group_id}): {exc}")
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


# ============================================ #
# 默认开启的轻量日常互动（原 groupmaster/chat.py）
# ============================================ #

ZAI_REPLY_LIST = (
    "不在哦",
    "はい！私はいつも貴方の側にいますよ！",
    "说了不在！",
    "我要去洗澡了，晚安！",
    "干嘛呀？",
)

WAIFU_REPLY_LIST = (
    "哈？谁是你老婆啊，才、才没有答应你呢！",
    "别乱叫啦笨蛋！……不过看在你的份上就勉强回你一下喵~",
    "哼，嘴上说着老婆，其实心里在想别的猫娘吧？",
    "叫那么大声干嘛啦，耳朵都要红了……笨蛋！",
    "才不是你老婆呢！……最多只能给你摸一下头啦。",
    "一天到晚就知道喊老婆，快去好好干活啦喵！",
)


@on_command(
    "zai?",
    aliases=("在?", "在？", "在吗", "在么？", "在嘛", "在嘛？"),
    only_to_me=True,
)
async def say_hello(session):
    await session.send(random.choice(ZAI_REPLY_LIST))


sv_chat = Service("vibe-chat", enable_on_default=True, visible=False)


@sv_chat.on_fullmatch(("老婆", "waifu", "laopo"), only_to_me=True)
async def chat_waifu(bot, ev: CQEvent):
    if priv.check_priv(ev, priv.SUPERUSER):
        await bot.send(ev, "mua~")
    else:
        await bot.send(ev, random.choice(WAIFU_REPLY_LIST))


@sv_chat.on_fullmatch("mua", only_to_me=True)
async def chat_mua(bot, ev: CQEvent):
    await bot.send(ev, "笨蛋~", at_sender=True)


@sv_chat.on_fullmatch("我好了")
async def chat_nihaole(bot, ev: CQEvent):
    await bot.send(ev, "不许好，憋回去！")
    await util.silence(ev, 30)


@sv_chat.on_keyword(("确实", "有一说一", "u1s1", "yysy"))
async def chat_queshi(bot, ev: CQEvent):
    if random.random() < 0.05:
        await bot.send(ev, R.img("确实.jpg").cqcode)


@sv_chat.on_keyword(("内鬼",))
async def chat_neigui(bot, ev: CQEvent):
    if random.random() < 0.10:
        await bot.send(ev, R.img("内鬼.png").cqcode)
