# -*- coding: utf-8 -*-
"""PCR character voice box (Kyoka/Kyaru mascot + fuzzy character matching & lazy BWIKI fetch)."""
from __future__ import annotations

import base64
import random
from collections import deque
from typing import Deque, Dict, Optional

from hoshino import Service, priv
from hoshino.typing import CQEvent, HoshinoBot, MessageSegment
from hoshino.util import FreqLimiter

from ._fetcher import (
    VOICES_DIR,
    fetch_character_voices,
    load_catalog,
    load_laowu_voices,
    refresh_voice_catalog,
    resolve_character,
)

SV_HELP = """【PCR 角色语音盒 & 老吴语音】
- [语音 / 来句语音] 随机播放已缓存角色语音
- [语音 <角色名/昵称>] 播放指定 PCR 角色语音（如：语音 凯留 / 语音 佩可 / 语音 511，未缓存角色会自动从 BWIKI 现拉）
- [xcw / 镜华语音 / 小仓唯] 随机镜华语音
- [凯留语音 / 凯露语音 / 黑猫语音] 随机凯留语音
- [骂我 / 杂鱼 / 变态 / hentai / baka / 无路赛] 镜华 & 凯留本人骂人/怼人原声
- [老吴 / 叫老吴 / 老吴撼地掌] 随机老吴猫叫原声
- [语音统计 / 语音列表] 查看已缓存角色与语音数量
- [更新语音库] 重新同步热门与看板娘语音库（仅管理员）""".strip()

sv = Service("xcw", enable_on_default=True, bundle="娱乐", help_=SV_HELP)

_cd = FreqLimiter(3)
_recent_by_group: Dict[int, Deque[str]] = {}
_RESERVED_SUBCMDS = {"统计", "列表", "角色"}


def _get_recent(gid: int) -> Deque[str]:
    dq = _recent_by_group.get(gid)
    if dq is None:
        dq = deque(maxlen=12)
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


async def _send_voice_item(bot: HoshinoBot, ev: CQEvent, item: dict) -> None:
    audio_path = VOICES_DIR / str(item["file"])
    try:
        raw = audio_path.read_bytes()
        b64 = base64.b64encode(raw).decode("ascii")
        await bot.send(ev, MessageSegment.record(f"base64://{b64}"))
    except Exception as exc:
        sv.logger.warning("xcw voice send failed (%s), fallback to text: %s", audio_path.name, exc)
        await bot.send(ev, f"[语音] {item.get('text', '')}")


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

    await _send_voice_item(bot, ev, item)


@sv.on_fullmatch("随机语音")
async def cmd_random_voice(bot: HoshinoBot, ev: CQEvent):
    await _send_voice(bot, ev, chara=None, require_tag="normal")


@sv.on_prefix(("语音", "来句语音"))
async def cmd_voice_dispatch(bot: HoshinoBot, ev: CQEvent):
    query = ev.message.extract_plain_text().strip()
    if query in _RESERVED_SUBCMDS:
        return

    if not query:
        await _send_voice(bot, ev, chara=None, require_tag="normal")
        return

    gid = int(getattr(ev, "group_id", 0) or getattr(ev, "user_id", 0) or 0)
    if not _cd.check(gid):
        return
    _cd.start_cd(gid)

    info = resolve_character(query, min_score=61)
    if not info:
        await bot.send(ev, f"没有匹配到「{query}」对应的 PCR 角色哦~")
        return

    chara_key = info["chara_key"]
    display_name = info["display_name"]

    item = _pick_voice(gid, chara=chara_key, require_tag="normal")
    if item:
        await _send_voice_item(bot, ev, item)
        return

    # 本地未缓存该角色，自动从 BWIKI 按需现拉（普通池，不加入骂我池）
    await bot.send(ev, f"本地暂无「{display_name}」的语音，正在从 BWIKI 现拉，稍等几秒哦~")
    saved = await fetch_character_voices(
        chara_key=chara_key,
        display_name=display_name,
        aliases=info["aliases"],
        max_clips=20,
        allow_scold=False,
    )
    if not saved:
        await bot.send(ev, f"BWIKI 上暂未找到「{display_name}」的可用对白语音哦~")
        return

    item = _pick_voice(gid, chara=chara_key, require_tag="normal")
    if item:
        await _send_voice_item(bot, ev, item)


