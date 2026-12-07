"""2x Retina Bento Grid report renderer using shared hoshino.util.browser singleton."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict

from jinja2 import Environment, FileSystemLoader, select_autoescape

from hoshino.util.browser import new_context

from . import config

_jinja_env = Environment(
    loader=FileSystemLoader(str(config.TEMPLATE_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
)


async def render_report_card(
    group_name: str,
    report_type: str,
    period_label: str,
    summary: Dict[str, Any],
    stats: Dict[str, Any],
) -> Path:
    config.TEMP_DIR.mkdir(parents=True, exist_ok=True)
    template = _jinja_env.get_template("report_card.html")
    html_content = template.render(
        group_name=group_name,
        report_type=report_type,
        period_label=period_label,
        summary=summary,
        stats=stats,
    )

    out_path = config.TEMP_DIR / f"report_{int(time.time() * 1000)}.jpg"
    async with new_context(
        viewport={"width": config.CARD_VIEWPORT_WIDTH, "height": 1200},
        device_scale_factor=config.CARD_SCALE_FACTOR,
    ) as context:
        page = await context.new_page()
        await page.set_content(html_content, wait_until="domcontentloaded", timeout=15000)
        await page.locator(".canvas").screenshot(
            path=str(out_path),
            type="jpeg",
            quality=config.CARD_JPEG_QUALITY,
        )
    return out_path
