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
    CQ_SEGMENT_RE,
    CQ_VOLATILE_PARAMS,
    DAILY_EMOJI_LIMIT,
    DAILY_SPEAK_LIMIT,
    DAILY_VOICE_LIMIT,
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
    QUOTE_RECENT_MEMORY_SIZE,
    QUOTE_SAMPLE_USERS,
    REPEAT_MAX_PROB,
    REPEAT_MIN_STREAK,
    REPEAT_STREAK_PROBS,
    SPEAK_COOLDOWN_SECONDS,
    URL_RE,
    VOICE_COOLDOWN_SECONDS,
    VOICE_EASTER_EGG_PROB,
    VOICE_KEYWORD_RULES,
)

CN_TZ = timezone(timedelta(hours=8))


def _today_key(now: float) -> str:
    return datetime.fromtimestamp(now, tz=CN_TZ).strftime("%Y-%m-%d")


def _normalize_cq_segment(match: Any) -> str:
    cq_type = match.group(1).lower()
    raw_params = match.group(2)
    if not raw_params:
        return f"[CQ:{cq_type}]"

    kept: List[str] = []
    for item in raw_params.split(","):
        if "=" in item:
            key, _, val = item.partition("=")
            if key.strip().lower() in CQ_VOLATILE_PARAMS:
                continue
            kept.append(f"{key.strip()}={val}")
        elif item:
            kept.append(item)

    if not kept:
        return f"[CQ:{cq_type}]"
    return f"[CQ:{cq_type},{','.join(kept)}]"


def normalize_repeat_fingerprint(raw: str) -> str:
    """Build a stable message fingerprint for streak repeat (supports text, images, faces)."""
    if not raw or not isinstance(raw, str):
        return ""
    text = raw.strip()
    if not text:
        return ""
    if "[CQ:" in text or "[cq:" in text:
        text = CQ_SEGMENT_RE.sub(_normalize_cq_segment, text)
    return text


def _repeat_streak_prob(count: int) -> float:
    if count < REPEAT_MIN_STREAK:
        return 0.0
    return REPEAT_STREAK_PROBS.get(count, REPEAT_MAX_PROB)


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


def match_voice_easter_egg(text: str) -> Optional[str]:
    """Return voice pool key if text matches a high-confidence PCR meme/nickname."""
    for target_key, pattern in VOICE_KEYWORD_RULES:
        if pattern.search(text):
            return target_key
    return None


@dataclass
class VibeDecision:
    """Mutually exclusive interaction decision for a single message."""

    kind: str  # "repeat" | "emoji" | "echo" | "voice"
    text: str = ""
    emoji_id: Optional[int] = None
    reason: str = ""


