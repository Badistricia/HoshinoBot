# -*- coding: utf-8 -*-
"""
今天吃什么模块配置文件与食谱库管理
- 自动扫描并清洗本地美食图片库（严格过滤扩展名、去除脏前后缀与价格数字）
- 按标准化菜名分组，保证每道菜等概率抽取（消除多图偏置）
- 将猎奇/宴席类菜品分离至独立的 feast 池，并融合精选日常外卖/家常美食
- 支持按 Asia/Shanghai 时段智能匹配餐次
"""

import os
import random
import re
from collections import defaultdict
from datetime import datetime
from typing import Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

# ===================== 功能开关与参数 =====================
ENABLE_CARD_UI = True
DAILY_LIMIT = 15
RECENT_HISTORY_SIZE = 12
MAX_MULTI_PICK = 4
TIMEZONE = "Asia/Shanghai"

VALID_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}

# ===================== 菜名清洗规则 =====================
_PREFIX_RE = re.compile(
    r"^(?:处理-+|大小吃-|小吃-|点心-+|开胃-|御食-|大热-|热-+|川粤-+|川-|"
    r"怀旧-+|粤菜-|蒸菜-+|蒸-|面食-+|特制排类-|特色-|特-+)+"
)

_SPECIAL_NAME_MAP = {
    "虫草花鸡扒粥早餐鸡粥": "虫草花鸡扒粥",
    "果汁煎猪（鸡扒）扒": "果汁煎猪扒",
    "金牌咸烧白 梅菜扣肉": "金牌梅菜扣肉",
    "炸鸡腿鸡翅鸡块": "香脆炸鸡拼盘",
    "牛排猪排羊排": "铁板香煎肉排",
    "汉顿姥姥街的小酥肉": "香酥小酥肉",
    "酱爆银鳕鱼赛？蟹": "酱爆银鳕鱼",
    "韩式 铁板 深海鳕鱼套": "韩式铁板深海鳕鱼",
    "让豆腐": "客家酿豆腐",
    "文哈蒸水蛋": "文蛤蒸水蛋",
    "旦旦面": "担担面",
    "岐山哨子面": "岐山臊子面",
    "川酱腊鸭珍": "川酱腊鸭胗",
    "泡椒鸡珍": "泡椒鸡胗",
    "菊花鸡珍": "菊花鸡胗",
    "酱爆灯尤": "酱爆灯笼鱿鱼",
}

# 猎奇/高端宴席菜品关键词 -> 单独归入 feast 池，不混入日常推荐
FEAST_KEYWORDS = (
    "鳄鱼", "桦树泪", "龙霸天下", "一品盛宴", "黄玉参", "燕窝", "鹅肝", "鹿柳",
    "黑松露", "海参", "辽参", "大连鲍", "鱼翅", "雪蛤", "灵芝", "象拔蚌", "驼峰",
    "妙龄蛇", "甲鱼", "牛鞭", "龟裙", "狗肉", "国宴", "烤全牛", "旧社会",
    "康巴汉子", "过把瘾", "阳光极品汤", "翡翠海宝", "南国风情",
)

