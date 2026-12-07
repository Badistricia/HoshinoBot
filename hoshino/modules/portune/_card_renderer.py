# -*- coding: utf-8 -*-
"""Deterministic daily fortune generator and 2x Retina HTML-to-JPEG card renderer."""
from __future__ import annotations

import base64
import hashlib
import logging
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from jinja2 import Environment, FileSystemLoader, select_autoescape

from hoshino import aiorequests
from hoshino.util.browser import new_context

from .luck_desc import luck_desc
from .luck_type import luck_type

logger = logging.getLogger("hoshino.portune")

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
CARD_WIDTH = 480
JPEG_QUALITY = 90
AVATAR_TIMEOUT_SEC = 4

_WEEKDAYS_CN = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")

_LUCK_NAME_MAP: Dict[int, str] = {
    int(item["good-luck"]): str(item["name"]) for item in luck_type
}

_YI_POOL: Tuple[str, ...] = (
    "抽卡十连", "早睡早起", "喝杯热茶", "整理桌面",
    "刷本爆金", "摸鱼发呆", "听歌散步", "备份代码",
    "约友开黑", "吃顿好的", "晒晒太阳", "读几页书",
    "记录灵感", "运动出汗", "清空待办", "撸猫吸狗",
    "午休小憩", "学习充电", "买杯奶茶", "整理相册",
    "写点东西", "准点下班", "夸夸朋友", "尝试新店",
)

_JI_POOL: Tuple[str, ...] = (
    "上头氪金", "熬夜修仙", "盲目开团", "冲动消费",
    "空腹喝冰", "立下Flag", "拖延DDL", "嘴硬硬刚",
    "忘记存档", "暴饮暴食", "盲目跟风", "凌晨emo",
    "硬拆高难", "忘记签到", "乱改配置", "久坐不动",
    "过度内耗", "轻信欧皇", "临时抱佛脚", "忘记带伞",
    "半夜外卖", "裸奔上线", "连跪硬打", "鸽掉约定",
)

_LUCKY_COLORS: Tuple[Tuple[str, str], ...] = (
    ("绯红", "#C83E37"),
    ("浅葱", "#33A6B8"),
    ("琥珀", "#D48A28"),
    ("绀青", "#2B4C7E"),
    ("若草", "#74A84D"),
    ("樱粉", "#E28A9B"),
    ("藤紫", "#8467B5"),
    ("琉璃", "#256AC4"),
    ("杏黄", "#DDA032"),
    ("松绿", "#3A7D5C"),
    ("珊瑚", "#E06A4E"),
    ("靛蓝", "#3F51A8"),
    ("象牙", "#C7B28E"),
    ("梅染", "#A64B63"),
    ("天青", "#5394C9"),
    ("焦茶", "#7A5230"),
)

