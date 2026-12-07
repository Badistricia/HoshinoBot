import asyncio
import base64
import json
import os
import random
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

import httpx
import hoshino
from hoshino import Service, priv
from hoshino.typing import MessageSegment

from . import store

try:
    from hoshino.util import chat_history
except Exception:
    chat_history = None

sv_help = (
    "【夺舍 / 百变怪】\n"
    "凯留会偶尔偷偷变成某位活跃群友的样子潜伏在群里！\n"
    "- 护头：开启/关闭免夺舍保护\n"
    "- 夺舍 [@某人]：(超管) 手动触发夺舍\n"
    "- 解除夺舍：(超管) 立即变回凯留\n"
    "- 夺舍状态：(超管) 查看当前夺舍与今日统计"
)
sv = Service("mimic", enable_on_default=False, help_=sv_help)

TZ = ZoneInfo("Asia/Shanghai")
ACTIVE_START_MIN = 11 * 60 + 30
ACTIVE_END_MIN = 23 * 60 + 30
DAILY_AUTO_LIMIT = 2
AUTO_COOLDOWN_SEC = 4 * 3600
AUTO_DURATION_MIN = 25 * 60
AUTO_DURATION_MAX = 45 * 60
MANUAL_DURATION_DEFAULT = 30 * 60
INITIAL_DELAY_SEC = 120

RECENT_ACTIVE_WINDOW_SEC = 86400
RECENT_MIMIC_AVOID_SEC = 3 * 86400
AUTO_TRIGGER_PROB = 0.025

TAUNT_COOLDOWN_SEC = 60
MIMIC_REPLY_MAX = 5
MIMIC_REPLY_COOLDOWN_SEC = 60
MIMIC_REPLY_PROB = 0.55

ROAM_MAX = 5
ROAM_INTERVAL_MIN = 300
ROAM_INTERVAL_MAX = 600
ROAM_MEME_PROB = 0.30
ROAM_MEME_MAX_BYTES = 4 * 1024 * 1024

DATA_DIR = os.path.join(os.path.dirname(__file__), "data")
ORIGINAL_AVATAR_PATH = os.path.join(DATA_DIR, "original_avatar.jpg")

CAUGHT_STAGE1_LINES = [
    "哈——！看什么看！我才是本尊，你这个冒牌货少来碰瓷！💢",
    "嘶哈——！瞪什么瞪！我才是真正的 {name}，再乱艾特小心我哈你！",
]

CAUGHT_STAGE2_LINES = [
    "🐾 亮出虎爪！警告你最后一次，再戳我真要挠人了啊！本尊的事你少管！",
    "（举起小虎爪啪啪拍桌）🐾 哈啊——！都说了我才是本尊，再艾特一下试试？！",
]

TAUNT_LINES = [
    "看什么看，我才是本尊！他那个才是冒牌货！",
    "别艾特了，我就是本人，刚换了台新手机而已。",
    "哼，区区幻觉罢了，我才是货真价实的本尊！",
    "什么凯留？不认识，我一直都是群里的老实人。",
]

_URL_RE = re.compile(r"(?:https?://|www\.)", re.IGNORECASE)
_LONG_DIGITS_RE = re.compile(r"\d{6,}")
_PURE_NUM_RE = re.compile(r"^[\d\s]+$")
_PURE_ALPHA_RE = re.compile(r"^[A-Za-z\s]+$")
_HAS_WORD_CHAR_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")
_CMD_START_RE = re.compile(
    r"^(?:[/\.!！#]|"
    r"人生重开|重开|remake|天气|查天气|日报|周报|词云|"
    r"语录|入典|查语录|看语录|删语录|"
    r"启用|开启|禁用|lssv|help|帮助|"
    r"夺舍|解除夺舍|护头|重载|重启|模块列表|"
    r"今天吃什么|点歌|搜歌|抽签)",
    re.IGNORECASE,
)
_BORING_RE = re.compile(
    r"^(?:好的?|嗯+|哦+|啊+|行|可以|收到|哈哈|草|？+|\?+|1+|6+)$"
)

_mimic_lock = asyncio.Lock()

store.init_db()


def _today_str(now_ts: Optional[int] = None) -> str:
    ts = now_ts if now_ts is not None else int(time.time())
    return datetime.fromtimestamp(ts, TZ).strftime("%Y-%m-%d")


