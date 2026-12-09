# -*- coding: utf-8 -*-
"""Progressive 4-turn PCR character voice guessing game (reuses xcw voice cache + priconne roster)."""
from __future__ import annotations

import asyncio
import base64
import os
import random
from collections import defaultdict
from typing import Dict, List

from hoshino import Service, util
from hoshino.modules.priconne import chara
from hoshino.modules.xcw._fetcher import VOICES_DIR, load_catalog, resolve_character
from hoshino.typing import CQEvent, MessageSegment as Seg

from .. import _pcr_data
from . import GameMaster

PREPARE_TIME = 3
ONE_TURN_TIME = 12
TURN_NUMBER = 4
DB_PATH = os.path.expanduser("~/.hoshino/pcr_voice_guess.db")

gm = GameMaster(DB_PATH)
_stop_events: Dict[int, asyncio.Event] = {}

sv = Service(
    "pcr-voice-guess",
    bundle="pcr娱乐",
    help_="""[猜语音 / 听音识人] 听语音循序渐进猜 PCR 角色（最多 4 轮，支持黑话昵称抢答）
[猜语音排行] 显示本群猜语音排行榜（前十）""".strip(),
)

_KEY_TO_CID: Dict[str, int] = {
    "kyoka": 1036,
    "kyaru": 1060,
}


def _chara_key_to_cid(chara_key: str) -> int:
    if chara_key in _KEY_TO_CID:
        return _KEY_TO_CID[chara_key]
    if chara_key.startswith("c") and chara_key[1:].isdigit():
        return int(chara_key[1:])
    return chara.UNKNOWN


def _build_hint(cid: int, display_name: str) -> str:
    profile = _pcr_data.CHARA_PROFILE.get(cid)
    if isinstance(profile, dict):
        candidates = [
            (k, v)
            for k, v in profile.items()
            if k not in ("名字", "CV", "cv") and v and str(v).strip() not in ("?", "？", "不明", "未知")
        ]
        if candidates:
            k, v = random.choice(candidates)
            return f"终极提示：名字共 {len(display_name)} 个字，她的「{k}」是 {v}"
    return f"终极提示：她的官方名共 {len(display_name)} 个字，首字是「{display_name[0]}」"


def _pick_game_bundle():
    """Return (chara_key, cid, display_name, [4 voice dicts]) or None."""
    voices = load_catalog()
    by_chara: Dict[str, List[dict]] = defaultdict(list)
    for v in voices:
        ck = str(v.get("chara") or "")
        if not ck or ck == "scold":
            continue
        if "normal" in (v.get("tags") or []):
            by_chara[ck].append(v)

    eligible = [(ck, items) for ck, items in by_chara.items() if len(items) >= TURN_NUMBER]
    if not eligible:
        return None

    ck, items = random.choice(eligible)
    chosen = random.sample(items, TURN_NUMBER)
    cid = _chara_key_to_cid(ck)
    display_name = str(chosen[0].get("chara_name") or "").strip()
    if not display_name and cid != chara.UNKNOWN:
        display_name = chara.fromid(cid).name
    return ck, cid, display_name or ck, chosen


async def _send_clip(bot, ev: CQEvent, item: dict) -> bool:
    audio_path = VOICES_DIR / str(item["file"])
    try:
        raw = audio_path.read_bytes()
        b64 = base64.b64encode(raw).decode("ascii")
        await bot.send(ev, Seg.record(f"base64://{b64}"))
        return True
    except Exception as exc:
        sv.logger.warning("voice_guess send failed (%s): %s", audio_path.name, exc)
        return False


@sv.on_fullmatch(("猜语音排行", "猜语音排名", "猜语音排行榜", "猜语音群排行"))
async def voice_guess_group_ranking(bot, ev: CQEvent):
    ranking = gm.db.get_ranking(ev.group_id)
    if not ranking:
        await bot.send(ev, "本群还没有猜语音记录哦，发「猜语音」来开一局吧~")
        return
    msg = ["【猜语音小游戏排行榜】"]
    for i, item in enumerate(ranking):
        uid, count = item
        try:
            m = await bot.get_group_member_info(self_id=ev.self_id, group_id=ev.group_id, user_id=uid)
            name = util.filt_message(m.get("card") or "") or util.filt_message(m.get("nickname") or "") or str(uid)
        except Exception:
            name = str(uid)
        msg.append(f"第{i + 1}名：{name} 猜对{count}次")
    await bot.send(ev, "\n".join(msg))


