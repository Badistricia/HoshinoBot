# -*- coding: utf-8 -*-
"""2x Retina weather card renderer via shared Playwright browser context."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict, List

from jinja2 import Environment, FileSystemLoader, select_autoescape

from hoshino.util.browser import new_context

from .weather_api import WeatherReport

MODULE_DIR = Path(__file__).resolve().parent
TEMPLATE_DIR = MODULE_DIR / "templates"
TEMP_DIR = MODULE_DIR / "temp"

CARD_WIDTH = 720
CARD_SCALE_FACTOR = 2
CARD_JPEG_QUALITY = 90

_jinja_env = Environment(
    loader=FileSystemLoader(str(TEMPLATE_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
)


def _build_daily_rows(report: WeatherReport) -> List[Dict[str, Any]]:
    if not report.daily:
        return []
    global_min = min(d.temp_min for d in report.daily)
    global_max = max(d.temp_max for d in report.daily)
    span = max(global_max - global_min, 1.0)

    rows: List[Dict[str, Any]] = []
    for d in report.daily:
        left_pct = ((d.temp_min - global_min) / span) * 100.0
        width_pct = max(((d.temp_max - d.temp_min) / span) * 100.0, 10.0)
        if left_pct + width_pct > 100.0:
            left_pct = max(0.0, 100.0 - width_pct)
        rows.append(
            {
                "day_label": d.day_label,
                "icon": d.icon,
                "condition": d.condition,
                "precip_prob": d.precip_prob,
                "temp_min": d.temp_min,
                "temp_max": d.temp_max,
                "bar_left_pct": round(left_pct, 2),
                "bar_width_pct": round(width_pct, 2),
            }
        )
    return rows


async def render_weather_card(report: WeatherReport) -> Path:
    """Render a 720px 2x Retina JPEG 90 weather card and return its file path."""
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    template = _jinja_env.get_template("weather_card.html")
    html_content = template.render(
        report=report,
        daily_rows=_build_daily_rows(report),
    )

    out_path = TEMP_DIR / f"weather_{int(time.time() * 1000)}.jpg"
    async with new_context(
        viewport={"width": CARD_WIDTH, "height": 900},
        device_scale_factor=CARD_SCALE_FACTOR,
    ) as context:
        page = await context.new_page()
        await page.set_content(html_content, wait_until="domcontentloaded", timeout=15000)
        await page.locator(".weather-card").screenshot(
            path=str(out_path),
            type="jpeg",
            quality=CARD_JPEG_QUALITY,
        )
    return out_path