def _is_in_active_window(now_ts: Optional[int] = None) -> bool:
    ts = now_ts if now_ts is not None else int(time.time())
    dt = datetime.fromtimestamp(ts, TZ)
    minutes = dt.hour * 60 + dt.minute
    return ACTIVE_START_MIN <= minutes <= ACTIVE_END_MIN


def _is_good_mimic_text(text: str) -> bool:
    if not text:
        return False
    s = text.strip()
    if len(s) < 3 or len(s) > 32:
        return False
    if "[CQ:" in s:
        return False
    if _URL_RE.search(s):
        return False
    if _LONG_DIGITS_RE.search(s):
        return False
    if _PURE_NUM_RE.match(s) or _PURE_ALPHA_RE.match(s):
        return False
    if not _HAS_WORD_CHAR_RE.search(s):
        return False
    if _CMD_START_RE.match(s):
        return False
    if _BORING_RE.match(s):
        return False
    return True


def _is_valid_image_bytes(data: bytes, content_type: str = "") -> bool:
    if not data or len(data) <= 100 or len(data) > ROAM_MEME_MAX_BYTES:
        return False
    ct = (content_type or "").lower()
    if ct.startswith("image/"):
        return True
    if (
        data.startswith(b"\x89PNG\r\n\x1a\n")
        or data.startswith(b"\xff\xd8\xff")
        or data.startswith((b"GIF87a", b"GIF89a"))
        or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")
        or data.startswith(b"BM")
    ):
        return True
    return False


async def _download_meme_b64(url: str) -> Optional[str]:
    if not url or not isinstance(url, str):
        return None
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            resp = await client.get(url)
            if resp.status_code != 200:
                return None
            if not _is_valid_image_bytes(
                resp.content, resp.headers.get("content-type", "")
            ):
                return None
            return base64.b64encode(resp.content).decode("ascii")
    except Exception:
        return None


async def _fetch_avatar_b64(uid: int) -> Optional[str]:
    url = f"http://q1.qlogo.cn/g?b=qq&nk={int(uid)}&s=640"
    try:
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            resp = await client.get(url)
            if resp.status_code == 200 and len(resp.content) > 100:
                return base64.b64encode(resp.content).decode("ascii")
            sv.logger.warning(
                f"[mimic] fetch avatar failed for {uid}: status={resp.status_code}, size={len(resp.content)}"
            )
    except Exception as e:
        sv.logger.warning(f"[mimic] fetch avatar error for {uid}: {e}")
    return None


async def _ensure_original_avatar(self_id: int) -> Optional[str]:
    if os.path.isfile(ORIGINAL_AVATAR_PATH) and os.path.getsize(ORIGINAL_AVATAR_PATH) > 100:
        try:
            with open(ORIGINAL_AVATAR_PATH, "rb") as f:
                return base64.b64encode(f.read()).decode("ascii")
        except Exception as e:
            sv.logger.warning(f"[mimic] read original avatar failed: {e}")

    b64 = await _fetch_avatar_b64(self_id)
    if not b64:
        return None
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(ORIGINAL_AVATAR_PATH, "wb") as f:
            f.write(base64.b64decode(b64))
    except Exception as e:
        sv.logger.warning(f"[mimic] save original avatar failed: {e}")
    return b64