# ===================== 精选日常外卖/家常美食 =====================
# 若本地图库中已有同名（或可匹配）菜品，会自动复用其高清实拍图；
# 若暂无实拍图，则作为精选日常菜品参与推荐并配以精美餐牌视觉卡片。
CURATED_EVERYDAY_FOODS: Dict[str, List[Tuple[str, str, str]]] = {
    # (菜名, 诱人标签, 视觉emoji)
    "breakfast": [
        ("豆浆油条", "经典早点", "🥟"),
        ("煎饼果子", "酥脆饱腹", "🥞"),
        ("鸡蛋灌饼", "热乎早点", "🫓"),
        ("肉夹馍", "扎实碳水", "🥙"),
        ("鲜肉小笼包", "鲜汁爆浆", "🥟"),
        ("皮蛋瘦肉粥", "暖胃清鲜", "🥣"),
        ("牛肉煎包", "底脆多汁", "🥟"),
        ("热干面", "芝麻浓香", "🍜"),
        ("全麦火腿三明治", "轻食元气", "🥪"),
        ("鲜肉大包配豆浆", "元气早餐", "🥟"),
        ("豆花油条", "咸甜皆宜", "🥣"),
        ("鸡肉卷配美式", "通勤快手", "🌯"),
    ],
    "lunch": [
        ("黄焖鸡米饭", "下饭神器", "🍗"),
        ("隆江猪脚饭", "软糯销魂", "🍖"),
        ("沙县拌面扁肉", "经典快餐", "🍜"),
        ("兰州牛肉拉面", "清汤爽滑", "🍜"),
        ("柳州螺蛳粉", "酸辣上头", "🍜"),
        ("杨国福麻辣烫", "自选过瘾", "🍲"),
        ("照烧鸡排饭", "甜咸鲜嫩", "🍛"),
        ("日式咖喱猪排饭", "浓香酥脆", "🍛"),
        ("广式腊味煲仔饭", "锅巴焦香", "🍲"),
        ("烤肉拌饭", "肉香满碗", "🍚"),
        ("老坛酸菜鱼", "酸爽开胃", "🐟"),
        ("番茄肥牛米线", "酸甜浓汤", "🍜"),
        ("麦当劳双吉套餐", "快乐碳水", "🍔"),
        ("滑蛋牛肉饭", "嫩滑下饭", "🍚"),
    ],
    "dinner": [
        ("老坛酸菜鱼", "酸爽下饭", "🐟"),
        ("潮汕牛肉火锅", "鲜嫩涮肉", "🍲"),
        ("胡椒猪肚鸡", "暖胃鲜汤", "🍲"),
        ("重庆老火锅", "麻辣过瘾", "🥘"),
        ("广式腊味煲仔饭", "锅巴焦香", "🍲"),
        ("日式寿喜锅", "甜鲜暖心", "🍲"),
        ("韩式部队锅", "芝士拉丝", "🥘"),
        ("黄焖鸡米饭", "下饭硬菜", "🍗"),
        ("椰子鸡火锅", "清甜鲜嫩", "🥥"),
        ("石锅拌饭", "焦香爽口", "🍚"),
        ("番茄牛腩煲", "软烂入味", "🍲"),
        ("咖喱鸡肉焗饭", "拉丝浓郁", "🍛"),
    ],
    "snack": [
        ("烤冷面", "街头解馋", "🍢"),
        ("章鱼小丸子", "外酥里嫩", "🐙"),
        ("炸鸡配可乐", "快乐源泉", "🍗"),
        ("港式鸡蛋仔", "外脆内软", "🧇"),
        ("杨枝甘露", "清爽解腻", "🥭"),
        ("芋圆烧仙草", "Q弹甜润", "🍧"),
        ("乐山钵钵鸡", "红油鲜香", "🍢"),
        ("红糖冰粉", "冰凉解暑", "🍧"),
        ("焦糖布丁蛋挞", "奶香酥皮", "🥧"),
        ("芝士厚吐司", "下午茶首选", "🍞"),
        ("狼牙土豆", "香辣酥软", "🍟"),
        ("柠檬手打茶配鸡米花", "摸鱼绝配", "🧋"),
    ],
    "supper": [
        ("炭火烧烤配冰啤", "深夜罪恶", "🍢"),
        ("蒜蓉小龙虾", "夜宵顶流", "🦞"),
        ("柳州螺蛳粉", "酸辣上头", "🍜"),
        ("烤冷面加烤肠", "街头灵魂", "🍢"),
        ("潮汕砂锅海鲜粥", "暖胃夜宵", "🥣"),
        ("麻辣鸭脖鸭锁骨", "追剧绝配", "🍗"),
        ("秘制炸鸡翅", "酥脆多汁", "🍗"),
        ("铁板炒饭", "锅气十足", "🍳"),
        ("鲜虾云吞面", "深夜慰藉", "🍜"),
        ("麻辣烫加方便面", "热乎过瘾", "🍲"),
    ],
}

