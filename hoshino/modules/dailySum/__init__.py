"""HoshinoBot plugin: Refactored AI group daily/weekly report (DeepSeek) + group wordcloud."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Dict, Optional

from nonebot import MessageSegment

from hoshino import Service, get_bot
from hoshino.util import chat_history

from . import config, store
from .llm_client import MissingApiKeyError, summarize_messages
from .renderer import render_report_card
from .wordcloud_gen import generate_wordcloud_image

sv_help = """
群聊 AI 日报 / 周报 & 词云（DeepSeek 驱动）：
- [日报 / 今日日报 / 昨日日报] 生成 AI 群聊日报卡片
- [周报 / 本周周报] 生成过去 7 天群聊周报卡片
- [词云 / 今日词云 / 昨日词云 / 本周词云] 生成群聊高频词云
- [我的词云 / 词云 @某人] 生成个人近 7 天词云
- 每天 08:30 自动推送昨日群聊日报（活跃群）
""".strip()

sv = Service("dailysum", enable_on_default=False, bundle="通用", help_=sv_help)
_collector_sv = Service("_chat_collector", enable_on_default=True, visible=False)

# Initialize SQLite WAL database on load
chat_history.init_db()

# Per-group command cooldowns
_cooldowns: Dict[tuple[int, str], float] = {}


def _check_cooldown(group_id: int, action: str) -> int:
    now = time.monotonic()
    key = (group_id, action)
    last = _cooldowns.get(key, 0.0)
    remain = int(config.COMMAND_COOLDOWN_SECONDS - (now - last))
    if remain > 0:
        return remain
    _cooldowns[key] = now
    return 0


async def _get_group_name(bot, group_id: int) -> str:
    try:
        info = await bot.get_group_info(group_id=group_id)
        return info.get("group_name") or f"群 {group_id}"
    except Exception:
        return f"群 {group_id}"


@_collector_sv.on_message("group")
async def record_group_message(bot, ev):
    if ev.user_id == ev.self_id:
        return
    sender = ev.sender or {}
    nickname = sender.get("card") or sender.get("nickname") or str(ev.user_id)

    try:
        chat_history.touch_user_activity(ev.group_id, ev.user_id, nickname)
    except Exception as exc:
        _collector_sv.logger.debug("Touch user activity failed: %s", exc)

    plain_text = "".join(
        seg.data.get("text", "") for seg in ev.message if seg.type == "text"
    ).strip()
    if plain_text:
        try:
            chat_history.record_message(
                group_id=ev.group_id,
                user_id=ev.user_id,
                nickname=nickname,
                raw_content=plain_text,
            )
        except Exception as exc:
            _collector_sv.logger.debug("Record group message failed: %s", exc)

    for seg in ev.message:
        if seg.type in ("image", "mface"):
            url = (seg.data.get("url") or "").strip()
            if url.lower().startswith(("http://", "https://")):
                try:
                    chat_history.record_meme(ev.group_id, ev.user_id, url)
                except Exception as exc:
                    _collector_sv.logger.debug("Record meme failed: %s", exc)
                break


async def _run_report(bot, group_id: int, report_type: str, start_ts: int, end_ts: int, period_label: str, ev=None):
    msgs = store.get_messages(group_id, start_ts, end_ts)
    if len(msgs) < 5:
        if ev is not None:
            await bot.send(ev, f"{period_label} 有效聊天记录不足（仅 {len(msgs)} 条），暂无法生成{report_type}~")
        return

    if ev is not None:
        await bot.send(ev, f"正在整理 {period_label} 的 {len(msgs)} 条群聊记录，请稍候~")

    group_name = await _get_group_name(bot, group_id)
    stats = store.get_stats(group_id, start_ts, end_ts)

    try:
        summary = await summarize_messages(group_name, period_label, report_type, msgs)
    except MissingApiKeyError as exc:
        if ev is not None:
            await bot.send(ev, str(exc))
        else:
            sv.logger.warning("Skip scheduled daily report: %s", exc)
        return
    except Exception as exc:
        sv.logger.exception("LLM summarize failed for group %s: %s", group_id, exc)
        if ev is not None:
            await bot.send(ev, f"生成{report_type}失败（LLM 接口异常），请稍后再试~")
        return

    card_path: Optional[Path] = None
    try:
        card_path = await render_report_card(group_name, report_type, period_label, summary, stats)
        seg = MessageSegment.image(f"file:///{card_path}")
        if ev is not None:
            await bot.send(ev, seg)
        else:
            await bot.send_group_msg(group_id=group_id, message=seg)
    except Exception as exc:
        sv.logger.exception("Render/send report failed for group %s: %s", group_id, exc)
        if ev is not None:
            await bot.send(ev, f"{report_type}渲染发送失败，请稍后再试~")
    finally:
        if card_path is not None:
            card_path.unlink(missing_ok=True)


@sv.on_fullmatch(("日报", "今日日报", "rb", "ribaogn"))
async def cmd_today_report(bot, ev):
    remain = _check_cooldown(ev.group_id, "report")
    if remain > 0:
        await bot.send(ev, f"日报生成冷却中，请 {remain} 秒后再试~")
        return
    start_ts, end_ts, label = store.day_range_ts(day_offset=0)
    await _run_report(bot, ev.group_id, "今日日报", start_ts, end_ts, label, ev=ev)


@sv.on_fullmatch(("昨日日报", "昨天日报"))
async def cmd_yesterday_report(bot, ev):
    remain = _check_cooldown(ev.group_id, "report")
    if remain > 0:
        await bot.send(ev, f"日报生成冷却中，请 {remain} 秒后再试~")
        return
    start_ts, end_ts, label = store.day_range_ts(day_offset=1)
    await _run_report(bot, ev.group_id, "昨日日报", start_ts, end_ts, label, ev=ev)


@sv.on_fullmatch(("周报", "本周周报", "zb", "zhoubao"))
async def cmd_weekly_report(bot, ev):
    remain = _check_cooldown(ev.group_id, "report")
    if remain > 0:
        await bot.send(ev, f"周报生成冷却中，请 {remain} 秒后再试~")
        return
    start_ts, end_ts, label = store.week_range_ts()
    await _run_report(bot, ev.group_id, "本周周报", start_ts, end_ts, label, ev=ev)


async def _send_wordcloud(bot, ev, title: str, period_label: str, start_ts: int, end_ts: int, target_uid: Optional[int] = None):
    remain = _check_cooldown(ev.group_id, "wc")
    if remain > 0:
        await bot.send(ev, f"词云生成冷却中，请 {remain} 秒后再试~")
        return

    msgs = store.get_messages(ev.group_id, start_ts, end_ts, user_id=target_uid)
    if len(msgs) < config.WORDCLOUD_MIN_MESSAGES:
        await bot.send(ev, f"{period_label} 有效发言太少（仅 {len(msgs)} 条），还凑不出词云~")
        return

    subtitle = f"{period_label} · 共 {len(msgs)} 条有效发言"
    wc_path: Optional[Path] = None
    try:
        wc_path = await asyncio.to_thread(generate_wordcloud_image, msgs, title, subtitle)
        if wc_path is None:
            await bot.send(ev, "有效词汇不足，暂时无法生成词云~")
            return
        await bot.send(ev, MessageSegment.image(f"file:///{wc_path}"))
    except Exception as exc:
        sv.logger.exception("Wordcloud failed for group %s: %s", ev.group_id, exc)
        await bot.send(ev, "词云生成失败，请稍后再试~")
    finally:
        if wc_path is not None:
            wc_path.unlink(missing_ok=True)


@sv.on_fullmatch(("词云", "今日词云", "今天词云"))
async def cmd_today_wc(bot, ev):
    start_ts, end_ts, label = store.day_range_ts(day_offset=0)
    gname = await _get_group_name(bot, ev.group_id)
    await _send_wordcloud(bot, ev, f"{gname} · 今日词云", label, start_ts, end_ts)


@sv.on_fullmatch(("昨日词云", "昨天词云"))
async def cmd_yesterday_wc(bot, ev):
    start_ts, end_ts, label = store.day_range_ts(day_offset=1)
    gname = await _get_group_name(bot, ev.group_id)
    await _send_wordcloud(bot, ev, f"{gname} · 昨日词云", label, start_ts, end_ts)


@sv.on_fullmatch(("本周词云", "周词云"))
async def cmd_weekly_wc(bot, ev):
    start_ts, end_ts, label = store.week_range_ts()
    gname = await _get_group_name(bot, ev.group_id)
    await _send_wordcloud(bot, ev, f"{gname} · 本周词云", label, start_ts, end_ts)


@sv.on_prefix(("我的词云", "个人词云", "词云"))
async def cmd_personal_wc(bot, ev):
    # Only trigger if explicitly asking for personal wordcloud or @someone
    raw_prefix = ev.prefix
    target_uid: Optional[int] = None
    target_name = ""

    for seg in ev.message:
        if seg.type == "at" and seg.data.get("qq") and seg.data["qq"] != "all":
            target_uid = int(seg.data["qq"])
            break

    if raw_prefix == "词云" and target_uid is None:
        return  # Handled by on_fullmatch("词云")

    if target_uid is None:
        target_uid = ev.user_id
        sender = ev.sender or {}
        target_name = sender.get("card") or sender.get("nickname") or str(target_uid)
    else:
        try:
            info = await bot.get_group_member_info(group_id=ev.group_id, user_id=target_uid)
            target_name = info.get("card") or info.get("nickname") or str(target_uid)
        except Exception:
            target_name = str(target_uid)

    start_ts, end_ts, label = store.week_range_ts()
    await _send_wordcloud(bot, ev, f"{target_name} · 近 7 天词云", label, start_ts, end_ts, target_uid=target_uid)


@sv.scheduled_job("cron", hour=config.DAILY_REPORT_HOUR, minute=config.DAILY_REPORT_MINUTE)
async def scheduled_daily_report():
    if not config.get_llm_config()["api_key"]:
        sv.logger.info("Scheduled daily report skipped: DeepSeek api_key not configured.")
        return

    bot = get_bot()
    start_ts, end_ts, label = store.day_range_ts(day_offset=1)
    active_groups = store.get_active_groups(start_ts, end_ts, min_messages=config.AUTO_REPORT_MIN_MESSAGES)
    enabled_groups = await sv.get_enable_groups()

    for gid in active_groups:
        if gid not in enabled_groups:
            continue
        await _run_report(bot, gid, "昨日日报", start_ts, end_ts, label, ev=None)
        await asyncio.sleep(5)


@sv.scheduled_job("cron", hour="4", minute="0")
async def scheduled_prune_db():
    try:
        deleted = store.prune_old_messages(config.RETENTION_DAYS)
        sv.logger.info("Pruned %d old chat messages (> %d days).", deleted, config.RETENTION_DAYS)
    except Exception as exc:
        sv.logger.warning("Prune chat DB failed: %s", exc)
    if config.TEMP_DIR.exists():
        cutoff = time.time() - 86400
        for p in config.TEMP_DIR.iterdir():
            if p.is_file() and p.stat().st_mtime < cutoff:
                p.unlink(missing_ok=True)