async def start_mimic(
    bot,
    self_id: int,
    group_id: int,
    target_uid: int,
    duration_sec: Optional[int] = None,
    is_auto: bool = True,
) -> Tuple[bool, str]:
    async with _mimic_lock:
        st = store.get_active_state()
        if st["is_active"]:
            return False, "当前正在夺舍中"

        orig_b64 = await _ensure_original_avatar(self_id)
        if not orig_b64:
            return False, "备份凯留原头像失败，取消夺舍"

        original_card = ""
        try:
            bot_info = await bot.get_group_member_info(
                self_id=self_id, group_id=group_id, user_id=self_id
            )
            original_card = (bot_info.get("card") or "").strip()
        except Exception as e:
            sv.logger.warning(f"[mimic] get bot member info failed: {e}")

        target_name = str(target_uid)
        try:
            target_info = await bot.get_group_member_info(
                self_id=self_id, group_id=group_id, user_id=target_uid
            )
            target_name = (
                target_info.get("card")
                or target_info.get("nickname")
                or str(target_uid)
            ).strip()
        except Exception as e:
            sv.logger.warning(f"[mimic] get target member info failed: {e}")

        target_b64 = await _fetch_avatar_b64(target_uid)
        if not target_b64:
            return False, f"获取目标 {target_name} 头像失败"

        try:
            await bot.call_action(
                "set_qq_avatar", self_id=self_id, file=f"base64://{target_b64}"
            )
        except Exception as e:
            sv.logger.error(f"[mimic] set_qq_avatar failed: {e}")
            return False, f"更换头像失败: {e}"

        try:
            await bot.set_group_card(
                self_id=self_id, group_id=group_id, user_id=self_id, card=target_name
            )
        except Exception as e:
            sv.logger.warning(f"[mimic] set_group_card failed: {e}")

        if duration_sec is None:
            dur = (
                random.randint(AUTO_DURATION_MIN, AUTO_DURATION_MAX)
                if is_auto
                else MANUAL_DURATION_DEFAULT
            )
        else:
            dur = int(duration_sec)

        now = int(time.time())
        expires_at = now + dur
        store.set_active_state(
            group_id=group_id,
            target_user_id=target_uid,
            target_name=target_name,
            original_card=original_card,
            started_at=now,
            expires_at=expires_at,
        )
        store.record_mimic_history(group_id=group_id, user_id=target_uid, now_ts=now)
        if is_auto:
            store.record_auto_trigger(_today_str(now), now)

        sv.logger.info(
            f"[mimic] started mimic in group={group_id} target={target_name}({target_uid}) dur={dur}s auto={is_auto}"
        )
        return True, f"已悄悄夺舍 {target_name}({target_uid})，持续 {dur // 60} 分钟"


async def restore_mimic(
    bot, self_id: int, announce_text: Optional[str] = None
) -> Tuple[bool, str]:
    async with _mimic_lock:
        st = store.get_active_state()
        if not st["is_active"]:
            return False, "当前未处于夺舍状态"

        group_id = st["group_id"]
        target_name = st["target_name"]
        original_card = st["original_card"]

        try:
            if os.path.isfile(ORIGINAL_AVATAR_PATH):
                with open(ORIGINAL_AVATAR_PATH, "rb") as f:
                    orig_b64 = base64.b64encode(f.read()).decode("ascii")
                await bot.call_action(
                    "set_qq_avatar", self_id=self_id, file=f"base64://{orig_b64}"
                )
            else:
                sv.logger.warning("[mimic] original_avatar.jpg missing during restore")
        except Exception as e:
            sv.logger.error(f"[mimic] restore avatar failed: {e}")

        try:
            await bot.set_group_card(
                self_id=self_id,
                group_id=group_id,
                user_id=self_id,
                card=original_card,
            )
        except Exception as e:
            sv.logger.error(f"[mimic] restore group card failed: {e}")

        store.clear_active_state()

        if announce_text:
            try:
                await bot.send_group_msg(
                    self_id=self_id, group_id=group_id, message=announce_text
                )
            except Exception as e:
                sv.logger.warning(f"[mimic] send restore announce failed: {e}")

        sv.logger.info(
            f"[mimic] restored from target={target_name} in group={group_id}"
        )
        return True, f"已解除对 {target_name} 的夺舍，恢复凯留身份~"


def _select_from_candidates(
    candidates: List[int], self_id: int, shielded: set, recent_mimicked: set
) -> Optional[int]:
    eligible = [u for u in candidates if u != self_id and u not in shielded]
    if not eligible:
        return None
    fresh = [u for u in eligible if u not in recent_mimicked]
    pool = fresh if fresh else eligible
    return random.choice(pool)


def _weighted_pick_from_chat_history(
    users: List[Dict[str, Any]],
    self_id: int,
    shielded: set,
    recent_mimicked: set,
) -> Optional[int]:
    eligible = [
        u
        for u in users
        if int(u.get("user_id") or 0) not in shielded
        and int(u.get("user_id") or 0) != self_id
        and int(u.get("user_id") or 0) > 0
    ]
    if not eligible:
        return None
    fresh = [u for u in eligible if int(u["user_id"]) not in recent_mimicked]
    pool = fresh if fresh else eligible
    ids = [int(u["user_id"]) for u in pool]
    weights = [max(1, int(u.get("msg_count") or 1)) ** 0.5 for u in pool]
    return random.choices(ids, weights=weights, k=1)[0]