_jinja_env = Environment(
    loader=FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


def _normalize_verse(text: str) -> str:
    """Convert legacy vertical-text brackets in luck_desc into crisp horizontal punctuation."""
    s = (
        text.replace("﹁", "「")
        .replace("﹂", "」")
        .replace("︵", "（")
        .replace("︶", "）")
        .replace("：：", "……")
        .replace("::", "……")
        .strip()
    )
    if s.count("（") > s.count("）"):
        s += "）"
    return s


def _theme_for_luck(good_luck: int) -> Dict[str, str]:
    """Return Japanese shrine color accents tailored to the fortune level."""
    if good_luck >= 20:
        # 特别运 (総合運/恋愛運/金運等): Royal Wisteria / Indigo
        return {
            "accent": "#5A428A",
            "accent_dark": "#402D66",
            "accent_soft": "#F3EFFA",
            "accent_border": "#C8BBE2",
            "gold": "#B8913A",
            "seal_tag": "特签",
        }
    if good_luck >= 8:
        # 大吉 / 中吉 / 小吉: Traditional Vermilion
        return {
            "accent": "#C2352B",
            "accent_dark": "#96221A",
            "accent_soft": "#FBF0EE",
            "accent_border": "#E5B9B3",
            "gold": "#C2953C",
            "seal_tag": "吉签",
        }
    if good_luck >= 4:
        # 吉 / 半吉 / 末吉 / 末小吉: Warm Persimmon / Ochre
        return {
            "accent": "#BD5F26",
            "accent_dark": "#8F4316",
            "accent_soft": "#FCF3EA",
            "accent_border": "#E4C4A8",
            "gold": "#B58A38",
            "seal_tag": "神签",
        }
    # 凶 / 小凶 / 半凶 / 末凶 / 大凶: Ink Slate / Pine Ash
    return {
        "accent": "#435362",
        "accent_dark": "#2D3944",
        "accent_soft": "#EFF2F5",
        "accent_border": "#BDC7D1",
        "gold": "#8D7759",
        "seal_tag": "戒签",
    }


def _stars_for_luck(good_luck: int, rng: random.Random) -> int:
    if good_luck >= 10 and good_luck < 20:
        return 5
    if good_luck >= 8 and good_luck < 20:
        return 4 if good_luck == 8 else 5
    if good_luck >= 6 and good_luck < 20:
        return 4
    if good_luck >= 4 and good_luck < 20:
        return 3
    if good_luck >= 20:
        return rng.choice((4, 5))
    if good_luck >= -8:
        return 2
    return 1


def _select_chara_entry(rng: random.Random, chara_hint: Optional[str] = None) -> Dict[str, Any]:
    if chara_hint:
        for entry in luck_desc:
            if entry.get("_name") == chara_hint:
                return entry
    return rng.choice(luck_desc)


def build_daily_fortune(
    uid: int,
    nickname: str,
    date_obj: Optional[datetime] = None,
    chara_hint: Optional[str] = None,
) -> Dict[str, Any]:
    """Deterministically build a user's daily fortune payload from sha256(date + uid)."""
    now = date_obj or datetime.now(timezone(timedelta(hours=8)))
    date_iso = now.strftime("%Y-%m-%d")
    date_display = f"{now.strftime('%Y年%m月%d日')} · {_WEEKDAYS_CN[now.weekday()]}"

    # Main deterministic RNG keyed on date + uid (plus optional chara_hint)
    base_key = f"{date_iso}:{uid}"
    if chara_hint:
        base_key = f"{base_key}:{chara_hint}"
    main_seed = hashlib.sha256(base_key.encode("utf-8")).digest()
    rng_main = random.Random(main_seed)

    chara_entry = _select_chara_entry(rng_main, chara_hint=chara_hint)
    chara_name = str(chara_entry.get("_name") or "神签")
    desc = rng_main.choice(chara_entry["type"])
    good_luck = int(desc["good-luck"])
    luck_name = _LUCK_NAME_MAP.get(good_luck, "吉")
    verse = _normalize_verse(str(desc["content"]))

    # Extended daily attributes keyed purely on date + uid so they stay consistent all day
    ext_seed = hashlib.sha256(f"{date_iso}:{uid}:ext".encode("utf-8")).digest()
    rng_ext = random.Random(ext_seed)

    yi_list: List[str] = rng_ext.sample(_YI_POOL, 2)
    ji_candidates = [item for item in _JI_POOL if item not in yi_list]
    ji_list: List[str] = rng_ext.sample(ji_candidates, 2)
    lucky_color_name, lucky_color_hex = rng_ext.choice(_LUCKY_COLORS)
    lucky_number = rng_ext.randint(1, 99)
    stars = _stars_for_luck(good_luck, rng_ext)
    theme = _theme_for_luck(good_luck)

    clean_nick = (nickname or "").strip() or f"骑士君 {uid}"
    if len(clean_nick) > 16:
        clean_nick = clean_nick[:15] + "…"
    monogram = clean_nick[0].upper() if clean_nick else "签"

    return {
        "uid": uid,
        "nickname": clean_nick,
        "monogram": monogram,
        "date_iso": date_iso,
        "date_display": date_display,
        "chara_name": chara_name,
        "good_luck": good_luck,
        "luck_name": luck_name,
        "verse": verse,
        "yi_list": yi_list,
        "ji_list": ji_list,
        "lucky_color_name": lucky_color_name,
        "lucky_color_hex": lucky_color_hex,
        "lucky_number": lucky_number,
        "stars": stars,
        "theme": theme,
        "avatar_data_uri": "",
    }


async def fetch_qq_avatar_data_uri(uid: int) -> str:
    """Fetch QQ avatar and return as inline data URI; return empty string on failure."""
    url = f"https://q1.qlogo.cn/g?b=qq&nk={uid}&s=160"
    try:
        resp = await aiorequests.get(url, timeout=AVATAR_TIMEOUT_SEC)
        if resp.status_code != 200:
            return ""
        content = await resp.content
        if not content or len(content) < 64:
            return ""
        mime = "image/png" if content[:4] == b"\x89PNG" else "image/jpeg"
        b64 = base64.b64encode(content).decode("ascii")
        return f"data:{mime};base64,{b64}"
    except Exception as exc:
        logger.debug("QQ avatar fetch failed for %s: %s", uid, exc)
        return ""


def render_fortune_html(fortune: Dict[str, Any]) -> str:
    """Render the Japanese omikuji Jinja2 template into standalone HTML."""
    template = _jinja_env.get_template("fortune_card.html")
    return template.render(**fortune)


async def render_fortune_card(fortune: Dict[str, Any]) -> str:
    """Fetch avatar, render omikuji HTML via shared Playwright browser, return JPEG base64."""
    payload = dict(fortune)
    if not payload.get("avatar_data_uri"):
        payload["avatar_data_uri"] = await fetch_qq_avatar_data_uri(int(payload["uid"]))

    html = render_fortune_html(payload)
    async with new_context(
        viewport={"width": CARD_WIDTH, "height": 720},
        device_scale_factor=2,
    ) as context:
        page = await context.new_page()
        try:
            await page.set_content(html, wait_until="load")
            card = page.locator("#card")
            img_bytes = await card.screenshot(type="jpeg", quality=JPEG_QUALITY)
        finally:
            await page.close()
    return base64.b64encode(img_bytes).decode("ascii")


def format_fortune_text(fortune: Dict[str, Any]) -> str:
    """Plain-text fallback when browser card rendering is unavailable."""
    stars_str = "★" * int(fortune["stars"]) + "☆" * (5 - int(fortune["stars"]))
    yi_str = "、".join(fortune["yi_list"])
    ji_str = "、".join(fortune["ji_list"])
    return (
        f"【今日御神签 · {fortune['luck_name']}】\n"
        f"抽签人：{fortune['nickname']}（{fortune['date_iso']}）\n"
        f"签语：{fortune['verse']}（{fortune['chara_name']}）\n"
        f"幸运指数：{stars_str}\n"
        f"今日宜：{yi_str} ｜ 今日忌：{ji_str}\n"
        f"幸运色：{fortune['lucky_color_name']} ｜ 幸运数字：{fortune['lucky_number']}"
    )