@sv.on_fullmatch(("猜语音", "听音识人"))
async def voice_guess(bot, ev: CQEvent):
    gid = ev.group_id
    if gm.is_playing(gid):
        await bot.finish(ev, "猜语音仍在进行中，直接发角色名或昵称抢答即可~")

    bundle = _pick_game_bundle()
    if not bundle:
        await bot.finish(ev, "语音库中暂无足够的角色语音，请管理员先执行「更新语音库」哦~")

    chara_key, cid, display_name, clips = bundle
    stop_evt = asyncio.Event()
    _stop_events[gid] = stop_evt

    try:
        with gm.start_game(gid) as game:
            game.answer = chara_key
            game.answer_cid = cid
            game.answer_name = display_name
            game.last_text = ""

            await bot.send(
                ev,
                f"🎙️ {PREPARE_TIME} 秒后开始猜语音！每隔 {ONE_TURN_TIME} 秒播放同一位角色的 1 句语音（共 {TURN_NUMBER} 轮），随时发角色名或黑话昵称抢答~",
            )
            try:
                await asyncio.wait_for(stop_evt.wait(), timeout=PREPARE_TIME)
                return
            except asyncio.TimeoutError:
                pass

            for idx, clip in enumerate(clips, 1):
                if game.winner:
                    return
                game.last_text = str(clip.get("text") or "")
                if idx == TURN_NUMBER:
                    hint = _build_hint(cid, display_name)
                    await bot.send(ev, f"🎧 语音 {idx}/{TURN_NUMBER}（最后一轮！）\n{hint}")
                else:
                    await bot.send(ev, f"🎧 语音 {idx}/{TURN_NUMBER}：")
                await _send_clip(bot, ev, clip)

                try:
                    await asyncio.wait_for(stop_evt.wait(), timeout=ONE_TURN_TIME)
                    return
                except asyncio.TimeoutError:
                    pass

            if game.winner:
                return

        icon = ""
        if cid != chara.UNKNOWN:
            try:
                icon = f" {await chara.fromid(cid).get_icon_cqcode()}"
            except Exception:
                icon = ""
        last_line = f"\n最后一句台词：「{clips[-1].get('text', '')}」" if clips[-1].get("text") else ""
        await bot.send(ev, f"时间到~ 正确答案是：{display_name}{icon}{last_line}\n很遗憾，本轮没有人答对！")
    finally:
        _stop_events.pop(gid, None)


@sv.on_message("group")
async def on_input_voice_guess(bot, ev: CQEvent):
    gid = ev.group_id
    game = gm.get_game(gid)
    if not game or game.winner:
        return

    text = ev.message.extract_plain_text().strip()
    if not text or len(text) > 20:
        return

    info = resolve_character(text, min_score=61)
    if not info or info["chara_key"] != game.answer:
        return

    game.winner = ev.user_id
    n = game.record()
    stop_evt = _stop_events.get(gid)
    if stop_evt:
        stop_evt.set()

    cid = getattr(game, "answer_cid", chara.UNKNOWN)
    display_name = getattr(game, "answer_name", info["display_name"])
    icon = ""
    if cid != chara.UNKNOWN:
        try:
            icon = f"{await chara.fromid(cid).get_icon_cqcode()}"
        except Exception:
            icon = ""

    last_text = getattr(game, "last_text", "")
    line_hint = f"\n刚才那句台词：「{last_text}」" if last_text else ""
    msg = (
        f"🎉 正确答案是：{display_name}{icon}\n"
        f"{Seg.at(ev.user_id)} 听出来了！已累计猜对 {n} 次~{line_hint}"
    )
    await bot.send(ev, msg)