async def _pick_active_target(
    bot, self_id: int, group_id: int, now_ts: Optional[int] = None
) -> Optional[int]:
    now = now_ts if now_ts is not None else int(time.time())
    shielded = store.get_shielded_users(group_id)
    recent_mimicked = store.get_recent_mimicked_users(
        group_id, now - RECENT_MIMIC_AVOID_SEC
    )

    if chat_history is not None:
        exclude_ids = tuple(set(shielded) | {int(self_id)})
        try:
            active_users = chat_history.get_active_users(
                group_id,
                hours=24,
                min_messages=2,
                limit=30,
                exclude_user_ids=exclude_ids,
            )
            if not active_users:
                active_users = chat_history.get_active_users(
                    group_id,
                    hours=72,
                    min_messages=1,
                    limit=30,
                    exclude_user_ids=exclude_ids,
                )
            picked = _weighted_pick_from_chat_history(
                active_users, self_id, shielded, recent_mimicked
            )
            if picked is not None:
                return picked
        except Exception as e:
            sv.logger.warning(f"[mimic] chat_history.get_active_users failed: {e}")

    recent_rows = store.get_recent_active_users(
        group_id, now - RECENT_ACTIVE_WINDOW_SEC
    )
    if recent_rows:
        picked = _select_from_candidates(
            [int(r["user_id"]) for r in recent_rows],
            self_id,
            shielded,
            recent_mimicked,
        )
        if picked is not None:
            return picked

    try:
        members = await bot.get_group_member_list(self_id=self_id, group_id=group_id)
        sorted_members = sorted(
            members,
            key=lambda m: int(m.get("last_sent_time") or 0),
            reverse=True,
        )
        active_members = [
            int(m["user_id"])
            for m in sorted_members
            if int(m.get("user_id") or 0) != self_id
            and int(m.get("user_id") or 0) not in shielded
            and int(m.get("last_sent_time") or 0) > 0
        ][:12]
        if not active_members:
            active_members = [
                int(m["user_id"])
                for m in sorted_members
                if int(m.get("user_id") or 0) != self_id
                and int(m.get("user_id") or 0) not in shielded
            ][:12]
        return _select_from_candidates(
            active_members, self_id, shielded, recent_mimicked
        )
    except Exception as e:
        sv.logger.warning(f"[mimic] fallback get_group_member_list failed: {e}")
        return None


async def _try_roam_once(
    bot, self_id: int, st: Dict[str, Any], next_ts: int
) -> None:
    if chat_history is None:
        store.record_roam_sent(next_ts, used_text=None, increment_count=False)
        return

    group_id = int(st["group_id"])
    target_uid = int(st["target_user_id"])
    try:
        parsed_used = json.loads(st.get("used_roam_texts_json") or "[]")
        used_texts = set(str(x) for x in parsed_used) if isinstance(parsed_used, list) else set()
    except Exception:
        used_texts = set()

    # 30% 概率尝试发表情包，失败则无缝回退发文本
    if random.random() < ROAM_MEME_PROB:
        meme_urls: List[str] = []
        try:
            meme_urls = list(
                chat_history.get_user_recent_memes(
                    group_id, target_uid, hours=168, limit=15
                )
                or []
            )
        except Exception as e:
            sv.logger.warning(f"[mimic] get_user_recent_memes failed: {e}")

        if meme_urls:
            random.shuffle(meme_urls)
            for url in meme_urls:
                b64 = await _download_meme_b64(url)
                if not b64:
                    continue
                cur = store.get_active_state()
                if not cur["is_active"] or int(cur["group_id"]) != group_id:
                    return
                try:
                    await bot.send_group_msg(
                        self_id=self_id,
                        group_id=group_id,
                        message=MessageSegment.image(f"base64://{b64}"),
                    )
                    store.record_roam_sent(next_ts, used_text=None, increment_count=True)
                    sv.logger.info(
                        f"[mimic] roam sent meme in group={group_id} target={target_uid}"
                    )
                    return
                except Exception as e:
                    sv.logger.warning(f"[mimic] send roam meme failed: {e}")
                    break

    # 发文本
    recent_msgs: List[str] = []
    try:
        recent_msgs = list(
            chat_history.get_user_recent_messages(
                group_id, target_uid, hours=168, limit=50
            )
            or []
        )
    except Exception as e:
        sv.logger.warning(f"[mimic] get_user_recent_messages failed: {e}")

    seen = set()
    candidates: List[str] = []
    for raw in recent_msgs:
        s = (raw or "").strip()
        if not s or s in seen or s in used_texts:
            continue
        if _is_good_mimic_text(s):
            seen.add(s)
            candidates.append(s)

    if candidates:
        chosen = random.choice(candidates)
        cur = store.get_active_state()
        if not cur["is_active"] or int(cur["group_id"]) != group_id:
            return
        try:
            await bot.send_group_msg(
                self_id=self_id, group_id=group_id, message=chosen
            )
            store.record_roam_sent(next_ts, used_text=chosen, increment_count=True)
            sv.logger.info(
                f"[mimic] roam sent text in group={group_id} target={target_uid}"
            )
            return
        except Exception as e:
            sv.logger.warning(f"[mimic] send roam text failed: {e}")

    store.record_roam_sent(next_ts, used_text=None, increment_count=False)