@sv.on_fullmatch(("xcw", "XCW", "镜华语音", "小仓唯", "镜华"))
async def cmd_kyoka_any(bot: HoshinoBot, ev: CQEvent):
    await _send_voice(bot, ev, chara="kyoka", require_tag="normal")


@sv.on_fullmatch(("凯留语音", "凯露语音", "黑猫语音", "臭鼬语音", "凯留"))
async def cmd_kyaru_any(bot: HoshinoBot, ev: CQEvent):
    await _send_voice(bot, ev, chara="kyaru", require_tag="normal")


@sv.on_fullmatch(("骂我", "杂鱼", "杂鱼杂鱼", "变态", "hentai", "Hentai", "HENTAI", "baka", "Baka", "BAKA", "无路赛", "吵死了"))
async def cmd_pure_scold(bot: HoshinoBot, ev: CQEvent):
    await _send_voice(bot, ev, chara=None, require_tag="scold")


@sv.on_fullmatch(("老吴", "叫老吴", "老吴叫", "来声老吴", "老吴撼地掌"))
async def cmd_laowu_voice(bot: HoshinoBot, ev: CQEvent):
    gid = int(getattr(ev, "group_id", 0) or getattr(ev, "user_id", 0) or 0)
    if not _cd.check(gid):
        return
    _cd.start_cd(gid)

    pool = load_laowu_voices()
    if not pool:
        await bot.send(ev, "老吴今天嗓子哑了，音频库暂无文件哦~")
        return

    recent = _get_recent(gid)
    fresh = [v for v in pool if v.get("id") not in recent]
    chosen = random.choice(fresh if fresh else pool)
    recent.append(str(chosen.get("id") or ""))
    await _send_voice_item(bot, ev, chosen)


@sv.on_fullmatch(("语音统计", "语音列表", "语音角色"))
async def cmd_voice_stats(bot: HoshinoBot, ev: CQEvent):
    voices = load_catalog()
    laowu_cnt = len(load_laowu_voices())
    by_chara: Dict[str, int] = {}
    names: Dict[str, str] = {"kyoka": "镜华", "kyaru": "凯露"}
    for v in voices:
        ck = str(v.get("chara") or "")
        if not ck or ck == "scold":
            continue
        by_chara[ck] = by_chara.get(ck, 0) + 1
        if v.get("chara_name"):
            names[ck] = str(v["chara_name"])

    total_normal = sum(by_chara.values())
    s_cnt = sum(1 for v in voices if "scold" in (v.get("tags") or []))
    chara_list = "、".join(names.get(ck, ck) for ck in by_chara.keys())
    await bot.send(
        ev,
        f"🎙️ PCR 语音盒已就绪：共 {len(by_chara)} 位角色 / {total_normal} 条对白｜本家骂我池 {s_cnt} 条｜老吴池 {laowu_cnt} 条\n"
        f"已缓存角色：{chara_list}\n"
        f"💡 发送「语音 角色名」可播放任意角色，发送「老吴」听老吴叫声~",
    )


@sv.on_fullmatch(("更新语音库", "刷新语音库"))
async def cmd_refresh_voices(bot: HoshinoBot, ev: CQEvent):
    if not priv.check_priv(ev, priv.ADMIN):
        await bot.send(ev, "仅管理员可刷新语音库哦~")
        return
    await bot.send(ev, "正在同步镜华 / 凯留及热门 PCR 角色语音库，请稍候...")
    counts = await refresh_voice_catalog(include_hot=True)
    await bot.send(
        ev,
        f"语音库更新完成！镜华 {counts.get('kyoka', 0)} 条 · 凯留 {counts.get('kyaru', 0)} 条"
        f" · 热门角色 {counts.get('hot_charas', 0)} 位（{counts.get('hot_clips', 0)} 条）"
        f" · 本家骂我池 {counts.get('scold', 0)} 条。",
    )
