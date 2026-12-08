# -*- coding: utf-8 -*-
"""Kyoka (XCW) & Kyaru (凯留) voice box plugin for HoshinoBot."""
from __future__ import annotations

import base64
import random
from collections import deque
from typing import Deque, Dict, List, Optional

from hoshino import Service, priv
from hoshino.typing import CQEvent, HoshinoBot, MessageSegment
from hoshino.util import FreqLimiter

from ._fetcher import VOICES_DIR, load_catalog, refresh_voice_catalog

SV_HELP = """【镜华 (XCW) & 凯留语音盒】
- [骂我 / 镜华骂我 / xcw骂我 / 变态 / hentai] 镜华傲娇/骂人短语音
- [xcw / 镜华语音 / 小仓唯] 随机镜华语音
- [凯留语音 / 凯露语音 / 凯留骂我 / 黑猫语音 / 来句语音] 随机凯留原声语音
- [语音统计] 查看已缓存语音数量
- [更新语音库] 重新同步 BWIKI 语音库（仅管理员）""".strip()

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
    prefer_tag: Optional[str] = None,
) -> Optional[dict]:
    voices = load_catalog()
    if not voices:
        return None

    pool = [v for v in voices if (chara is None or v.get("chara") == chara)]
    if not pool:
        pool = voices

    if prefer_tag:
        tagged = [v for v in pool if prefer_tag in (v.get("tags") or [])]
        if tagged:
            pool = tagged

    recent = _get_recent(gid)
    fresh = [v for v in pool if v.get("id") not in recent]
    chosen = random.choice(fresh if fresh else pool)
    recent.append(str(chosen.get("id") or ""))
    return chosen


async def _send_voice(
    bot: HoshinoBot,
    ev: CQEvent,
    chara: Optional[str] = None,
    prefer_tag: Optional[str] = None,
) -> None:
    gid = int(getattr(ev, "group_id", 0) or getattr(ev, "user_id", 0) or 0)
    if not _cd.check(gid):
        return
    _cd.start_cd(gid)

    item = _pick_voice(gid, chara=chara, prefer_tag=prefer_tag)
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
        chara_label = "镜华" if item.get("chara") == "kyoka" else "凯留"
        await bot.send(ev, f"[{chara_label}] {item.get('text', '')}")


@sv.on_fullmatch(("骂我", "镜华骂我", "xcw骂我", "XCW骂我", "变态", "hentai", "Hentai", "HENTAI"))
async def cmd_kyoka_scold(bot: HoshinoBot, ev: CQEvent):
    await _send_voice(bot, ev, chara="kyoka", prefer_tag="scold")


@sv.on_fullmatch(("xcw", "XCW", "镜华语音", "小仓唯", "镜华"))
async def cmd_kyoka_any(bot: HoshinoBot, ev: CQEvent):
    await _send_voice(bot, ev, chara="kyoka", prefer_tag=None)


@sv.on_fullmatch(("凯留骂我", "凯露骂我", "黑猫骂我"))
async def cmd_kyaru_scold(bot: HoshinoBot, ev: CQEvent):
    await _send_voice(bot, ev, chara="kyaru", prefer_tag="scold")


@sv.on_fullmatch(("凯留语音", "凯露语音", "黑猫语音", "臭鼬语音", "凯留", "来句语音"))
async def cmd_kyaru_any(bot: HoshinoBot, ev: CQEvent):
    await _send_voice(bot, ev, chara="kyaru", prefer_tag=None)


@sv.on_fullmatch(("语音统计", "语音列表"))
async def cmd_voice_stats(bot: HoshinoBot, ev: CQEvent):
    voices = load_catalog()
    k_cnt = sum(1 for v in voices if v.get("chara") == "kyoka")
    c_cnt = sum(1 for v in voices if v.get("chara") == "kyaru")
    await bot.send(ev, f"🎙️ 语音盒已就绪：镜华 (XCW) {k_cnt} 条 · 凯留 {c_cnt} 条（共 {len(voices)} 条）")


@sv.on_fullmatch(("更新语音库", "刷新语音库"))
async def cmd_refresh_voices(bot: HoshinoBot, ev: CQEvent):
    if not priv.check_priv(ev, priv.ADMIN):
        await bot.send(ev, "仅管理员可刷新语音库哦~")
        return
    await bot.send(ev, "正在从 BWIKI 同步镜华 & 凯留语音库，请稍候...")
    counts = await refresh_voice_catalog()
    await bot.send(
        ev,
        f"语音库更新完成！镜华 {counts.get('kyoka', 0)} 条 · 凯留 {counts.get('kyaru', 0)} 条。",
    )