@sv.scheduled_job("interval", seconds=30)
async def _mimic_watchdog():
    try:
        bot = hoshino.get_bot()
        self_ids = list(hoshino.get_self_ids())
    except Exception:
        return
    if not self_ids:
        return

    self_id = int(self_ids[0])
    now = int(time.time())

    # 1. 到期复原 / 重启兜底
    st = store.get_active_state()
    if st["is_active"] and now >= st["expires_at"]:
        await restore_mimic(
            bot,
            self_id,
            announce_text=f"呼，借了 {st['target_name']} 的头玩了一会儿，变回凯留啦~",
        )
        st = store.get_active_state()

    # 1.5 冷不丁自嗨招摇撞骗（文本/表情包）
    if (
        st["is_active"]
        and now < st["expires_at"]
        and st["roam_used"] < ROAM_MAX
        and st["next_roam_at"] > 0
        and now >= st["next_roam_at"]
    ):
        next_ts = now + random.randint(ROAM_INTERVAL_MIN, ROAM_INTERVAL_MAX)
        await _try_roam_once(bot, self_id, st, next_ts)
        st = store.get_active_state()

    # 2. 新启用群 2 分钟首次夺舍
    try:
        enabled_map = await sv.get_enable_groups()
        enabled_gids = set(enabled_map.keys())
    except Exception as e:
        sv.logger.warning(f"[mimic] get_enable_groups failed: {e}")
        return

    for row in store.get_all_group_inits():
        if row["group_id"] not in enabled_gids:
            store.remove_group_init(row["group_id"])

    for gid in enabled_gids:
        store.ensure_group_init(gid, now)

    if st["is_active"]:
        return

    for row in store.get_all_group_inits():
        gid = row["group_id"]
        if (
            gid in enabled_gids
            and row["initial_triggered"] == 0
            and now - row["first_enabled_at"] >= INITIAL_DELAY_SEC
        ):
            target_uid = await _pick_active_target(bot, self_id, gid, now_ts=now)
            if target_uid is None:
                continue
            dur = random.randint(AUTO_DURATION_MIN, AUTO_DURATION_MAX)
            ok, _ = await start_mimic(
                bot, self_id, gid, target_uid, duration_sec=dur, is_auto=False
            )
            if ok:
                store.mark_group_initial_triggered(gid)
            break


@sv.on_message("group")
async def _on_group_msg(bot, ev):
    if not sv.check_enabled(ev.group_id):
        return
    if ev.user_id == ev.self_id:
        return

    now = int(time.time())
    sender = ev.sender or {}
    uname = (sender.get("card") or sender.get("nickname") or str(ev.user_id)).strip()
    store.touch_activity(ev.group_id, ev.user_id, uname, now)

    st = store.get_active_state()
    if st["is_active"]:
        if st["group_id"] != ev.group_id:
            return

        at_bot = any(
            seg.type == "at" and str(seg.data.get("qq")) == str(ev.self_id)
            for seg in ev.message
        )
        if at_bot:
            if ev.user_id == st["target_user_id"]:
                cnt = store.increment_caught_count()
                if cnt == 1:
                    line = random.choice(CAUGHT_STAGE1_LINES).format(
                        name=st["target_name"]
                    )
                    await bot.send(ev, line)
                elif cnt == 2:
                    line = random.choice(CAUGHT_STAGE2_LINES).format(
                        name=st["target_name"]
                    )
                    await bot.send(ev, line)
                else:
                    await restore_mimic(
                        bot,
                        ev.self_id,
                        announce_text=(
                            f"呜呜呜别戳了别戳了！被 {st['target_name']} 本尊连抓三次彻底藏不住了，"
                            "头还你就是了嘛~ 变回凯留！"
                        ),
                    )
            else:
                if now - st["last_taunt_at"] >= TAUNT_COOLDOWN_SEC:
                    store.touch_taunt(now)
                    await bot.send(ev, random.choice(TAUNT_LINES))
            return

        if ev.user_id == st["target_user_id"]:
            raw_msg = str(ev.message)
            text = ev.message.extract_plain_text().strip()
            if (
                "[CQ:" not in raw_msg
                and _is_good_mimic_text(text)
                and st["mimic_replies_used"] < MIMIC_REPLY_MAX
                and now - st["last_mimic_reply_at"] >= MIMIC_REPLY_COOLDOWN_SEC
                and random.random() < MIMIC_REPLY_PROB
            ):
                store.increment_mimic_reply(now)
                await bot.send(ev, text)
        return

    # 未在夺舍状态：检查自动触发条件
    if not _is_in_active_window(now):
        return
    stats = store.get_daily_stats(_today_str(now))
    if stats["auto_count"] >= DAILY_AUTO_LIMIT:
        return
    if now - stats["last_auto_at"] < AUTO_COOLDOWN_SEC:
        return
    if chat_history is not None:
        try:
            if not chat_history.is_group_hot(ev.group_id, minutes=15, min_messages=2):
                return
        except Exception as e:
            sv.logger.warning(f"[mimic] chat_history.is_group_hot failed: {e}")
    if random.random() < AUTO_TRIGGER_PROB:
        target_uid = await _pick_active_target(
            bot, ev.self_id, ev.group_id, now_ts=now
        )
        if target_uid is not None:
            await start_mimic(bot, ev.self_id, ev.group_id, target_uid, is_auto=True)