# ===================== 餐次元数据与配色 =====================
MEAL_META: Dict[str, Dict[str, str]] = {
    "breakfast": {
        "name": "早餐",
        "badge": "☀️ 元气早餐推荐",
        "multi_title": "早餐纠结终结 · 盲盒菜单",
        "accent": "#E8872E",
        "accent_soft": "#FFF2E2",
        "accent_text": "#B3560A",
        "canvas_bg": "#FBF4EB",
        "card_bg": "#FFFDF9",
        "text_main": "#2A1F17",
        "text_sub": "#7D6857",
        "dark": "false",
    },
    "lunch": {
        "name": "午餐",
        "badge": "🌤️ 今日午餐推荐",
        "multi_title": "午饭纠结终结 · 盲盒菜单",
        "accent": "#E05A33",
        "accent_soft": "#FFF0EA",
        "accent_text": "#B53A18",
        "canvas_bg": "#F9F1EA",
        "card_bg": "#FFFDFB",
        "text_main": "#261B16",
        "text_sub": "#7A655A",
        "dark": "false",
    },
    "snack": {
        "name": "下午茶",
        "badge": "🧋 下午茶 & 解馋小吃",
        "multi_title": "解馋纠结终结 · 小吃盲盒",
        "accent": "#C96A4B",
        "accent_soft": "#FDF0EC",
        "accent_text": "#9E452A",
        "canvas_bg": "#F8F0ED",
        "card_bg": "#FFFEFC",
        "text_main": "#2B1E1A",
        "text_sub": "#826A62",
        "dark": "false",
    },
    "dinner": {
        "name": "晚餐",
        "badge": "🌇 今日晚餐推荐",
        "multi_title": "晚饭纠结终结 · 盲盒菜单",
        "accent": "#C84B31",
        "accent_soft": "#FCEEE9",
        "accent_text": "#9C2F1A",
        "canvas_bg": "#F6EEE9",
        "card_bg": "#FFFDFB",
        "text_main": "#231915",
        "text_sub": "#756058",
        "dark": "false",
    },
    "supper": {
        "name": "夜宵",
        "badge": "🌙 深夜食堂推荐",
        "multi_title": "深夜食堂 · 夜宵盲盒",
        "accent": "#F5A623",
        "accent_soft": "#342B22",
        "accent_text": "#FFD07B",
        "canvas_bg": "#181519",
        "card_bg": "#231F26",
        "text_main": "#F8F3EC",
        "text_sub": "#B3A6B8",
        "dark": "true",
    },
    "feast": {
        "name": "宴席大餐",
        "badge": "👑 奢华宴席彩蛋",
        "multi_title": "今日大餐 · 豪华盲盒",
        "accent": "#B8860B",
        "accent_soft": "#FCF5E3",
        "accent_text": "#8C6200",
        "canvas_bg": "#F7F2E8",
        "card_bg": "#FFFDF8",
        "text_main": "#241D14",
        "text_sub": "#7B6D5B",
        "dark": "false",
    },
    "three_meals": {
        "name": "一日三餐",
        "badge": "🍽️ 今日一日三餐菜单",
        "multi_title": "今日三餐全包 · 早中晚菜单",
        "accent": "#D96B27",
        "accent_soft": "#FFF1E3",
        "accent_text": "#A44710",
        "canvas_bg": "#FAF3EB",
        "card_bg": "#FFFDFB",
        "text_main": "#261B15",
        "text_sub": "#7C6658",
        "dark": "false",
    },
    "drink": {
        "name": "饮品",
        "badge": "🧋 今日续命饮品",
        "multi_title": "今日喝什么 · 饮品盲盒",
        "accent": "#B86B4B",
        "accent_soft": "#FDF1EB",
        "accent_text": "#8F462A",
        "canvas_bg": "#F9F2EE",
        "card_bg": "#FFFEFC",
        "text_main": "#2A1E19",
        "text_sub": "#806960",
        "dark": "false",
    },
}

# 凯留（Karyl）美食家短评池
KARYL_REMARKS: Dict[str, List[str]] = {
    "breakfast": [
        "哼，不吃早饭可是会没力气的，快去趁热吃掉吧喵~",
        "早起第一口就该吃点热乎的！这份我替你挑好了哦。",
        "别赖床啦，吃完这顿元气满满地开启今天吧！",
        "看起来就很香呢……要不也顺便给我带一份？",
    ],
    "lunch": [
        "忙了一上午辛苦啦，中午就吃这个犒劳一下自己吧！",
        "别再盯着外卖软件发呆了，就决定是它了喵~",
        "光看图片就流口水了……赶紧干饭去吧！",
        "这顿绝对不踩雷，快去吃饱下午才有力气摸鱼哦~",
    ],
    "snack": [
        "下午三四点最容易嘴馋了，稍微放纵一下也没关系吧~",
        "工作学习累了就来点小零食充充电喵！",
        "解馋第一名！配杯冰饮料简直完美~",
        "偷偷吃点好的，我不会告诉别人你在偷懒的哦。",
    ],
    "dinner": [
        "辛苦一整天啦，晚饭一定要吃得开心满足才行！",
        "今晚就让这道美味来治愈你的胃吧喵~",
        "热气腾腾的晚饭最幸福了，快去享用吧！",
        "闻起来就好香！今天也好好吃饭了呢。",
    ],
    "supper": [
        "大晚上的居然在看吃的……算了，偶尔放纵一次夜宵吧喵！",
        "深夜食堂开张！热量什么的明天再说啦~",
        "这个点肚子叫是最难忍的，吃饱了才好睡觉哦。",
        "夜宵才是灵魂的慰藉，快去安排上吧！",
    ],
    "feast": [
        "哇哦，今天是什么大日子？居然抽到了豪华大餐！",
        "偶尔奢侈一下也没问题，祝你吃得尽兴喵~",
    ],
    "multi": [
        "给你挑了这几样热门备选，快凭第一直觉选一个吧喵~",
        "纠结症终结！闭眼从里面挑一个，绝对不会错的！",
        "每一道看起来都超诱人……选好编号就赶紧出发干饭吧！",
        "别再问吃什么啦，今天的菜单已经摆在你面前了哦~",
    ],
    "three_meals": [
        "早中晚三顿我都替你安排好啦，今天也要按时好好干饭喵~",
        "一日三餐全包！照着这份菜单吃，绝对不纠结也不踩雷~",
        "从早上的元气到晚上的治愈，今天的胃就交给我来守护吧！",
        "不用再翻外卖软件啦，早中晚三道精选已经端上桌咯喵~",
    ],
    "drink": [
        "来杯冰冰凉凉的续命水，瞬间满血复活喵~",
        "今天也要记得吨吨吨补充快乐水哦！",
        "喝完这杯就继续加油吧，糖分就是正义~",
        "这杯喝起来绝对超解渴，快去安排上吧喵~",
    ],
}

