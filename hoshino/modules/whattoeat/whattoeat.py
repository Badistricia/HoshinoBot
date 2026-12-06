# -*- coding: utf-8 -*-
import base64
import os
import re
from collections import defaultdict, deque

import filetype
import hoshino
from hoshino import R, Service, aiorequests, priv
from hoshino.config import RES_DIR
from hoshino.typing import CQEvent, MessageSegment
from hoshino.util import DailyNumberLimiter

from . import config
from .card_renderer import render_food_card_bytes

sv_help = """
[今天吃什么] / [吃什么] / [吃啥] 按当前时段智能推荐美食
[今天吃什么 3] 盲盒模式，一次推荐 2~4 道备选菜
[早上/中午/下午茶/晚上/夜宵吃什么] 指定餐次推荐（同样支持加数字盲盒）
[吃小吃] / [来点小吃] 推荐解馋小吃
""".strip()

sv = Service(
    name="今天吃什么",
    use_priv=priv.NORMAL,
    manage_priv=priv.ADMIN,
    visible=True,
    enable_on_default=True,
    bundle="娱乐",
    help_=sv_help,
)

_lmt = DailyNumberLimiter(config.DAILY_LIMIT)
imgpath = os.path.join(os.path.expanduser(RES_DIR), "img", "foods")

# 每个群/私聊独立维护最近推荐记录，避免短时间重复
_recent_history = defaultdict(lambda: deque(maxlen=config.RECENT_HISTORY_SIZE))

_EXPLICIT_MEAL_MAP = {
    "早上": "breakfast",
    "早餐": "breakfast",
    "早饭": "breakfast",
    "中午": "lunch",
    "午餐": "lunch",
    "午饭": "lunch",
    "下午茶": "snack",
    "下午": "snack",
    "点心": "snack",
    "小吃": "snack",
    "晚上": "dinner",
    "晚餐": "dinner",
    "晚饭": "dinner",
    "夜宵": "supper",
    "宵夜": "supper",
    "深夜": "supper",
    "大餐": "feast",
    "宴席": "feast",
}


def _resolve_meal_type(prefix: str):
    """根据触发前缀判断餐次；未显式指定时按 Asia/Shanghai 当前时段自动匹配。"""
    auto_meal, now_dt = config.get_meal_period_by_time()
    prefix = (prefix or "").strip()
    if prefix in _EXPLICIT_MEAL_MAP:
        return _EXPLICIT_MEAL_MAP[prefix], now_dt
    return auto_meal, now_dt


def _parse_pick_count(raw_num: str) -> int:
    if not raw_num:
        return 1
    try:
        n = int(raw_num)
    except (TypeError, ValueError):
        return 1
    return max(1, min(config.MAX_MULTI_PICK, n))


def _get_scope_key(ev: CQEvent):
    gid = getattr(ev, "group_id", None)
    if gid:
        return f"g_{gid}"
    return f"u_{ev.user_id}"


def _build_fallback_message(dishes, meal_type: str) -> str:
    """当卡片渲染不可用或关闭时的纯文本 + R.img 优雅降级方案。"""
    meal_name = (config.MEAL_META.get(meal_type) or {}).get("name", "今天")
    if len(dishes) == 1:
        d = dishes[0]
        msg = f"{meal_name}去吃「{d['name']}」吧~ ({d['tag']})\n"
        if d.get("image_file"):
            try:
                msg += str(R.img("foods/" + d["image_file"]).cqcode)
            except Exception as e:
                hoshino.logger.error(f"whattoeat 读取食物图片失败: {e}")
        return msg

    lines = [f"{meal_name}盲盒 {len(dishes)}选1："]
    for idx, d in enumerate(dishes, start=1):
        lines.append(f"{idx:02d}. {d['name']} · {d['tag']}")
        if d.get("image_file"):
            try:
                lines.append(str(R.img("foods/" + d["image_file"]).cqcode))
            except Exception as e:
                hoshino.logger.error(f"whattoeat 读取食物图片失败: {e}")
    return "\n".join(lines)


async def _handle_recommend(bot, ev: CQEvent, meal_type: str, now_dt, count: int):
    uid = ev.user_id
    if not _lmt.check(uid):
        await bot.finish(ev, "你今天挑的已经够多啦，快去好好干饭吧喵~", at_sender=True)

    scope_key = _get_scope_key(ev)
    history = _recent_history[scope_key]

    dishes = config.pick_dishes(
        meal_type=meal_type,
        count=count,
        recent_names=list(history),
        img_dir=imgpath,
    )
    if not dishes:
        await bot.send(ev, "暂时没有找到合适的美食推荐哦~", at_sender=True)
        return

    for d in dishes:
        history.append(d["name"])

    sent_card = False
    if getattr(config, "ENABLE_CARD_UI", True):
        try:
            png_bytes = await render_food_card_bytes(dishes, meal_type, now_dt=now_dt)
            if png_bytes:
                b64 = base64.b64encode(png_bytes).decode("ascii")
                await bot.send(ev, MessageSegment.image(f"base64://{b64}"), at_sender=True)
                sent_card = True
        except Exception as e:
            hoshino.logger.warning(f"whattoeat 卡片渲染失败，自动降级为图文消息: {e}")

    if not sent_card:
        fallback_msg = _build_fallback_message(dishes, meal_type)
        await bot.send(ev, fallback_msg, at_sender=True)

    _lmt.increase(uid)


@sv.on_rex(
    r"^(今天|早上|早餐|早饭|中午|午餐|午饭|下午茶|下午|点心|小吃|晚上|晚餐|晚饭|夜宵|宵夜|深夜|大餐|宴席)?吃(什么|啥|点啥)\s*(\d+)?\s*$"
)
async def what_to_eat(bot, ev: CQEvent):
    match = ev["match"]
    prefix = match.group(1) or ""
    raw_num = match.group(3) or ""
    meal_type, now_dt = _resolve_meal_type(prefix)
    count = _parse_pick_count(raw_num)
    await _handle_recommend(bot, ev, meal_type, now_dt, count)


@sv.on_rex(r"^(?:吃小吃|来点小吃|来点下午茶|下午茶)\s*(\d+)?\s*$")
async def eat_snack(bot, ev: CQEvent):
    match = ev["match"]
    raw_num = match.group(1) or ""
    _, now_dt = config.get_meal_period_by_time()
    count = _parse_pick_count(raw_num)
    await _handle_recommend(bot, ev, "snack", now_dt, count)


async def download_async(url, name):
    resp = await aiorequests.get(url, stream=True)
    if resp.status_code == 404:
        raise ValueError("文件不存在")
    content = await resp.content
    try:
        extension = filetype.guess_mime(content).split("/")[1]
    except Exception:
        raise ValueError("不是有效文件类型")
    abs_path = os.path.join(imgpath, name + "." + extension)
    with open(abs_path, "wb") as f:
        f.write(content)
    config.invalidate_food_library_cache()


@sv.on_prefix(("添菜", "添加菜品"))
@sv.on_suffix(("添菜", "添加菜品"))
async def add_food(bot, ev: CQEvent):
    if not priv.check_priv(ev, priv.SUPERUSER):
        return
    food = ev.message.extract_plain_text().strip()
    ret = re.search(r"\[CQ:image,file=(.*)?,url=(.*)\]", str(ev.message))
    if not ret:
        await bot.send(ev, "请附带美食图片~")
        return
    url = ret.group(2)
    await download_async(url, food)
    await bot.send(ev, "食谱已增加~")

