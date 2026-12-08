from __future__ import annotations

import json
import os
import random
from collections import defaultdict, deque
from typing import Deque, Dict, List, Optional

import hoshino
from hoshino import Service, priv
from hoshino.typing import CQEvent
from hoshino.util import FreqLimiter

from . import _curator

sv = Service(
    "hiumsentences",
    enable_on_default=True,
    visible=True,
    help_=(
        "[网抑云时间] 来点网抑云语录\n"
        "[更新网抑云 / 刷新网抑云] 管理员手动刷新网易云热评活词库"
    ),
)

_time_limit = 5
_lmt = FreqLimiter(_time_limit)

_LIVE_WEIGHT = 0.75
_RECENT_WINDOW = 15
_recent_sent: Dict[int, Deque[str]] = defaultdict(lambda: deque(maxlen=_RECENT_WINDOW))

_NT_WORDS_PATH = os.path.join(os.path.dirname(__file__), "nt_words.json")
_nt_words_cache: Optional[List[str]] = None


def _load_nt_words() -> List[str]:
    global _nt_words_cache
    if _nt_words_cache is not None:
        return _nt_words_cache
    if not os.path.exists(_NT_WORDS_PATH):
        hoshino.logger.error("目录下未找到网抑云语录 nt_words.json")
        return []
    try:
        with open(_NT_WORDS_PATH, "r", encoding="utf-8") as dump_f:
            words = json.load(dump_f)
        items = [
            v["text"].strip()
            for v in words.values()
            if isinstance(v, dict) and isinstance(v.get("text"), str) and v["text"].strip()
        ]
        _nt_words_cache = items
        return items
    except Exception as e:
        hoshino.logger.error(f"读取网抑云语录时发生错误 {type(e)}: {e}")
        return []


def _pick_non_recent(pool: List[str], recent: Deque[str]) -> Optional[str]:
    if not pool:
        return None
    recent_set = set(recent)
    candidates = [s for s in pool if s not in recent_set]
    return random.choice(candidates) if candidates else random.choice(pool)


def get_nt_words(group_id: Optional[int] = None) -> Optional[str]:
    live_quotes = _curator.load_live_quotes()
    static_quotes = _load_nt_words()

    if live_quotes and static_quotes:
        primary, fallback = (
            (live_quotes, static_quotes)
            if random.random() < _LIVE_WEIGHT
            else (static_quotes, live_quotes)
        )
    elif live_quotes:
        primary, fallback = live_quotes, []
    else:
        primary, fallback = static_quotes, []

    recent = _recent_sent[int(group_id)] if group_id is not None else deque()
    chosen = _pick_non_recent(primary, recent) or _pick_non_recent(fallback, recent)
    if chosen and group_id is not None:
        recent.append(chosen)
    return chosen


@sv.on_keyword(("上号", "生而为人", "生不出人", "网抑云", "已黑化", "到点了"))
async def net_ease_cloud_word(bot, ev: CQEvent):
    gid = ev.group_id
    if not _lmt.check(gid):
        # 冲太多...哦不是, 抑郁太多对身体不好
        return
    _lmt.start_cd(gid)
    nt_word = get_nt_words(group_id=gid)
    if not nt_word:
        return
    await bot.send(ev, nt_word)


@sv.on_fullmatch(("更新网抑云", "刷新网抑云"))
async def cmd_refresh_emo_quotes(bot, ev: CQEvent):
    if not priv.check_priv(ev, priv.SUPERUSER):
        return
    await bot.send(ev, "正在从网易云抓取精选伤感热评，请稍候…")
    try:
        count = await _curator.refresh_live_quotes()
    except Exception as exc:
        hoshino.logger.error(f"[hiumsentences] 刷新活词库失败: {exc}")
        await bot.send(ev, f"刷新失败：{exc}")
        return

    if count > 0:
        await bot.send(ev, f"网抑云活词库刷新完成，共收录 {count} 条精选热评。")
    else:
        await bot.send(ev, "本次未能抓取到有效热评，已保留原有词库。")


@sv.scheduled_job("cron", day_of_week="sun", hour="04", minute="00")
async def scheduled_refresh_emo_quotes():
    try:
        count = await _curator.refresh_live_quotes()
        hoshino.logger.info(f"[hiumsentences] 周日例行保鲜完成，共收录 {count} 条热评")
    except Exception as exc:
        hoshino.logger.warning(f"[hiumsentences] 周日例行保鲜失败: {exc}")