@dataclass
class GroupVibeState:
    day_key: str = ""
    last_text: str = ""
    last_user_id: int = 0
    repeat_fingerprint: str = ""
    repeat_count: int = 0
    already_repeated: bool = False
    last_emoji_ts: float = 0.0
    last_speak_ts: float = 0.0
    last_voice_ts: float = 0.0
    today_emoji_count: int = 0
    today_speak_count: int = 0
    today_voice_count: int = 0
    recent_quotes: Deque[str] = field(
        default_factory=lambda: deque(maxlen=QUOTE_RECENT_MEMORY_SIZE)
    )

    def ensure_day(self, now: float) -> None:
        key = _today_key(now)
        if self.day_key != key:
            self.day_key = key
            self.today_emoji_count = 0
            self.today_speak_count = 0
            self.today_voice_count = 0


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

        # 0. 经典 ≥3 次连续同消息跟风复读（兼容纯文本与图片/表情，按群严格隔离）
        fingerprint = normalize_repeat_fingerprint(raw_text)
        if not fingerprint:
            state.repeat_fingerprint = ""
            state.repeat_count = 0
            state.already_repeated = False
        elif fingerprint == state.repeat_fingerprint:
            state.repeat_count += 1
        else:
            state.repeat_fingerprint = fingerprint
            state.repeat_count = 1
            state.already_repeated = False

        if state.repeat_count >= REPEAT_MIN_STREAK and not state.already_repeated:
            if rand.random() < _repeat_streak_prob(state.repeat_count):
                state.already_repeated = True
                clean_for_mem = normalize_and_validate_text(raw_text)
                state.last_text = clean_for_mem or ""
                state.last_user_id = int(user_id) if clean_for_mem else 0
                return VibeDecision(
                    kind="repeat",
                    text=raw_text,
                    reason=f"streak_repeat:{state.repeat_count}",
                )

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
        voice_ready = (
            speak_ready
            and (ts - state.last_voice_ts) >= VOICE_COOLDOWN_SECONDS
            and state.today_voice_count < DAILY_VOICE_LIMIT
        )

        # 1. 极低频 PCR 语音彩蛋（4% 概率 + 30 分钟冷却 + 每日上限 3 次）
        if voice_ready:
            target_key = match_voice_easter_egg(text)
            if target_key and rand.random() < VOICE_EASTER_EGG_PROB:
                return VibeDecision(
                    kind="voice",
                    text=target_key,
                    reason=f"voice_egg:{target_key}",
                )

        # 2. 连续 2 人同短句轻复读
        if is_consecutive_repeat and speak_ready and not state.already_repeated:
            if rand.random() < ECHO_CONSECUTIVE_PROB:
                return VibeDecision(kind="echo", text=text, reason="consecutive_echo")

        # 3. 情绪关键词贴表情 / 普通短句随机贴表情
        if emoji_ready:
            matched = match_emotion_emojis(text)
            if matched is not None:
                label, emojis = matched
                if rand.random() < EMOJI_EMOTION_PROB:
                    return VibeDecision(
                        kind="emoji",
                        emoji_id=rand.choice(emojis),
                        reason=f"emotion:{label}",
                    )
            else:
                if rand.random() < EMOJI_RANDOM_PROB:
                    return VibeDecision(
                        kind="emoji",
                        emoji_id=rand.choice(DEFAULT_EMOJI_POOL),
                        reason="random_emoji",
                    )

        # 4. 单人轻复读（已关闭近 3 天历史短句插嘴，避免“伪人感”）
        if speak_ready and not is_consecutive_repeat and not state.already_repeated:
            if rand.random() < ECHO_SINGLE_PROB:
                return VibeDecision(kind="echo", text=text, reason="single_echo")
            # --- 已停用：近 3 天群友短句随机插嘴（群友反馈太伪人） ---
            # if roll < ECHO_SINGLE_PROB + QUOTE_PROB:
            #     return VibeDecision(kind="quote", text=text, reason="recent_quote")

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

    def mark_voice_sent(
        self,
        group_id: int,
        now: Optional[float] = None,
    ) -> None:
        ts = time.time() if now is None else float(now)
        state = self._get_state(group_id, ts)
        state.last_speak_ts = ts
        state.last_voice_ts = ts
        state.today_speak_count += 1
        state.today_voice_count += 1

    def get_recent_quotes(self, group_id: int) -> Tuple[str, ...]:
        state = self._states.get(int(group_id))
        if state is None:
            return ()
        return tuple(state.recent_quotes)

    def get_status(self, group_id: int, now: Optional[float] = None) -> Dict[str, Any]:
        ts = time.time() if now is None else float(now)
        state = self._get_state(group_id, ts)
        emoji_cd = max(0, int(EMOJI_COOLDOWN_SECONDS - (ts - state.last_emoji_ts))) if state.last_emoji_ts else 0
        speak_cd = max(0, int(SPEAK_COOLDOWN_SECONDS - (ts - state.last_speak_ts))) if state.last_speak_ts else 0
        voice_cd = max(0, int(VOICE_COOLDOWN_SECONDS - (ts - state.last_voice_ts))) if state.last_voice_ts else 0
        return {
            "day_key": state.day_key,
            "today_emoji_count": state.today_emoji_count,
            "daily_emoji_limit": DAILY_EMOJI_LIMIT,
            "today_speak_count": state.today_speak_count,
            "daily_speak_limit": DAILY_SPEAK_LIMIT,
            "today_voice_count": state.today_voice_count,
            "daily_voice_limit": DAILY_VOICE_LIMIT,
            "emoji_cooldown_left": emoji_cd,
            "speak_cooldown_left": speak_cd,
            "voice_cooldown_left": voice_cd,
        }


def pick_recent_quote(
    group_id: int,
    current_text: str,
    recent_quotes: Iterable[str] = (),
    self_id: int = 0,
    rng: Optional[random.Random] = None,
    chat_history_mod: Any = None,
) -> Optional[str]:
    """Deprecated (disabled to avoid uncanny bot behavior). Kept for backwards compatibility."""
    return None
