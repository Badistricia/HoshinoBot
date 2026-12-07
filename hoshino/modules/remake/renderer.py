# -*- coding: utf-8 -*-
"""2x Retina JPEG 90 card renderer for the remake plugin."""
from __future__ import annotations

import random
import time
from pathlib import Path
from typing import Any, Dict, List

from jinja2 import Environment, FileSystemLoader, select_autoescape

from hoshino.util.browser import new_context

from . import data
from .engine import LifeSummary

MODULE_DIR = Path(__file__).resolve().parent
TEMPLATE_DIR = MODULE_DIR / "templates"
TEMP_DIR = MODULE_DIR / "temp"

CARD_WIDTH = 740
CARD_SCALE_FACTOR = 2
CARD_JPEG_QUALITY = 90

_jinja_env = Environment(
    loader=FileSystemLoader(str(TEMPLATE_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
)


def _build_stat_rows(summary: LifeSummary) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for key, label in data.STAT_NAMES:
        base_val = summary.base_stats.get(key, 0)
        final_val = summary.final_stats.get(key, 0)
        pct = min(100, max(4 if final_val > 0 else 0, round(final_val / 15 * 100)))
        rows.append(
            {
                "key": key,
                "label": label,
                "base": base_val,
                "final": final_val,
                "pct": pct,
            }
        )
    return rows


async def render_remake_card(summary: LifeSummary) -> Path:
    """Render a LifeSummary into a 740px 2x Retina JPEG 90 archive card."""
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    template = _jinja_env.get_template("remake_card.html")
    html_content = template.render(
        summary=summary,
        stat_rows=_build_stat_rows(summary),
    )

    out_path = TEMP_DIR / f"remake_{int(time.time() * 1000)}_{random.randint(100, 999)}.jpg"
    async with new_context(
        viewport={"width": CARD_WIDTH, "height": 1200},
        device_scale_factor=CARD_SCALE_FACTOR,
    ) as context:
        page = await context.new_page()
        await page.set_content(html_content, wait_until="domcontentloaded", timeout=15000)
        await page.locator(".canvas").screenshot(
            path=str(out_path),
            type="jpeg",
            quality=CARD_JPEG_QUALITY,
        )
    return out_path
