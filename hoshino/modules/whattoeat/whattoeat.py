# -*- coding: utf-8 -*-
import base64
import os
import random
import re
import time
from collections import defaultdict, deque
from typing import Dict, List, Optional, Sequence, Tuple

import filetype
import hoshino
from hoshino import R, Service, aiorequests, priv
from hoshino.config import RES_DIR
from hoshino.typing import CQEvent, MessageSegment
from hoshino.util import DailyNumberLimiter

from . import config
from .card_renderer import render_food_card_bytes

sv_help = """
[今天吃什么] / [一日三餐] 生成今日早中晚三餐菜单卡
[吃什么] / [吃啥] / [今晚吃什么呀] 按时段或指定餐次推荐美食
[今晚吃什么 3] / [今晚吃什么三选一] / [来三个吃的] 盲盒模式（2~4选1）
[喝什么] / [来杯奶茶] / [来点辣的] / [吃点清淡的] / [想吃面] / [来点日料] / [来点火锅] / [吃点甜的] 口味/饮品点单
[吃火锅还是烧烤] / [帮我选 麦当劳 肯德基] 选择困难症一锤定音
[换一个] / [不想吃] / [换一道] 2分钟内按原条件重抽（自动避开刚抽过的菜）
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

# 按 (group_id, user_id) 记住最近 2 分钟的推荐上下文，用于“换一个/不想吃”
REROLL_TTL_SECONDS = 120
_last_context: Dict[Tuple[Optional[int], int], dict] = {}

_THREE_MEAL_PREFIXES = {"今天", "今日"}

_EXPLICIT_MEAL_MAP = {
    "早上": "breakfast",
    "早餐": "breakfast",
    "早饭": "breakfast",
    "今早": "breakfast",
    "明早": "breakfast",
    "明天早上": "breakfast",
    "早晨": "breakfast",
    "中午": "lunch",
    "午餐": "lunch",
    "午饭": "lunch",
    "今午": "lunch",
    "明午": "lunch",
    "明天中午": "lunch",
    "下午茶": "snack",
    "下午": "snack",
    "点心": "snack",
    "小吃": "snack",
    "零食": "snack",
    "晚上": "dinner",
    "晚餐": "dinner",
    "晚饭": "dinner",
    "今晚": "dinner",
    "明晚": "dinner",
    "明天晚上": "dinner",
    "夜宵": "supper",
    "宵夜": "supper",
    "深夜": "supper",
    "半夜": "supper",
    "大餐": "feast",
    "宴席": "feast",
    "聚餐": "feast",
}

_CN_NUM_MAP = {
    "一": 1,
    "二": 2,
    "两": 2,
    "俩": 2,
    "三": 3,
    "四": 4,
}

_FLAVOR_PHRASE_MAP = {
    "来点辣的": "spicy",
    "吃点辣的": "spicy",
    "想吃辣的": "spicy",
    "想吃辣": "spicy",
    "来个辣的": "spicy",
    "整点辣的": "spicy",
    "吃点清淡的": "light",
    "来点清淡的": "light",
    "想吃清淡的": "light",
    "想吃清淡": "light",
    "来个清淡的": "light",
    "吃清淡点": "light",
    "想吃面": "noodle",
    "吃面": "noodle",
    "来碗面": "noodle",
    "想嗦粉": "noodle",
    "嗦粉": "noodle",
    "吃点面": "noodle",
    "来点面食": "noodle",
    "来点日料": "japanese",
    "吃日料": "japanese",
    "想吃日料": "japanese",
    "吃点日料": "japanese",
    "来点火锅": "hotpot",
    "吃火锅": "hotpot",
    "想吃火锅": "hotpot",
    "吃点火锅": "hotpot",
    "吃点甜的": "sweet",
    "来点甜品": "sweet",
    "想吃甜品": "sweet",
    "想吃甜的": "sweet",
    "吃甜品": "sweet",
    "来点甜食": "sweet",
}

_DECISION_TEMPLATES = (
    "纠结什么呀，今天就决定{verb}「{choice}」啦喵~",
    "别犹豫啦，闭眼冲「{choice}」准没错！",
    "凯留替你一锤定音：{verb}「{choice}」！快去安排吧~",
    "当然是「{choice}」啦，光想想就超馋的喵~",
)

# 统一构造正则（长词优先，避免短前缀截断）
_PREFIX_PATTERN = "|".join(
    sorted(
        list(_EXPLICIT_MEAL_MAP.keys()) + ["今天", "今日", "待会", "一会", "等会", "这顿", "下顿", "明天"],
        key=len,
        reverse=True,
    )
)
_FLAVOR_PHRASE_PATTERN = "|".join(sorted(_FLAVOR_PHRASE_MAP.keys(), key=len, reverse=True))

_MAIN_EAT_REX = (
    rf"^({_PREFIX_PATTERN})?"
    r"(?:吃什么好|吃啥好|吃什么|吃点啥|吃啥|干什么饭|干啥饭|点什么外卖|点啥外卖|外卖吃什么|外卖吃啥)"
    r"\s*(?:([1-9]|[一二两俩三四])(?:选一|选1|个|道|份|样)?)?"
    r"(?:好呢|好呀|好啊|呀|啊|呢|吧|嘛|啦|哇|？|\?|~|～|！|!|\s)*$"
)
_THREE_MEALS_REX = r"^(?:一日三餐|今天三餐|今日三餐|三餐菜单)[呀啊呢吧嘛啦？?~～!！\s]*$"
_COUNT_EAT_REX = (
    r"^(?:来|给我来|整|点|推荐)([二两俩三四2-4])(?:个|道|份|样)(?:吃的|菜|美食)"
    r"[呀啊呢吧嘛啦？?~～!！\s]*$"
)
_SNACK_REX = (
    r"^(?:吃小吃|来点小吃|来点零食|吃零食|来点下午茶|下午茶)"
    r"\s*(?:([1-9]|[一二两俩三四])(?:选一|选1|个|道|份|样)?)?"
    r"[呀啊呢吧嘛啦？?~～!！\s]*$"
)
_DRINK_REX = (
    r"^(?:今天|今日|待会|一会|等会|下午|中午|晚上|今晚)?"
    r"(?:喝什么好|喝啥好|喝什么|喝点啥|喝啥|来杯奶茶|来点喝的|想喝奶茶)"
    r"\s*(?:([1-9]|[一二两俩三四])(?:选一|选1|个|杯|份|样)?)?"
    r"(?:好呢|好呀|好啊|呀|啊|呢|吧|嘛|啦|哇|？|\?|~|～|！|!|\s)*$"
)
_FLAVOR_REX = (
    r"^(?:今天|今日|今晚|中午|晚上|待会|一会|等会|下午)?"
    rf"({_FLAVOR_PHRASE_PATTERN})"
    r"\s*(?:([1-9]|[一二两俩三四])(?:选一|选1|个|道|碗|份|样)?)?"
    r"[呀啊呢吧嘛啦？?~～!！\s]*$"
)
_OR_CHOICE_REX = (
    r"^(?:今天|今日|今晚|今早|中午|晚上|待会|一会|等会|这顿|下顿|明天)?"
    r"(吃|喝)(.{1,24}?)还是(.{1,24}?)[呀啊呢吧嘛啦？?~～!！\s]*$"
)
_HELP_PICK_REX = r"^(?:帮我选|替我选|选一个)[\s:：]+(.+)$"
_REROLL_REX = r"^(?:换一个|不想吃|不想喝|换一道|换一套|再来一个|再来一套|换一换)[呀啊呢吧嘛啦~～!！\s]*$"


def _resolve_meal_type(prefix: str):
    """根据触发前缀判断餐次；未显式指定时按 Asia/Shanghai 当前时段自动匹配。"""
    auto_meal, now_dt = config.get_meal_period_by_time()
    prefix = (prefix or "").strip()
    if prefix in _EXPLICIT_MEAL_MAP:
        return _EXPLICIT_MEAL_MAP[prefix], now_dt
    return auto_meal, now_dt


def _parse_pick_count(raw_num: str) -> Optional[int]:
    """解析数字（支持阿拉伯数字与中文一/二/两/俩/三/四）；未指定时返回 None。"""
    token = (raw_num or "").strip()
    if not token:
        return None
    if token in _CN_NUM_MAP:
        n = _CN_NUM_MAP[token]
    else:
        try:
            n = int(token)
        except (TypeError, ValueError):
            return None
    return max(1, min(config.MAX_MULTI_PICK, n))


def _get_scope_key(ev: CQEvent) -> str:
    gid = getattr(ev, "group_id", None)
    if gid:
        return f"g_{gid}"
    return f"u_{ev.user_id}"


def _get_limit_key(ev: CQEvent) -> str:
    gid = getattr(ev, "group_id", None)
    if gid is not None:
        return f"{gid}-{ev.user_id}"
    return f"p-{ev.user_id}"


def _get_user_ctx_key(ev: CQEvent) -> Tuple[Optional[int], int]:
    return (getattr(ev, "group_id", None), ev.user_id)


def _save_reroll_context(
    ev: CQEvent,
    mode: str,
    meal_type: str,
    count: int,
    last_names: Sequence[str],
    flavor_key: Optional[str] = None,
) -> None:
    _last_context[_get_user_ctx_key(ev)] = {
        "ts": time.monotonic(),
        "mode": mode,
        "meal_type": meal_type,
        "count": count,
        "flavor_key": flavor_key,
        "last_names": list(last_names),
    }


def _build_fallback_message(
    dishes,
    meal_type: str,
    card_mode: Optional[str] = None,
    custom_title: Optional[str] = None,
) -> str:
    """当卡片渲染不可用或关闭时的纯文本 + R.img 优雅降级方案。"""
    if card_mode == "three_meals":
        lines = ["今日一日三餐菜单："]
        for d in dishes:
            slot = d.get("meal_label") or d.get("meal_short") or "推荐"
            lines.append(f"{slot}：{d['name']} · {d['tag']}")
            if d.get("image_file"):
                try:
                    lines.append(str(R.img("foods/" + d["image_file"]).cqcode))
                except Exception as e:
                    hoshino.logger.error(f"whattoeat 读取食物图片失败: {e}")
        return "\n".join(lines)

    meal_name = custom_title or (config.MEAL_META.get(meal_type) or {}).get("name", "今天")
    if len(dishes) == 1:
        d = dishes[0]
        msg = f"{meal_name}推荐「{d['name']}」吧~ ({d['tag']})\n"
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


async def _send_dishes(
    bot,
    ev: CQEvent,
    dishes: List[dict],
    meal_type: str,
    now_dt,
    card_mode: Optional[str] = None,
    custom_badge: Optional[str] = None,
    custom_title: Optional[str] = None,
) -> None:
    sent_card = False
    if getattr(config, "ENABLE_CARD_UI", True):
        try:
            png_bytes = await render_food_card_bytes(
                dishes,
                meal_type,
                now_dt=now_dt,
                card_mode=card_mode,
                custom_badge=custom_badge,
                custom_title=custom_title,
            )
            if png_bytes:
                b64 = base64.b64encode(png_bytes).decode("ascii")
                await bot.send(ev, MessageSegment.image(f"base64://{b64}"), at_sender=True)
                sent_card = True
        except Exception as e:
            hoshino.logger.warning(f"whattoeat 卡片渲染失败，自动降级为图文消息: {e}")

    if not sent_card:
        fallback_msg = _build_fallback_message(
            dishes,
            meal_type,
            card_mode=card_mode,
            custom_title=custom_title,
        )
        await bot.send(ev, fallback_msg, at_sender=True)


async def _handle_recommend(
    bot,
    ev: CQEvent,
    meal_type: str,
    now_dt,
    count: int,
    extra_exclude: Sequence[str] = (),
):
    lmt_key = _get_limit_key(ev)
    if not _lmt.check(lmt_key):
        await bot.finish(ev, "你今天挑的已经够多啦，快去好好干饭吧喵~", at_sender=True)

    scope_key = _get_scope_key(ev)
    history = _recent_history[scope_key]
    recent_names = list(history) + list(extra_exclude)

    dishes = config.pick_dishes(
        meal_type=meal_type,
        count=count,
        recent_names=recent_names,
        img_dir=imgpath,
    )
    if not dishes:
        await bot.send(ev, "暂时没有找到合适的美食推荐哦~", at_sender=True)
        return

    picked_names = [d["name"] for d in dishes]
    for name in picked_names:
        history.append(name)

    await _send_dishes(bot, ev, dishes, meal_type, now_dt)
    _lmt.increase(lmt_key)
    _save_reroll_context(ev, mode="normal", meal_type=meal_type, count=count, last_names=picked_names)


async def _handle_three_meals(
    bot,
    ev: CQEvent,
    now_dt,
    extra_exclude: Sequence[str] = (),
):
    lmt_key = _get_limit_key(ev)
    if not _lmt.check(lmt_key):
        await bot.finish(ev, "你今天挑的已经够多啦，快去好好干饭吧喵~", at_sender=True)

    scope_key = _get_scope_key(ev)
    history = _recent_history[scope_key]
    recent_names = list(history) + list(extra_exclude)

    dishes = config.pick_three_meals(recent_names=recent_names, img_dir=imgpath)
    if not dishes:
        await bot.send(ev, "暂时没有找到合适的三餐菜单哦~", at_sender=True)
        return

    picked_names = [d["name"] for d in dishes]
    for name in picked_names:
        history.append(name)

    await _send_dishes(bot, ev, dishes, "three_meals", now_dt, card_mode="three_meals")
    _lmt.increase(lmt_key)
    _save_reroll_context(ev, mode="three_meals", meal_type="three_meals", count=3, last_names=picked_names)


async def _handle_flavor_recommend(
    bot,
    ev: CQEvent,
    flavor_key: str,
    now_dt,
    count: int,
    extra_exclude: Sequence[str] = (),
):
    lmt_key = _get_limit_key(ev)
    if not _lmt.check(lmt_key):
        await bot.finish(ev, "你今天挑的已经够多啦，快去好好干饭吧喵~", at_sender=True)

    scope_key = _get_scope_key(ev)
    history = _recent_history[scope_key]
    recent_names = list(history) + list(extra_exclude)

    dishes = config.pick_dishes_by_flavor(
        flavor_key=flavor_key,
        count=count,
        recent_names=recent_names,
        img_dir=imgpath,
    )
    rule = config.FLAVOR_RULES.get(flavor_key) or {}
    if not dishes:
        # 暂无匹配时优雅回退当前餐段推荐
        auto_meal, _ = config.get_meal_period_by_time()
        await _handle_recommend(bot, ev, auto_meal, now_dt, count, extra_exclude=extra_exclude)
        return

    picked_names = [d["name"] for d in dishes]
    for name in picked_names:
        history.append(name)

    meal_theme = "drink" if flavor_key == "drink" else ("snack" if flavor_key == "sweet" else "lunch")
    await _send_dishes(
        bot,
        ev,
        dishes,
        meal_theme,
        now_dt,
        custom_badge=rule.get("badge"),
        custom_title=rule.get("multi_title"),
    )
    _lmt.increase(lmt_key)
    _save_reroll_context(
        ev,
        mode="flavor",
        meal_type=meal_theme,
        count=count,
        last_names=picked_names,
        flavor_key=flavor_key,
    )


def _split_choice_options(raw_text: str) -> List[str]:
    """将选项文本按 还是 / 空白 / 逗号 / 顿号 / 斜杠 拆分并清洗。"""
    parts = re.split(r"(?:还是|[，,、/\s]+)", raw_text.strip())
    cleaned: List[str] = []
    seen = set()
    for p in parts:
        item = p.strip(" ？?~～!！。.,，、\"'“”‘’「」")
        if not item or len(item) > 24:
            continue
        if item not in seen:
            seen.add(item)
            cleaned.append(item)
    return cleaned


@sv.on_rex(_MAIN_EAT_REX)
async def what_to_eat(bot, ev: CQEvent):
    match = ev["match"]
    prefix = (match.group(1) or "").strip()
    raw_num = match.group(2) or ""
    parsed_count = _parse_pick_count(raw_num)
    meal_type, now_dt = _resolve_meal_type(prefix)

    # 方案 B：今天/今日 + 未指定份数 -> 一日三餐菜单卡
    if prefix in _THREE_MEAL_PREFIXES and parsed_count is None:
        await _handle_three_meals(bot, ev, now_dt)
        return

    count = parsed_count if parsed_count is not None else 1
    await _handle_recommend(bot, ev, meal_type, now_dt, count)


@sv.on_rex(_THREE_MEALS_REX)
async def three_meals_menu(bot, ev: CQEvent):
    _, now_dt = config.get_meal_period_by_time()
    await _handle_three_meals(bot, ev, now_dt)


@sv.on_rex(_COUNT_EAT_REX)
async def count_eat(bot, ev: CQEvent):
    match = ev["match"]
    raw_num = match.group(1) or ""
    count = _parse_pick_count(raw_num) or 3
    meal_type, now_dt = config.get_meal_period_by_time()
    await _handle_recommend(bot, ev, meal_type, now_dt, count)


@sv.on_rex(_SNACK_REX)
async def eat_snack(bot, ev: CQEvent):
    match = ev["match"]
    raw_num = match.group(1) or ""
    _, now_dt = config.get_meal_period_by_time()
    count = _parse_pick_count(raw_num) or 1
    await _handle_recommend(bot, ev, "snack", now_dt, count)


@sv.on_rex(_DRINK_REX)
async def what_to_drink(bot, ev: CQEvent):
    match = ev["match"]
    raw_num = match.group(1) or ""
    _, now_dt = config.get_meal_period_by_time()
    count = _parse_pick_count(raw_num) or 1
    await _handle_flavor_recommend(bot, ev, "drink", now_dt, count)


@sv.on_rex(_FLAVOR_REX)
async def eat_by_flavor(bot, ev: CQEvent):
    match = ev["match"]
    phrase = (match.group(1) or "").strip()
    raw_num = match.group(2) or ""
    flavor_key = _FLAVOR_PHRASE_MAP.get(phrase)
    if not flavor_key:
        return
    _, now_dt = config.get_meal_period_by_time()
    count = _parse_pick_count(raw_num) or 1
    await _handle_flavor_recommend(bot, ev, flavor_key, now_dt, count)


@sv.on_rex(_OR_CHOICE_REX)
async def decide_or_choice(bot, ev: CQEvent):
    match = ev["match"]
    verb = match.group(1) or "吃"
    combined = f"{match.group(2)}还是{match.group(3)}"
    options = _split_choice_options(combined)
    if not (2 <= len(options) <= 10):
        return
    choice = random.choice(options)
    reply = random.choice(_DECISION_TEMPLATES).format(verb=verb, choice=choice)
    await bot.send(ev, reply, at_sender=True)


@sv.on_rex(_HELP_PICK_REX)
async def decide_help_pick(bot, ev: CQEvent):
    match = ev["match"]
    raw = (match.group(1) or "").strip()
    if len(raw) > 120:
        return
    options = _split_choice_options(raw)
    if not (2 <= len(options) <= 10):
        return
    choice = random.choice(options)
    reply = random.choice(_DECISION_TEMPLATES).format(verb="选", choice=choice)
    await bot.send(ev, reply, at_sender=True)


@sv.on_rex(_REROLL_REX)
async def reroll_last_recommend(bot, ev: CQEvent):
    ctx = _last_context.get(_get_user_ctx_key(ev))
    if not ctx:
        return
    if time.monotonic() - ctx["ts"] > REROLL_TTL_SECONDS:
        _last_context.pop(_get_user_ctx_key(ev), None)
        return

    _, now_dt = config.get_meal_period_by_time()
    extra_exclude = ctx.get("last_names") or ()
    mode = ctx.get("mode")
    if mode == "three_meals":
        await _handle_three_meals(bot, ev, now_dt, extra_exclude=extra_exclude)
    elif mode == "flavor" and ctx.get("flavor_key"):
        await _handle_flavor_recommend(
            bot,
            ev,
            ctx["flavor_key"],
            now_dt,
            ctx.get("count", 1),
            extra_exclude=extra_exclude,
        )
    else:
        await _handle_recommend(
            bot,
            ev,
            ctx.get("meal_type", "lunch"),
            now_dt,
            ctx.get("count", 1),
            extra_exclude=extra_exclude,
        )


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

