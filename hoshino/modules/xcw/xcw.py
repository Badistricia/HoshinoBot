# -*- coding: utf-8 -*-
"""Kyoka (XCW) & Kyaru (凯留) voice box + pure tsundere scold pool for HoshinoBot."""
from __future__ import annotations

import base64
import random
from collections import deque
from typing import Deque, Dict, Optional

from hoshino import Service, priv
from hoshino.typing import CQEvent, HoshinoBot, MessageSegment
from hoshino.util import FreqLimiter

from ._fetcher import VOICES_DIR, load_catalog, refresh_voice_catalog

SV_HELP = """【镜华 (XCW) & 凯留语音盒】
- [语音 / 来句语音] 随机播放镜华或凯留普通语音
- [xcw / 镜华语音 / 小仓唯] 随机镜华语音
- [凯留语音 / 凯露语音 / 黑猫语音] 随机凯留语音
- [骂我 / 杂鱼 / 变态 / hentai / baka / 无路赛] 纯正傲娇骂人语音（无路赛/八嘎/变态/凯留怼人）
- [语音统计] 查看已缓存语音数量
- [更新语音库] 重新同步语音库（仅管理员）""".strip()

sv = Service("xcw", enable_on_default=True, bundle="娱乐", help_=SV_HELP)

_cd = FreqLimiter(3)
_recent_by_group: Dict[int, Deque[str]] = {}


def _get_recent(gid: int) -> Deque[str]:
    dq = _recent_by_group.get(gid)
    if dq is None:
        dq = deque(maxlen=10)
        _recent_by_group[gid] = dq
    return dq


def _pick_voice(
    gid: int,
    chara: Optional[str] = None,
    require_tag: Optional[str] = None,
) -> Optional[dict]:
    voices = load_catalog()
    if not voices:
        return None

    pool = voices
    if chara is not None:
        pool = [v for v in pool if v.get("chara") == chara]
    if require_tag is not None:
        tagged = [v for v in pool if require_tag in (v.get("tags") or [])]
        if tagged:
            pool = tagged

    if not pool:
        return None

    recent = _get_recent(gid)
    fresh = [v for v in pool if v.get("id") not in recent]
    chosen = random.choice(fresh if fresh else pool)
    recent.append(str(chosen.get("id") or ""))
    return chosen


async def _send_voice(
    bot: HoshinoBot,
    ev: CQEvent,
    chara: Optional[str] = None,
    require_tag: Optional[str] = None,
) -> None:
    gid = int(getattr(ev, "group_id", 0) or getattr(ev, "user_id", 0) or 0)
    if not _cd.check(gid):
        return
    _cd.start_cd(gid)

    item = _pick_voice(gid, chara=chara, require_tag=require_tag)
    if not item:
        await bot.send(ev, "语音库尚未初始化，请管理员发送「更新语音库」拉取音频哦~")
        return

    audio_path = VOICES_DIR / str(item["file"])
    try:
        raw = audio_path.read_bytes()
        b64 = base64.b64encode(raw).decode("ascii")
        await bot.send(ev, MessageSegment.record(f"base64://{b64}"))
    except Exception as exc:
        sv.logger.warning("xcw voice send failed (%s), fallback to text: %s", audio_path.name, exc)
        await bot.send(ev, f"[语音] {item.get('text', '')}")


@sv.on_fullmatch(("语音", "来句语音", "随机语音"))
async def cmd_normal_any(bot: HoshinoBot, ev: CQEvent):
    await _send_voice(bot, ev, chara=None, require_tag="normal")


@sv.on_fullmatch(("xcw", "XCW", "镜华语音", "小仓唯", "镜华"))
async def cmd_kyoka_any(bot: HoshinoBot, ev: CQEvent):
    await _send_voice(bot, ev, chara="kyoka", require_tag="normal")


@sv.on_fullmatch(("凯留语音", "凯露语音", "黑猫语音", "臭鼬语音", "凯留"))
async def cmd_kyaru_any(bot: HoshinoBot, ev: CQEvent):
    await _send_voice(bot, ev, chara="kyaru", require_tag="normal")


@sv.on_fullmatch(("骂我", "杂鱼", "杂鱼杂鱼", "变态", "hentai", "Hentai", "HENTAI", "baka", "Baka", "BAKA", "无路赛", "吵死了"))
async def cmd_pure_scold(bot: HoshinoBot, ev: CQEvent):
    await _send_voice(bot, ev, chara=None, require_tag="scold")


@sv.on_fullmatch(("语音统计", "语音列表"))
async def cmd_voice_stats(bot: HoshinoBot, ev: CQEvent):
    voices = load_catalog()
    k_cnt = sum(1 for v in voices if v.get("chara") == "kyoka")
    c_cnt = sum(1 for v in voices if v.get("chara") == "kyaru")
    s_cnt = sum(1 for v in voices if "scold" in (v.get("tags") or []))
    await bot.send(
        ev,
        f"🎙️ 语音盒已就绪：普通池 镜华 {k_cnt} 条 · 凯留 {c_cnt} 条｜纯正骂我池 {s_cnt} 条",
    )


@sv.on_fullmatch(("更新语音库", "刷新语音库"))
async def cmd_refresh_voices(bot: HoshinoBot, ev: CQEvent):
    if not priv.check_priv(ev, priv.ADMIN):
        await bot.send(ev, "仅管理员可刷新语音库哦~")
        return
    await bot.send(ev, "正在同步镜华 / 凯留与傲娇骂人语音库，请稍候...")
    counts = await refresh_voice_catalog()
    await bot.send(
        ev,
        f"语音库更新完成！镜华 {counts.get('kyoka', 0)} 条 · 凯留 {counts.get('kyaru', 0)} 条 · 精选骂人短音频 {counts.get('scold_extra', 0)} 条。",
    )
