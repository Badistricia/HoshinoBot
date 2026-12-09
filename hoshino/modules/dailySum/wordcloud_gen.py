"""Group & personal wordcloud generator powered by jieba + wordcloud + Pillow."""
from __future__ import annotations

import os
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

import jieba
from PIL import Image, ImageDraw, ImageFont
from wordcloud import WordCloud

from . import config
from .store import strip_urls_for_wordcloud

# Suppress jieba startup info spam
jieba.setLogLevel(30)

_PCR_DICT_LOADED = False


def _ensure_pcr_jieba_dict() -> None:
    global _PCR_DICT_LOADED
    if _PCR_DICT_LOADED:
        return
    _PCR_DICT_LOADED = True
    try:
        from hoshino.modules.priconne import _pcr_data
        for names in _pcr_data.CHARA_NAME.values():
            for n in names:
                w = str(n).strip()
                if 2 <= len(w) <= 8 and "（" not in w and "(" not in w:
                    jieba.add_word(w, freq=5000)
    except Exception:
        pass


STOPWORDS = {
    "的", "了", "是", "我", "你", "他", "她", "它", "们", "在", "有", "和", "就", "不", "人", "都",
    "一", "一个", "上", "也", "很", "到", "说", "要", "去", "会", "着", "没有", "看", "好", "自己",
    "这", "那", "什么", "怎么", "这个", "那个", "啊", "吧", "呢", "吗", "哦", "嗯", "呀", "啦", "嘛",
    "哈哈", "哈哈哈", "哈哈哈哈", "确实", "可以", "不是", "还是", "就是", "感觉", "知道", "觉得",
    "真的", "现在", "时候", "因为", "所以", "但是", "如果", "已经", "这么", "那么", "一下", "一点",
    "有点", "比较", "可能", "应该", "其实", "然后", "不过", "还有", "只是", "一样", "今天", "明天",
    "昨天", "什么样", "东西", "问题", "起来", "出来", "过来", "下来", "里面", "不会", "不能", "不要",
    "图片", "表情", "动画表情", "转发", "消息", "群聊", "http", "https", "www", "com", "cn",
    "file", "url", "type", "sub", "jpg", "jpeg", "png", "gif", "webp", "summary", "size", "cq",
    "这种", "这样", "那种", "我们", "你们", "他们", "为什么", "直接", "好像", "不到", "估计",
    "的话", "肯定", "本来", "只要", "而且", "要么", "一般", "主要", "反正", "经常", "一直",
    "有没有", "这是", "不用", "其他", "很多", "太多", "不够", "还好", "我要", "不了", "这次",
}

_VALID_TOKEN_RE = re.compile(r"^[\u4e00-\u9fa5A-Za-z0-9_]{2,16}$")

_FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    str(config.MODULE_DIR / "msyh.ttc"),
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
]


def _find_font() -> Optional[str]:
    for p in _FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


def generate_wordcloud_image(
    messages: List[Dict[str, Any]],
    title: str,
    subtitle: str,
) -> Optional[Path]:
    """Generate a crisp 1200x880 JPEG wordcloud card with header; returns None if not enough words."""
    _ensure_pcr_jieba_dict()
    freq: Counter[str] = Counter()
    for m in messages:
        cleaned = strip_urls_for_wordcloud(m.get("content") or "")
        for tok in jieba.cut(cleaned):
            w = tok.strip().lower()
            if not w or w in STOPWORDS or w.isdigit():
                continue
            if _VALID_TOKEN_RE.match(w):
                freq[w] += 1

    if len(freq) < 3:
        return None

    font_path = _find_font()
    wc = WordCloud(
        font_path=font_path,
        width=1200,
        height=760,
        background_color="#ffffff",
        max_words=config.WORDCLOUD_MAX_WORDS,
        colormap="tab10",
        prefer_horizontal=0.85,
        margin=6,
        collocations=False,
        random_state=42,
    ).generate_from_frequencies(freq)

    wc_img = wc.to_image().convert("RGB")

    # Compose clean header + wordcloud card
    canvas_w, header_h, pad = 1240, 108, 20
    canvas_h = header_h + wc_img.height + pad * 2
    canvas = Image.new("RGB", (canvas_w, canvas_h), "#f3f5f9")
    draw = ImageDraw.Draw(canvas)

    # White rounded card container
    draw.rounded_rectangle(
        [(pad, pad), (canvas_w - pad, canvas_h - pad)],
        radius=20,
        fill="#ffffff",
        outline="#e2e8f0",
        width=2,
    )

    try:
        title_font = ImageFont.truetype(font_path, 34) if font_path else ImageFont.load_default()
        sub_font = ImageFont.truetype(font_path, 20) if font_path else ImageFont.load_default()
    except Exception:
        title_font = ImageFont.load_default()
        sub_font = ImageFont.load_default()

    draw.text((44, 34), title, fill="#0f172a", font=title_font)
    draw.text((44, 82), subtitle, fill="#64748b", font=sub_font)

    canvas.paste(wc_img, (pad + 1, header_h + 6))

    config.TEMP_DIR.mkdir(parents=True, exist_ok=True)
    out_path = config.TEMP_DIR / f"wc_{int(time.time() * 1000)}.jpg"
    canvas.save(str(out_path), format="JPEG", quality=config.CARD_JPEG_QUALITY, optimize=True)
    return out_path
