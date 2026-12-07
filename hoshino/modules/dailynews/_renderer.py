# -*- coding: utf-8 -*-
"""2x Retina HTML-to-JPEG renderer for dailynews cards."""
from __future__ import annotations

import base64
from pathlib import Path
from typing import Any, Dict

from jinja2 import Environment, FileSystemLoader, select_autoescape

from hoshino.util.browser import new_context

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
CARD_WIDTH = 620
JPEG_QUALITY = 90

_jinja_env = Environment(
    loader=FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


def render_dailynews_html(data: Dict[str, Any]) -> str:
    """Render the dailynews Jinja2 template into standalone HTML."""
    template = _jinja_env.get_template("dailynews_card.html")
    news_list = list(data.get("news") or [])
    moyu = data.get("moyu")
    return template.render(
        date=data.get("date", ""),
        day_of_week=data.get("day_of_week", ""),
        lunar_date=data.get("lunar_date", ""),
        news=news_list,
        tip=data.get("tip", ""),
        news_count=len(news_list),
        moyu=moyu if isinstance(moyu, dict) and moyu else None,
    )


async def render_dailynews_card(data: Dict[str, Any]) -> str:
    """Render dailynews card via shared Playwright browser and return JPEG base64."""
    html = render_dailynews_html(data)
    async with new_context(
        viewport={"width": CARD_WIDTH, "height": 800},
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