# ===================== 精选饮品池 & 口味点单规则 =====================
CURATED_DRINKS: List[Tuple[str, str, str]] = [
    ("手打柠檬茶", "清爽解腻", "🧋"),
    ("生椰拿铁", "醇香续命", "☕"),
    ("珍珠奶茶", "快乐源泉", "🧋"),
    ("杨枝甘露", "果香满杯", "🥭"),
    ("多肉葡萄", "清甜多汁", "🍇"),
    ("芋泥波波奶茶", "绵密香甜", "🧋"),
    ("满杯百香果", "酸甜维C", "🍹"),
    ("冰美式", "打工续命", "☕"),
    ("抹茶拿铁", "微苦回甘", "🍵"),
    ("芝士莓莓", "奶盖浓郁", "🍓"),
]

FLAVOR_RULES: Dict[str, Dict[str, object]] = {
    "spicy": {
        "name": "嗜辣精选",
        "badge": "🌶️ 嗜辣星人推荐",
        "multi_title": "无辣不欢 · 香辣盲盒",
        "keywords": (
            "辣", "麻", "剁椒", "泡椒", "毛血旺", "水煮", "口水",
            "椒麻", "螺蛳粉", "川", "钵钵鸡", "重庆", "鸭脖",
        ),
    },
    "light": {
        "name": "清淡暖胃",
        "badge": "🥗 清淡养生推荐",
        "multi_title": "清淡暖胃 · 轻食盲盒",
        "keywords": (
            "清", "蒸", "白灼", "粥", "汤", "豆花", "沙拉",
            "椰子鸡", "猪肚鸡", "云吞", "三明治", "豆腐", "暖胃", "清甜",
        ),
    },
    "noodle": {
        "name": "热乎面食",
        "badge": "🍜 嗦面星人推荐",
        "multi_title": "快乐碳水 · 嗦面盲盒",
        "keywords": (
            "面", "粉", "米线", "乌冬", "河粉", "拉面", "拌面",
            "炒面", "螺蛳粉", "热干面", "担担面", "臊子面",
        ),
    },
    "japanese": {
        "name": "日式风味",
        "badge": "🍱 日式料理推荐",
        "multi_title": "日料精选 · 风味盲盒",
        "keywords": (
            "日", "寿司", "寿喜锅", "照烧", "咖喱", "乌冬",
            "章鱼小丸子", "刺身", "鳗", "天妇罗", "滑蛋",
        ),
    },
    "hotpot": {
        "name": "火锅煲类",
        "badge": "🍲 火锅煲类推荐",
        "multi_title": "热辣涮锅 · 聚餐盲盒",
        "keywords": (
            "火锅", "寿喜锅", "部队锅", "猪肚鸡", "椰子鸡",
            "麻辣烫", "香锅", "干锅", "煲", "涮", "牛腩煲",
        ),
    },
    "sweet": {
        "name": "甜品治愈",
        "badge": "🍰 甜品治愈推荐",
        "multi_title": "糖分补给 · 甜品盲盒",
        "keywords": (
            "甜", "糖", "冰粉", "芋圆", "甘露", "布丁", "蛋挞",
            "吐司", "鸡蛋仔", "蛋糕", "奶茶", "酥", "糕", "流沙", "木瓜", "芝士",
        ),
    },
    "drink": {
        "name": "续命饮品",
        "badge": "🧋 今日续命饮品",
        "multi_title": "今日喝什么 · 饮品盲盒",
        "keywords": (
            "茶", "奶", "咖啡", "美式", "拿铁", "可乐", "果汁",
            "甘露", "冰粉", "芋圆", "烧仙草", "豆浆", "饮", "汽水", "柠",
        ),
    },
}

