# -*- coding: utf-8 -*-
"""2x Retina HTML-to-JPEG renderer for Epic Games freebie cards."""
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


def render_epic_html(data: Dict[str, Any]) -> str:
    """Render the Epic freebie Jinja2 template into standalone HTML."""
    template = _jinja_env.get_template("epic_card.html")
    free_now = list(data.get("free_now") or [])
    upcoming = list(data.get("upcoming") or [])
    return template.render(
        date=data.get("date", ""),
        fetched_at=data.get("fetched_at", ""),
        free_now=free_now,
        upcoming=upcoming,
        free_count=len(free_now),
        upcoming_count=len(upcoming),
    )


async def render_epic_card(data: Dict[str, Any]) -> str:
    """Render Epic freebie card via shared Playwright browser and return JPEG base64."""
    html = render_epic_html(data)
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