@sv.on_fullmatch("护头")
async def _cmd_shield(bot, ev):
    enabled = store.toggle_shield(ev.group_id, ev.user_id)
    if enabled:
        await bot.send(ev, "已为你开启【护头】保护，凯留不会夺舍你啦~", at_sender=True)
    else:
        await bot.send(ev, "已关闭【护头】保护，小心凯留随时偷走你的头哦~", at_sender=True)


@sv.on_prefix("夺舍")
async def _cmd_mimic(bot, ev):
    plain = ev.message.extract_plain_text().strip()
    if plain == "状态":
        return
    if not priv.check_priv(ev, priv.SUPERUSER):
        return

    target_uid = None
    for seg in ev.message:
        if seg.type == "at":
            qq = str(seg.data.get("qq", ""))
            if qq.isdigit():
                target_uid = int(qq)
                break

    if target_uid == ev.self_id:
        await bot.send(ev, "不能夺舍自己哦~")
        return

    if target_uid is None:
        target_uid = await _pick_active_target(bot, ev.self_id, ev.group_id)
        if target_uid is None:
            await bot.send(ev, "当前群里没有可夺舍的活跃目标~")
            return

    ok, msg = await start_mimic(
        bot,
        ev.self_id,
        ev.group_id,
        target_uid,
        duration_sec=MANUAL_DURATION_DEFAULT,
        is_auto=False,
    )
    if not ok:
        await bot.send(ev, msg)


@sv.on_fullmatch("解除夺舍")
async def _cmd_restore(bot, ev):
    if not priv.check_priv(ev, priv.SUPERUSER):
        return
    _, msg = await restore_mimic(bot, ev.self_id, announce_text=None)
    await bot.send(ev, msg)


@sv.on_fullmatch("夺舍状态")
async def _cmd_status(bot, ev):
    if not priv.check_priv(ev, priv.SUPERUSER):
        return
    now = int(time.time())
    st = store.get_active_state()
    stats = store.get_daily_stats(_today_str(now))
    shielded_cnt = len(store.get_shielded_users(ev.group_id))

    lines = ["【夺舍状态】"]
    if st["is_active"]:
        rem = max(0, st["expires_at"] - now)
        lines.append(
            f"状态：夺舍中（群 {st['group_id']} -> {st['target_name']}({st['target_user_id']})）"
        )
        lines.append(
            f"剩余：{rem // 60}分{rem % 60}秒 | 复读：{st['mimic_replies_used']}/{MIMIC_REPLY_MAX} | 自嗨：{st['roam_used']}/{ROAM_MAX} | 抓包：{st['caught_count']}/3"
        )
    else:
        lines.append("状态：空闲（凯留本尊）")

    cd_rem = max(0, AUTO_COOLDOWN_SEC - (now - stats["last_auto_at"])) if stats["last_auto_at"] else 0
    lines.append(
        f"今日自动：{stats['auto_count']}/{DAILY_AUTO_LIMIT} | 冷却剩余：{cd_rem // 60}分钟"
    )
    lines.append(f"本群护头人数：{shielded_cnt}")
    await bot.send(ev, "\n".join(lines))
