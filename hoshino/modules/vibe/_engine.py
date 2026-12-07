"""Core filtering, state tracking, and interaction decision engine for vibe."""
from __future__ import annotations

import random
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Deque, Dict, Iterable, List, Optional, Sequence, Tuple

from ._config import (
    COMMAND_KEYWORD_RE,
    COMMAND_PREFIX_RE,
    CQ_CODE_RE,
    DAILY_EMOJI_LIMIT,
    DAILY_SPEAK_LIMIT,
    DEFAULT_EMOJI_POOL,
    ECHO_CONSECUTIVE_PROB,
    ECHO_SINGLE_PROB,
    EMOJI_COOLDOWN_SECONDS,
    EMOJI_EMOTION_PROB,
    EMOJI_RANDOM_PROB,
    EMOTION_EMOJI_RULES,
    MSG_MAX_LEN,
    MSG_MIN_LEN,
    PURE_DIGIT_OR_SYMBOL_RE,
    QUOTE_ACTIVE_USER_LIMIT,
    QUOTE_LOOKBACK_HOURS,
    QUOTE_MAX_LEN,
    QUOTE_MIN_LEN,
    QUOTE_PER_USER_MSG_LIMIT,
    QUOTE_PROB,
    QUOTE_RECENT_MEMORY_SIZE,
    QUOTE_SAMPLE_USERS,
    SPEAK_COOLDOWN_SECONDS,
    URL_RE,
)

CN_TZ = timezone(timedelta(hours=8))


def _today_key(now: float) -> str:
    return datetime.fromtimestamp(now, tz=CN_TZ).strftime("%Y-%m-%d")


def normalize_and_validate_text(
    raw: str,
    min_len: int = MSG_MIN_LEN,
    max_len: int = MSG_MAX_LEN,
) -> Optional[str]:
    """Validate and normalize a short clean text message; return None if ineligible."""
    if not raw or not isinstance(raw, str):
        return None
    if CQ_CODE_RE.search(raw) or URL_RE.search(raw):
        return None

    text = raw.strip()
    if not text or "\n" in text or "\r" in text:
        return None
    if len(text) < min_len or len(text) > max_len:
        return None
    if PURE_DIGIT_OR_SYMBOL_RE.match(text):
        return None
    if COMMAND_PREFIX_RE.match(text):
        return None
    if COMMAND_KEYWORD_RE.search(text):
        return None
    return text


def match_emotion_emojis(text: str) -> Optional[Tuple[str, Tuple[int, ...]]]:
    """Return (emotion_label, emoji_ids) if text matches an emotion rule."""
    for label, pattern, emojis in EMOTION_EMOJI_RULES:
        if pattern.search(text):
            return label, emojis
    return None


@dataclass
class VibeDecision:
    """Mutually exclusive interaction decision for a single message."""

    kind: str  # "emoji" | "echo" | "quote"
    text: str = ""
    emoji_id: Optional[int] = None
    reason: str = ""


@dataclass
class GroupVibeState:
    day_key: str = ""
    last_text: str = ""
    last_user_id: int = 0
    last_emoji_ts: float = 0.0
    last_speak_ts: float = 0.0
    today_emoji_count: int = 0
    today_speak_count: int = 0
    recent_quotes: Deque[str] = field(
        default_factory=lambda: deque(maxlen=QUOTE_RECENT_MEMORY_SIZE)
    )

    def ensure_day(self, now: float) -> None:
        key = _today_key(now)
        if self.day_key != key:
            self.day_key = key
            self.today_emoji_count = 0
            self.today_speak_count = 0