THREE_MEALS_SLOTS: Tuple[Tuple[str, str, str], ...] = (
    ("breakfast", "☀️ 早餐", "早餐"),
    ("lunch", "🌤️ 午餐", "午餐"),
    ("dinner", "🌇 晚餐", "晚餐"),
)

# ===================== 菜名清洗与分类 =====================
def normalize_food_name(filename: str) -> str:
    """将本地美食文件名清洗为干净、可读的菜品名称。"""
    stem = os.path.splitext(os.path.basename(filename))[0].strip()
    stem = _PREFIX_RE.sub("", stem).strip()
    # 去除末尾括号序号，如 (1) / （6）
    stem = re.sub(r"\s*[\(（]\s*\d+\s*[\)）]\s*$", "", stem)
    # 去除末尾价格与单位，如 18元窝 5元碗 / 78元4安士 / 68元每例 / 68一位 / 22元例 / 5元个 / 12位 / 6碗 / 元份
    stem = re.sub(
        r"(?:\s*\+?\d*\s*元(?:每?[例份个碗窝位]|\d*安士)?|\s*\d+\s*[一位碗份例个]+)+\s*\d*$",
        "",
        stem,
    )
    stem = re.sub(r"\s*\+\d+$", "", stem)
    # 去除末尾残留编号或杂项字母，如 __1 / d2 / eer / jl / d / r / j / 01 / 7
    stem = re.sub(r"(?:__?\d+|\s+\d+|(?:d\d*|eer|jl|[a-zA-Z])|\d+)$", "", stem)
    stem = re.sub(r"\s*[\(（]\s*\d+\s*[\)）]\s*$", "", stem)
    stem = re.sub(r"(?:\s*\d+|[a-zA-Z]+)$", "", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" -_+")
    if stem in _SPECIAL_NAME_MAP:
        stem = _SPECIAL_NAME_MAP[stem]
    return stem


def is_feast_dish(name: str) -> bool:
    return any(kw in name for kw in FEAST_KEYWORDS)


def get_dish_tag(name: str, meal_type: str = "lunch") -> str:
    """根据菜名自动生成简短诱人的风味标签。"""
    if any(k in name for k in ("麻辣", "剁椒", "泡椒", "香辣", "辣子", "毛血旺", "水煮", "口水", "椒麻", "螺蛳粉")):
        return "香辣过瘾"
    if any(k in name for k in ("烤", "串", "铁板", "碳烤", "炭火", "烧烤")):
        return "焦香炙烤"
    if any(k in name for k in ("虾", "蟹", "鱼", "鲍", "贝", "鱿鱼", "花甲", "鳗", "鳕鱼", "生蚝", "田螺", "墨鱼")):
        return "鲜香海味"
    if any(k in name for k in ("面", "粉", "乌冬", "河粉", "米线", "抄手", "馄饨", "饺子")):
        return "热乎碳水"
    if any(k in name for k in ("粥", "汤", "煲", "炖", "煨", "锅")):
        return "暖胃鲜浓"
    if any(k in name for k in ("炸", "酥", "脆", "薯", "蛋挞", "春卷", "披萨", "汉堡")):
        return "香酥脆口"
    if any(k in name for k in ("包", "饼", "肠粉", "烧麦", "锅贴", "糕", "粽", "油条", "吐司", "三明治")):
        return "松软饱腹"
    if any(k in name for k in ("甜", "冰粉", "芋圆", "甘露", "布丁", "木瓜", "水果", "奶茶", "蛋挞")):
        return "清甜解腻"
    if any(k in name for k in ("牛", "羊", "排骨", "肘子", "扣肉", "红烧肉", "猪手", "回锅", "东坡", "鸭", "鸡", "鹅")):
        return "下饭硬菜"
    fallback = {
        "breakfast": "元气早餐",
        "lunch": "今日优选",
        "snack": "解馋小食",
        "dinner": "家常美味",
        "supper": "深夜慰藉",
        "feast": "奢华佳肴",
    }
    return fallback.get(meal_type, "人气美味")


