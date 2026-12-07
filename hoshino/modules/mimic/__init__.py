import asyncio
import base64
import os
import random
import time
from datetime import datetime
from typing import List, Optional, Tuple
from zoneinfo import ZoneInfo

import httpx
import hoshino
from hoshino import Service, priv

from . import store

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
MIMIC_REPLY_MAX = 3
MIMIC_REPLY_COOLDOWN_SEC = 180
MIMIC_REPLY_PROB = 0.35

DATA_DIR = os.path.join(os.path.dirname(__file__), "data")
ORIGINAL_AVATAR_PATH = os.path.join(DATA_DIR, "original_avatar.jpg")

BUSTED_LINES = [
    "呜哇！被 {name} 本尊当场抓包了！快逃，变回凯留——",
    "糟了！{name} 发现我偷了他的头！还给你还给你，凯留溜了~",
    "咕——居然被 {name} 识破了！下次一定藏得更好！",
]

TAUNT_LINES = [
    "看什么看，我才是本尊！他那个才是冒牌货！",
    "别艾特了，我就是本人，刚换了台新手机而已。",
    "哼，区区幻觉罢了，我才是货真价实的本尊！",
    "什么凯留？不认识，我一直都是群里的老实人。",
]

CMD_PREFIXES = (
    "/",
    ".",
    "!",
    "！",
    "#",
    "夺舍",
    "解除夺舍",
    "护头",
    "开启",
    "禁用",
    "lssv",
    "help",
    "帮助",
    "重载插件",
    "模块列表",
    "重启bot",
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


async def _pick_active_target(
    bot, self_id: int, group_id: int, now_ts: Optional[int] = None
) -> Optional[int]:
    now = now_ts if now_ts is not None else int(time.time())
    shielded = store.get_shielded_users(group_id)
    recent_mimicked = store.get_recent_mimicked_users(
        group_id, now - RECENT_MIMIC_AVOID_SEC
    )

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
                line = random.choice(BUSTED_LINES).format(name=st["target_name"])
                await restore_mimic(bot, ev.self_id, announce_text=line)
            else:
                if now - st["last_taunt_at"] >= TAUNT_COOLDOWN_SEC:
                    store.touch_taunt(now)
                    await bot.send(ev, random.choice(TAUNT_LINES))
            return

        if ev.user_id == st["target_user_id"]:
            raw_msg = str(ev.message)
            text = ev.message.extract_plain_text().strip()
            if (
                2 <= len(text) <= 35
                and "[CQ:" not in raw_msg
                and "http" not in text.lower()
                and not text.startswith(CMD_PREFIXES)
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
            f"剩余：{rem // 60}分{rem % 60}秒 | 复读：{st['mimic_replies_used']}/{MIMIC_REPLY_MAX}"
        )
    else:
        lines.append("状态：空闲（凯留本尊）")

    cd_rem = max(0, AUTO_COOLDOWN_SEC - (now - stats["last_auto_at"])) if stats["last_auto_at"] else 0
    lines.append(
        f"今日自动：{stats['auto_count']}/{DAILY_AUTO_LIMIT} | 冷却剩余：{cd_rem // 60}分钟"
    )
    lines.append(f"本群护头人数：{shielded_cnt}")
    await bot.send(ev, "\n".join(lines))