class VibeEngine:
    """Per-group cooldown, daily quota, streak memory, and action arbitration."""

    def __init__(self) -> None:
        self._states: Dict[int, GroupVibeState] = {}

    def _get_state(self, group_id: int, now: float) -> GroupVibeState:
        gid = int(group_id)
        state = self._states.get(gid)
        if state is None:
            state = GroupVibeState(day_key=_today_key(now))
            self._states[gid] = state
        else:
            state.ensure_day(now)
        return state

    def decide_action(
        self,
        group_id: int,
        user_id: int,
        raw_text: str,
        now: Optional[float] = None,
        rng: Optional[random.Random] = None,
    ) -> Optional[VibeDecision]:
        """Evaluate one incoming group message and return at most one action."""
        ts = time.time() if now is None else float(now)
        rand = rng if rng is not None else random
        state = self._get_state(group_id, ts)

        text = normalize_and_validate_text(raw_text)
        if text is None:
            state.last_text = ""
            state.last_user_id = 0
            return None

        uid = int(user_id)
        is_consecutive_repeat = (
            bool(state.last_text)
            and state.last_text == text
            and state.last_user_id != 0
            and state.last_user_id != uid
        )
        state.last_text = text
        state.last_user_id = uid

        emoji_ready = (
            (ts - state.last_emoji_ts) >= EMOJI_COOLDOWN_SECONDS
            and state.today_emoji_count < DAILY_EMOJI_LIMIT
        )
        speak_ready = (
            (ts - state.last_speak_ts) >= SPEAK_COOLDOWN_SECONDS
            and state.today_speak_count < DAILY_SPEAK_LIMIT
        )

        # 1. 连续 2 人发同一句短句：优先小概率轻复读（人类的本质 +1）
        if is_consecutive_repeat and speak_ready:
            if rand.random() < ECHO_CONSECUTIVE_PROB:
                return VibeDecision(kind="echo", text=text, reason="consecutive_echo")

        # 2. 贴表情回应（独立冷却，互斥）
        if emoji_ready:
            matched = match_emotion_emojis(text)
            if matched is not None:
                label, pool = matched
                if rand.random() < EMOJI_EMOTION_PROB:
                    return VibeDecision(
                        kind="emoji",
                        text=text,
                        emoji_id=rand.choice(pool),
                        reason=f"emotion:{label}",
                    )
            else:
                if rand.random() < EMOJI_RANDOM_PROB:
                    return VibeDecision(
                        kind="emoji",
                        text=text,
                        emoji_id=rand.choice(DEFAULT_EMOJI_POOL),
                        reason="random_emoji",
                    )

        # 3. 单人轻复读 或 近 3 天群友短句插嘴（共享说话冷却与每日上限，互斥）
        if speak_ready:
            roll = rand.random()
            if not is_consecutive_repeat:
                if roll < ECHO_SINGLE_PROB:
                    return VibeDecision(kind="echo", text=text, reason="single_echo")
                if roll < ECHO_SINGLE_PROB + QUOTE_PROB:
                    return VibeDecision(kind="quote", text=text, reason="recent_quote")
            else:
                if roll < QUOTE_PROB:
                    return VibeDecision(kind="quote", text=text, reason="recent_quote")

        return None

    def mark_emoji_result(
        self,
        group_id: int,
        success: bool,
        now: Optional[float] = None,
    ) -> None:
        ts = time.time() if now is None else float(now)
        state = self._get_state(group_id, ts)
        state.last_emoji_ts = ts
        if success:
            state.today_emoji_count += 1

    def mark_speak_sent(
        self,
        group_id: int,
        now: Optional[float] = None,
        quote_text: Optional[str] = None,
    ) -> None:
        ts = time.time() if now is None else float(now)
        state = self._get_state(group_id, ts)
        state.last_speak_ts = ts
        state.today_speak_count += 1
        if quote_text:
            state.recent_quotes.append(quote_text)

    def get_recent_quotes(self, group_id: int) -> Tuple[str, ...]:
        state = self._states.get(int(group_id))
        if state is None:
            return ()
        return tuple(state.recent_quotes)

    def get_status(self, group_id: int, now: Optional[float] = None) -> Dict[str, Any]:
        ts = time.time() if now is None else float(now)
        state = self._get_state(group_id, ts)
        emoji_cd = max(0, int(EMOJI_COOLDOWN_SECONDS - (ts - state.last_emoji_ts)))
        speak_cd = max(0, int(SPEAK_COOLDOWN_SECONDS - (ts - state.last_speak_ts)))
        return {
            "day_key": state.day_key,
            "today_emoji_count": state.today_emoji_count,
            "daily_emoji_limit": DAILY_EMOJI_LIMIT,
            "today_speak_count": state.today_speak_count,
            "daily_speak_limit": DAILY_SPEAK_LIMIT,
            "emoji_cooldown_left": emoji_cd,
            "speak_cooldown_left": speak_cd,
        }


def pick_recent_quote(
    group_id: int,
    current_text: str,
    recent_quotes: Iterable[str] = (),
    self_id: int = 0,
    rng: Optional[random.Random] = None,
    chat_history_mod: Any = None,
) -> Optional[str]:
    """Synchronously query recent 3-day group messages and pick one clean quote.

    Intended to be executed inside ``asyncio.to_thread``.
    """
    if chat_history_mod is None:
        from hoshino.util import chat_history as chat_history_mod

    rand = rng if rng is not None else random
    exclude_ids: Sequence[int] = (int(self_id),) if self_id else ()
    users = chat_history_mod.get_active_users(
        group_id=int(group_id),
        hours=QUOTE_LOOKBACK_HOURS,
        min_messages=1,
        limit=QUOTE_ACTIVE_USER_LIMIT,
        exclude_user_ids=exclude_ids,
    )
    if not users:
        return None

    user_list = list(users)
    rand.shuffle(user_list)
    sampled_users = user_list[:QUOTE_SAMPLE_USERS]

    blocked = set(recent_quotes)
    blocked.add(current_text)

    candidates: List[str] = []
    seen = set()
    for user in sampled_users:
        uid = int(user["user_id"])
        msgs = chat_history_mod.get_user_recent_messages(
            group_id=int(group_id),
            user_id=uid,
            hours=QUOTE_LOOKBACK_HOURS,
            limit=QUOTE_PER_USER_MSG_LIMIT,
            min_len=QUOTE_MIN_LEN,
            max_len=QUOTE_MAX_LEN,
        )
        for msg in msgs:
            cleaned = normalize_and_validate_text(
                msg, min_len=QUOTE_MIN_LEN, max_len=QUOTE_MAX_LEN
            )
            if not cleaned or cleaned in blocked or cleaned in seen:
                continue
            seen.add(cleaned)
            candidates.append(cleaned)

    if not candidates:
        return None
    return rand.choice(candidates)
