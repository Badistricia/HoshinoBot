# -*- coding: utf-8 -*-
"""基于 hoshino.util.browser 的 2x Retina 音乐卡片渲染器。"""
from __future__ import annotations

import base64
from pathlib import Path
from typing import Any, Dict

from jinja2 import Environment, FileSystemLoader, select_autoescape

from hoshino.util.browser import new_context

TEMPLATE_DIR = Path(__file__).resolve().parent / "templates"
CARD_WIDTH = 540
DEVICE_SCALE_FACTOR = 2
JPEG_QUALITY = 90

_jinja_env = Environment(
    loader=FileSystemLoader(str(TEMPLATE_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


def render_music_html(detail: Dict[str, Any]) -> str:
    """将结构化歌曲详情渲染为完整 HTML。"""
    template = _jinja_env.get_template("music_card.html")
    return template.render(**detail)


async def render_music_card(detail: Dict[str, Any]) -> bytes:
    """使用共享 Playwright 浏览器渲染 2x Retina JPEG 卡片字节流。"""
    html = render_music_html(detail)
    async with new_context(
        viewport={"width": CARD_WIDTH, "height": 420},
        device_scale_factor=DEVICE_SCALE_FACTOR,
    ) as context:
        page = await context.new_page()
        try:
            await page.set_content(html, wait_until="load", timeout=10000)
            await page.evaluate(
                "() => document.fonts ? document.fonts.ready : Promise.resolve()"
            )
            card = page.locator(".card-canvas")
            return await card.screenshot(type="jpeg", quality=JPEG_QUALITY)
        finally:
            try:
                await page.close()
            except Exception:
                pass


async def render_music_card_b64(detail: Dict[str, Any]) -> str:
    """渲染 2x 音乐卡片并返回可直接用于 base64:// 的 ASCII 字符串。"""
    img_bytes = await render_music_card(detail)
    return base64.b64encode(img_bytes).decode("ascii")
