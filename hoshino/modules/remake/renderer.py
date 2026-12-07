# -*- coding: utf-8 -*-
"""2x Retina JPEG 90 card renderer for the remake plugin."""
from __future__ import annotations

import random
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from jinja2 import Environment, FileSystemLoader, select_autoescape

from hoshino.util.browser import new_context

from .engine import LifeSummary, get_reincarnation_title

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


def _rank_unlock_hint(rank: str) -> str:
    r = str(rank).upper()
    if r in ("S", "SSR"):
        return "已解锁传说天赋！"
    if r in ("B", "A"):
        return "已解锁史诗 · 达 S 级解锁传说"
    return "达 B 级解锁史诗 · 达 S 级解锁传说"


async def render_remake_card(
    summary: LifeSummary,
    talent_pool: Optional[List[Dict[str, Any]]] = None,
    daily_roll_count: int = 0,
    daily_roll_limit: int = 5,
    tms: int = 1,
    reincarnation_title: str = "",
    total_achievements: int = 0,
    catalog_total: int = 0,
    new_achievement_ids: Optional[Sequence[int]] = None,
) -> Path:
    """Render a LifeSummary into a 740px 2x Retina JPEG 90 archive card."""
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    template = _jinja_env.get_template("remake_card.html")
    default_title, reincarnation_tier = get_reincarnation_title(total_achievements)
    title_text = str(reincarnation_title or "").strip() or (default_title if catalog_total > 0 else "")
    new_ach_set = {int(x) for x in (new_achievement_ids or ())}
    html_content = template.render(
        summary=summary,
        stat_rows=summary.stat_rows,
        talent_pool=talent_pool,
        daily_roll_count=daily_roll_count,
        daily_roll_limit=daily_roll_limit,
        tms=max(1, int(tms)),
        rank_unlock_hint=_rank_unlock_hint(summary.rank),
        reincarnation_title=title_text,
        reincarnation_tier=reincarnation_tier,
        total_achievements=max(0, int(total_achievements)),
        catalog_total=max(0, int(catalog_total)),
        new_ach_set=new_ach_set,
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