def get_dish_emoji(name: str, meal_type: str = "lunch") -> str:
    if any(k in name for k in ("面", "粉", "乌冬", "米线")):
        return "🍜"
    if any(k in name for k in ("饭", "炒饭", "焗饭", "煲仔")):
        return "🍛"
    if any(k in name for k in ("粥", "汤", "豆花")):
        return "🥣"
    if any(k in name for k in ("饺", "包", "馄饨", "抄手", "烧麦", "锅贴")):
        return "🥟"
    if any(k in name for k in ("烤", "串", "烧烤")):
        return "🍢"
    if any(k in name for k in ("虾", "小龙虾")):
        return "🦞"
    if any(k in name for k in ("蟹",)):
        return "🦀"
    if any(k in name for k in ("鱼",)):
        return "🐟"
    if any(k in name for k in ("锅", "煲", "麻辣烫", "炖")):
        return "🍲"
    if any(k in name for k in ("披萨",)):
        return "🍕"
    if any(k in name for k in ("炸鸡", "鸡", "鸭")):
        return "🍗"
    if any(k in name for k in ("牛", "羊", "肉", "排")):
        return "🥩"
    if any(k in name for k in ("茶", "甘露", "冰粉", "芋圆")):
        return "🧋"
    return "🍽️"


def _classify_disk_dish(name: str) -> List[str]:
    """将本地实拍菜品归类到一个或多个合适的餐次。"""
    if is_feast_dish(name):
        return ["feast"]

    meals = set()

    # 早餐关键词
    if any(
        k in name
        for k in (
            "粥", "包", "饼", "肠粉", "馄饨", "烧麦", "锅贴", "抄手", "豆花",
            "泡馍", "春卷", "饺子", "饭团", "萝卜糕", "黑米糕", "蒸蛋", "水波蛋",
            "虾饺", "粽子", "烤馕", "沙拉",
        )
    ):
        meals.add("breakfast")

    # 下午茶/小吃关键词
    if any(
        k in name
        for k in (
            "酥", "糕", "挞", "春卷", "饼", "沙拉", "凉拌", "凤爪", "卤", "鸭胗",
            "鸡胗", "玉米", "锅贴", "烧麦", "虾饺", "串", "鱿鱼", "炸鸡", "小酥肉",
            "肠粉", "粽子", "寿司", "饭团", "话梅", "苦瓜", "花甲", "皮蛋", "田螺",
            "烤肠", "脆皮肠", "腊肠", "南瓜", "大枣", "开胃果", "墨鱼仔", "八爪鱼",
            "流沙包", "叉烧包", "生煎包", "灌汤包", "鱼皮角", "萝卜干", "黄豆", "木瓜",
        )
    ):
        meals.add("snack")

    # 夜宵关键词
    if any(
        k in name
        for k in (
            "烤", "串", "小龙虾", "麻辣", "香辣", "泡椒", "铁板", "鱿鱼", "炸鸡",
            "披萨", "馄饨", "小面", "拌面", "炒面", "乌冬", "抄手", "粥", "卤",
            "鸭胗", "鸡胗", "凤爪", "花甲", "田螺", "蟹", "香锅", "锅贴", "煎包",
            "肠粉", "生煎", "毛血旺", "牛河", "羊排", "羊腿", "羊棒", "大盘鱼",
            "肥肠", "腰花", "泥鳅", "八爪鱼", "墨鱼", "扇贝", "圣子", "龙虾",
        )
    ):
        meals.add("supper")

    # 午餐/晚餐主菜（排除纯甜品/水果/纯白粥等太轻的早餐小吃）
    light_only = any(
        k in name
        for k in (
            "水果粥", "南瓜粥", "红薯粥", "红枣", "菠萝粥", "木瓜", "白粥", "八宝粥",
            "蛋挞", "蛋黄酥", "叉烧酥", "流沙包", "黑米糕", "萝卜糕", "南瓜饼",
            "开胃果", "冰冻大枣", "话梅", "腌椒黄豆", "香椿苗", "萝卜干",
        )
    )
    if not light_only:
        meals.add("lunch")
        meals.add("dinner")

    if not meals:
        meals.update(("lunch", "dinner"))
    return sorted(meals)


def get_meal_period_by_time(now: Optional[datetime] = None) -> Tuple[str, datetime]:
    """根据当前 Asia/Shanghai 时间自动判断餐次。"""
    tz = ZoneInfo(TIMEZONE)
    dt = now.astimezone(tz) if now is not None else datetime.now(tz)
    hour = dt.hour
    if 5 <= hour < 10:
        return "breakfast", dt
    if 10 <= hour < 14:
        return "lunch", dt
    if 14 <= hour < 17:
        return "snack", dt
    if 17 <= hour < 21:
        return "dinner", dt
    return "supper", dt


