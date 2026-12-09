"""Configuration constants, regex patterns, and emoji mappings for the vibe plugin."""
from __future__ import annotations

import re
from typing import Dict, List, Tuple

# 冷却时间（秒）与每日上限
EMOJI_COOLDOWN_SECONDS: int = 120
DAILY_EMOJI_LIMIT: int = 25
SPEAK_COOLDOWN_SECONDS: int = 480
DAILY_SPEAK_LIMIT: int = 15

# 极低频 PCR 语音彩蛋独立冷却与每日上限（防止刷屏）
VOICE_COOLDOWN_SECONDS: int = 1800
DAILY_VOICE_LIMIT: int = 3
VOICE_EASTER_EGG_PROB: float = 0.04  # 4% 极低概率

# 文本长度边界
MSG_MIN_LEN: int = 2
MSG_MAX_LEN: int = 24
QUOTE_MIN_LEN: int = 3
QUOTE_MAX_LEN: int = 22

# 近 3 天（72 小时）历史短句检索参数（已停用，保留常量兼容）
QUOTE_LOOKBACK_HOURS: int = 72
QUOTE_RECENT_MEMORY_SIZE: int = 20
QUOTE_ACTIVE_USER_LIMIT: int = 25
QUOTE_SAMPLE_USERS: int = 10
QUOTE_PER_USER_MSG_LIMIT: int = 30

# 触发概率
EMOJI_EMOTION_PROB: float = 0.12      # 命中情绪关键词时的贴表情概率
EMOJI_RANDOM_PROB: float = 0.03       # 普通干净短消息的随机贴表情概率
ECHO_CONSECUTIVE_PROB: float = 0.20   # 连续 2 人发同一短句时的轻复读概率
ECHO_SINGLE_PROB: float = 0.018       # 单人发短句时的轻复读概率
# QUOTE_PROB: float = 0.015           # 已关闭：群友反馈随机发 3 天内历史消息太伪人
QUOTE_PROB: float = 0.0

# 经典 ≥3 次连续同消息跟风复读（原 random_repeater）递进概率
REPEAT_MIN_STREAK: int = 3
REPEAT_STREAK_PROBS: Dict[int, float] = {
    3: 0.35,
    4: 0.60,
}
REPEAT_MAX_PROB: float = 0.85         # 5 次及以上跟风复读概率

# 高辨识度 PCR 黑话/经典梗 -> 语音池 key（仅精准命中，绝不模糊误触，零网络延迟）
VOICE_KEYWORD_RULES: List[Tuple[str, re.Pattern[str]]] = [
    ("laowu", re.compile(r"(?:老吴|撼地掌|哈基米)")),
    ("scold", re.compile(r"(?:杂鱼杂鱼|大变态|变态绅士|不审者)")),
    ("kyaru", re.compile(r"(?:凯留|凯露|臭鼬|水黑|春黑|黑猫)")),
    ("kyoka", re.compile(r"(?:小仓唯|镜华|xcw)", re.IGNORECASE)),
    ("c1058", re.compile(r"(?:佩可莉姆|贪吃佩可|水吃)")),
    ("c1059", re.compile(r"(?:可可萝|白毛妈|水妈|春妈)")),
    ("c1002", re.compile(r"(?:对不起优衣|优衣)")),
    ("c1010", re.compile(r"(?:咕噜灵波|真步)")),
    ("c1028", re.compile(r"(?:充电宝|咲恋)")),
    ("c1071", re.compile(r"(?:克总|克莉丝提娜)")),
    ("c1061", re.compile(r"(?:矛依未|511)")),
    ("c1070", re.compile(r"(?:似似花|nnk)", re.IGNORECASE)),
    ("c1044", re.compile(r"(?:伊莉亚|yly)", re.IGNORECASE)),
]

# 精选 QQ 表情 ID 说明（供 NapCat set_msg_emoji_like 使用）
EMOJI_CATALOG: Dict[int, str] = {
    16: "酷",
    49: "拥抱",
    66: "爱心",
    76: "赞",
    99: "鼓掌",
    182: "笑哭",
    268: "吃瓜/惊",
    319: "比心",
}

# 普通短消息随机贴表情候选池
DEFAULT_EMOJI_POOL: Tuple[int, ...] = (66, 76, 182, 99, 49, 319, 268, 16)

# 情绪正则匹配表：(情绪标签, 编译后的正则, 对应表情 ID 列表)
EMOTION_EMOJI_RULES: List[Tuple[str, re.Pattern[str], Tuple[int, ...]]] = [
    (
        "大笑",
        re.compile(r"(?:哈哈+|笑死|绷不住|好笑|乐死|233+|hhh+|haha|lmao)", re.IGNORECASE),
        (182, 99),
    ),
    (
        "夸夸",
        re.compile(r"(?:厉害|牛逼|牛哇|牛啊|太强|强啊|绝了|好耶|真棒|不错|大佬|nb|nice|tql)", re.IGNORECASE),
        (76, 99, 16),
    ),
    (
        "问候",
        re.compile(r"(?:早安|早上好|晚安|午安|早呀|晚安安|新年好|元旦快乐|生日快乐|辛苦了)"),
        (66, 49, 76),
    ),
    (
        "可爱",
        re.compile(r"(?:可爱|好萌|贴贴|抱抱|爱你|爱了|喜欢|么么|awsl|喵)", re.IGNORECASE),
        (319, 66, 49),
    ),
    (
        "震惊",
        re.compile(r"(?:卧槽|我草|离谱|震惊|居然|竟然|吃瓜|逆天|啊这|好家伙|什么鬼)"),
        (268, 182),
    ),
]

# 消息清洗与排除规则
CQ_CODE_RE = re.compile(r"\[CQ:", re.IGNORECASE)
CQ_SEGMENT_RE = re.compile(r"\[CQ:([a-zA-Z0-9_-]+)(?:,([^\]]*))?\]")
CQ_VOLATILE_PARAMS = frozenset({"url", "file_size", "rkey"})
URL_RE = re.compile(r"https?://", re.IGNORECASE)
PURE_DIGIT_OR_SYMBOL_RE = re.compile(r"^[\d\W_]+$")
COMMAND_PREFIX_RE = re.compile(r"^[/!！.#。\\]")
COMMAND_KEYWORD_RE = re.compile(
    r"(?:点歌|搜歌曲|我想听|搜图|识图|搜番|查番|找鸡|kfc|语录|入典|导入精华|同步精华|"
    r"天气|重开|日报|周报|词云|早报|刷新早报|摸鱼|运势|抽签|人品|epic|喜加一|v我50|疯狂星期四|"
    r"语音|猜语音|听音识人|骂我|^老吴$|叫老吴|老吴叫|来声老吴|老吴撼地掌|启用|禁用|重载|重启|lssv|护头|夺舍|vibe|互动状态)",
    re.IGNORECASE,
)
