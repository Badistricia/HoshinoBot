# -*- coding: utf-8 -*-
"""HTML + Playwright 2x intelligence dossier card renderer."""
from __future__ import annotations

import base64
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

from jinja2 import Environment, FileSystemLoader, select_autoescape

from ._config import TEMPLATES_DIR
from ._engines import EngineStatus, SearchHit

logger = logging.getLogger("hoshino.modules.picsearch.renderer")

_JINJA_ENV = Environment(
    loader=FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
    trim_blocks=True,
    lstrip_blocks=True,
)

_MODE_META = {
    "pic": {
        "label": "多引擎搜图",
        "title": "反向搜图情报档案",
        "subtitle": "SauceNAO · IQDB · Yandex 并发检索",
        "list_title": "高相关出处命中",
    },
    "anime": {
        "label": "番剧定位",
        "title": "动画帧溯源档案",
        "subtitle": "Trace.moe + AniList 精确时间轴定位",
        "list_title": "候选番剧列表",
    },
    "coser": {
        "label": "找鸡 / COSER 溯源",
        "title": "Coser 与原图出处研判",
        "subtitle": "Yandex · SauceNAO · IQDB + AI 线索融合",
        "list_title": "多引擎原始网页线索",
    },
}

_ERROR_LABELS = {
    "timeout": "超时",
    "blocked": "被盾",
    "captcha": "验证码",
    "rate_limited": "限流",
    "upload_failed": "上传失败",
}


def _shorten_url(url: str, max_len: int = 56) -> str:
    if not url:
        return ""
    try:
        p = urlparse(url)
        display = f"{p.netloc.removeprefix('www.')}{p.path}"
        if p.query and len(display) < max_len - 8:
            display = f"{display}?{p.query}"
    except Exception:
        display = url
    if len(display) > max_len:
        return display[: max_len - 1] + "…"
    return display


def _engine_css_class(engine: str) -> str:
    mapping = {
        "Ascii2D": "eng-ascii2d",
        "Yandex": "eng-yandex",
        "百度识图": "eng-baidu",
        "Trace.moe": "eng-tracemoe",
    }
    return mapping.get(engine, "")


def _engine_short_name(engine: str) -> str:
    mapping = {
        "SauceNAO": "SAUCE",
        "Ascii2D": "A2D",
        "Yandex": "YNDX",
        "百度识图": "BAIDU",
        "Trace.moe": "TRACE",
    }
    return mapping.get(engine, "IMG")


def render_search_html(
    *,
    mode: str,
    query_thumb_b64: str,
    image_dims: str,
    elapsed_sec: float,
    statuses: List[EngineStatus],
    hits: List[SearchHit],
    tags: Optional[List[str]] = None,
    ai_clues: Optional[Dict[str, Any]] = None,
) -> str:
    """Render the Jinja2 HTML for the intelligence dossier card."""
    meta = _MODE_META.get(mode, _MODE_META["pic"])

    formatted_statuses = []
    for st in statuses:
        err_label = _ERROR_LABELS.get(st.error, st.error or "异常")
        if len(err_label) > 10:
            err_label = err_label[:9] + "…"
        formatted_statuses.append(
            {
                "name": st.name,
                "ok": st.ok,
                "count": st.count,
                "error_label": err_label,
            }
        )

    top_anime = None
    display_hits_src = hits[:6]
    if mode == "anime" and hits:
        first = hits[0]
        sim_pct = max(0, min(100, int(round(first.similarity or 0.0))))
        top_anime = {
            "title": first.title,
            "similarity": first.similarity,
            "sim_pct": sim_pct,
            "thumbnail_b64": first.thumbnail_b64,
            "extra": first.extra or {},
        }
        display_hits_src = hits[:6]

    formatted_hits = []
    for h in display_hits_src:
        extra_badge = ""
        if mode == "anime" and h.extra:
            ep = h.extra.get("episode") or ""
            t_from = h.extra.get("time_from") or ""
            extra_badge = f"{ep} {t_from}".strip()
        formatted_hits.append(
            {
                "engine": h.engine,
                "engine_cls": _engine_css_class(h.engine),
                "engine_short": _engine_short_name(h.engine),
                "title": h.title,
                "url": h.url,
                "short_url": _shorten_url(h.url),
                "similarity": h.similarity,
                "author": h.author,
                "site": h.site or "web",
                "thumbnail_b64": h.thumbnail_b64,
                "extra_badge": extra_badge,
            }
        )

    template = _JINJA_ENV.get_template("search_card.html")
    return template.render(
        mode=mode,
        mode_label=meta["label"],
        header_title=meta["title"],
        header_subtitle=meta["subtitle"],
        list_section_title=meta["list_title"],
        query_thumb_b64=query_thumb_b64,
        image_dims=image_dims,
        elapsed_text=f"{elapsed_sec:.1f}s",
        statuses=formatted_statuses,
        hits=formatted_hits,
        total_hits=len(hits),
        tags=tags or [],
        ai_clues=ai_clues,
        top_anime=top_anime,
        timestamp=datetime.now().strftime("%Y-%m-%d %H:%M"),
    )


async def render_search_card(
    *,
    mode: str,
    query_thumb_b64: str,
    image_dims: str,
    elapsed_sec: float,
    statuses: List[EngineStatus],
    hits: List[SearchHit],
    tags: Optional[List[str]] = None,
    ai_clues: Optional[Dict[str, Any]] = None,
) -> Optional[str]:
    """Render HTML card to a 2x JPEG image and return base64 string."""
    html_content = render_search_html(
        mode=mode,
        query_thumb_b64=query_thumb_b64,
        image_dims=image_dims,
        elapsed_sec=elapsed_sec,
        statuses=statuses,
        hits=hits,
        tags=tags,
        ai_clues=ai_clues,
    )

    try:
        from hoshino.util.browser import new_context

        async with new_context(
            viewport={"width": 620, "height": 800},
            device_scale_factor=2,
        ) as context:
            page = await context.new_page()
            try:
                await page.set_content(html_content, wait_until="load")
                root = await page.query_selector(".card-root")
                if root is not None:
                    img_bytes = await root.screenshot(type="jpeg", quality=90)
                else:
                    img_bytes = await page.screenshot(
                        type="jpeg",
                        quality=90,
                        full_page=True,
                    )
                return base64.b64encode(img_bytes).decode("ascii")
            finally:
                await page.close()
    except Exception as exc:
        logger.warning("Failed to render picsearch card via Playwright: %s", exc)
        return None