# ===================== 食谱库缓存构建 =====================
_LIB_CACHE: Dict[str, object] = {
    "img_dir": None,
    "mtime": None,
    "by_meal": None,
    "all_disk": None,
    "stats": None,
}


def invalidate_food_library_cache() -> None:
    _LIB_CACHE["mtime"] = None


def build_food_library(img_dir: str) -> Dict[str, Dict[str, dict]]:
    """
    扫描 img_dir，清洗文件名并按标准化菜名聚合，融合精选日常菜品。
    返回结构:
        {
            "breakfast": {dish_name: {"name": ..., "images": [...], "tag": ..., "emoji": ..., "source": "disk"|"curated"}},
            "lunch": ...,
            "dinner": ...,
            "snack": ...,
            "supper": ...,
            "feast": ...,
        }
    """
    try:
        dir_mtime = os.path.getmtime(img_dir) if os.path.isdir(img_dir) else -1
    except OSError:
        dir_mtime = -1

    if (
        _LIB_CACHE["by_meal"] is not None
        and _LIB_CACHE["img_dir"] == img_dir
        and _LIB_CACHE["mtime"] == dir_mtime
    ):
        return _LIB_CACHE["by_meal"]  # type: ignore[return-value]

    # 1. 扫描磁盘有效图片，按标准化菜名分组
    disk_groups: Dict[str, List[str]] = defaultdict(list)
    if os.path.isdir(img_dir):
        for fn in sorted(os.listdir(img_dir)):
            ext = os.path.splitext(fn)[1].lower()
            if ext not in VALID_IMAGE_EXTS:
                continue
            full_path = os.path.join(img_dir, fn)
            if not os.path.isfile(full_path):
                continue
            clean_name = normalize_food_name(fn)
            if not clean_name:
                continue
            disk_groups[clean_name].append(fn)

    by_meal: Dict[str, Dict[str, dict]] = {
        "breakfast": {},
        "lunch": {},
        "dinner": {},
        "snack": {},
        "supper": {},
        "feast": {},
    }

    for dish_name, files in disk_groups.items():
        meals = _classify_disk_dish(dish_name)
        for meal in meals:
            by_meal[meal][dish_name] = {
                "name": dish_name,
                "images": list(files),
                "tag": get_dish_tag(dish_name, meal),
                "emoji": get_dish_emoji(dish_name, meal),
                "source": "disk",
            }

    # 2. 融合精选日常外卖/家常菜品（尽量匹配本地已有实拍图）
    disk_names = list(disk_groups.keys())
    for meal, items in CURATED_EVERYDAY_FOODS.items():
        for dish_name, tag, emoji in items:
            if dish_name in by_meal[meal]:
                by_meal[meal][dish_name]["tag"] = tag
                continue
            matched_images: List[str] = []
            if dish_name in disk_groups:
                matched_images = list(disk_groups[dish_name])
            else:
                # 若本地有包含该核心菜名的实拍图（如 "小龙虾" -> "蒜蓉小龙虾"），优先借用
                for dn in disk_names:
                    if len(dn) >= 2 and (dn in dish_name or dish_name in dn) and not is_feast_dish(dn):
                        matched_images = list(disk_groups[dn])
                        break
            by_meal[meal][dish_name] = {
                "name": dish_name,
                "images": matched_images,
                "tag": tag,
                "emoji": emoji,
                "source": "disk" if matched_images else "curated",
            }

    _LIB_CACHE["img_dir"] = img_dir
    _LIB_CACHE["mtime"] = dir_mtime
    _LIB_CACHE["by_meal"] = by_meal
    _LIB_CACHE["all_disk"] = disk_groups
    return by_meal


def _materialize_dish(dish: dict, img_dir: str) -> dict:
    imgs = dish.get("images") or []
    img_file = random.choice(imgs) if imgs else None
    img_path = os.path.join(img_dir, img_file) if img_file else None
    return {
        "name": dish["name"],
        "image_file": img_file,
        "image_path": img_path,
        "tag": dish["tag"],
        "emoji": dish["emoji"],
        "source": dish["source"],
    }


def pick_dishes(
    meal_type: str,
    count: int,
    recent_names: Sequence[str],
    img_dir: str,
) -> List[dict]:
    """
    从指定餐次中等概率抽取 count 道不重复菜品（避开 recent_names）。
    每道菜返回一个 dict:
      {"name", "image_file", "image_path", "tag", "emoji", "source"}
    """
    lib = build_food_library(img_dir)
    pool = lib.get(meal_type) or lib.get("lunch") or {}
    if not pool:
        return []

    recent_set = set(recent_names)
    candidates = [dish for name, dish in pool.items() if name not in recent_set]
    if len(candidates) < count:
        # 历史记录占满时，补足其余菜品
        remaining = [dish for name, dish in pool.items() if name in recent_set]
        random.shuffle(remaining)
        candidates.extend(remaining)

    k = max(1, min(count, len(candidates)))
    chosen = random.sample(candidates, k)
    return [_materialize_dish(dish, img_dir) for dish in chosen]


def pick_three_meals(
    recent_names: Sequence[str],
    img_dir: str,
) -> List[dict]:
    """
    一日三餐模式：分别从 breakfast、lunch、dinner 池各抽 1 道菜，
    尊重近期历史去重，并保证三道菜互不重名，附带餐段徽章元数据。
    """
    used = list(recent_names)
    results: List[dict] = []
    for meal_slot, meal_label, meal_short in THREE_MEALS_SLOTS:
        picked = pick_dishes(meal_slot, 1, used, img_dir)
        if not picked:
            continue
        dish = picked[0]
        used.append(dish["name"])
        slot_meta = MEAL_META.get(meal_slot) or MEAL_META["lunch"]
        dish["meal_slot"] = meal_slot
        dish["meal_label"] = meal_label
        dish["meal_short"] = meal_short
        dish["meal_accent"] = slot_meta["accent"]
        results.append(dish)
    return results


def pick_dishes_by_flavor(
    flavor_key: str,
    count: int,
    recent_names: Sequence[str],
    img_dir: str,
) -> List[dict]:
    """
    按口味/品类关键词遍历全菜品池（排除 feast 池）抽菜。
    - 针对 drink 额外融合 CURATED_DRINKS，若仍不足则回退 snack 池。
    - 其他口味若无匹配则返回空列表，由上层优雅回退。
    """
    rule = FLAVOR_RULES.get(flavor_key)
    if not rule:
        return []

    keywords = rule["keywords"]
    lib = build_food_library(img_dir)
    disk_groups = _LIB_CACHE.get("all_disk") or {}
    disk_names = list(disk_groups.keys())

    matched_pool: Dict[str, dict] = {}
    for meal_key in ("breakfast", "lunch", "dinner", "snack", "supper"):
        for dish_name, dish in (lib.get(meal_key) or {}).items():
            if dish_name in matched_pool:
                continue
            haystack = f"{dish_name} {dish.get('tag', '')}"
            if any(kw in haystack for kw in keywords):
                matched_pool[dish_name] = dish

    if flavor_key == "drink":
        for drink_name, tag, emoji in CURATED_DRINKS:
            if drink_name in matched_pool:
                continue
            matched_images: List[str] = []
            if drink_name in disk_groups:
                matched_images = list(disk_groups[drink_name])
            else:
                for dn in disk_names:
                    if len(dn) >= 2 and (dn in drink_name or drink_name in dn) and not is_feast_dish(dn):
                        matched_images = list(disk_groups[dn])
                        break
            matched_pool[drink_name] = {
                "name": drink_name,
                "images": matched_images,
                "tag": tag,
                "emoji": emoji,
                "source": "disk" if matched_images else "curated",
            }
        if len(matched_pool) < count:
            for dish_name, dish in (lib.get("snack") or {}).items():
                matched_pool.setdefault(dish_name, dish)

    if not matched_pool:
        return []

    recent_set = set(recent_names)
    candidates = [dish for name, dish in matched_pool.items() if name not in recent_set]
    if len(candidates) < count:
        remaining = [dish for name, dish in matched_pool.items() if name in recent_set]
        random.shuffle(remaining)
        candidates.extend(remaining)

    k = max(1, min(count, len(candidates)))
    chosen = random.sample(candidates, k)
    return [_materialize_dish(dish, img_dir) for dish in chosen]


def get_food_list(food_type: str, img_dir: str = "/home/ubuntu/XCW/Hoshino/res/img/foods") -> List[str]:
    """兼容旧接口：返回指定餐次去重后的代表性图片文件名列表。"""
    lib = build_food_library(img_dir)
    pool = lib.get(food_type) or {}
    return [d["images"][0] for d in pool.values() if d.get("images")]

