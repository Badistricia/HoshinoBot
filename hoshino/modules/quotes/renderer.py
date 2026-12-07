"""2x Retina museum quote card renderer using shared hoshino.util.browser singleton."""
from __future__ import annotations

import base64
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx
from jinja2 import Environment, FileSystemLoader, select_autoescape

from hoshino.util.browser import new_context

logger = logging.getLogger("quotes.renderer")

MODULE_DIR = Path(__file__).resolve().parent
TEMPLATE_DIR = MODULE_DIR / "templates"
TEMP_DIR = MODULE_DIR / "temp"

CARD_WIDTH = 760
CARD_SCALE_FACTOR = 2
CARD_JPEG_QUALITY = 90
CN_TZ = timezone(timedelta(hours=8))

_jinja_env = Environment(
    loader=FileSystemLoader(str(TEMPLATE_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
)


async def _fetch_avatar_data_uri(author_id: int) -> Optional[str]:
    """Prefetch QQ avatar as a Base64 data URI; return None on failure."""
    url = f"http://q1.qlogo.cn/g?b=qq&nk={int(author_id)}&s=640"
    try:
        async with httpx.AsyncClient(timeout=8.0, follow_redirects=True) as client:
            resp = await client.get(url)
        if resp.status_code == 200 and resp.content:
            ctype = (resp.headers.get("content-type") or "image/jpeg").split(";")[0].strip()
            if not ctype.startswith("image/"):
                ctype = "image/jpeg"
            b64 = base64.b64encode(resp.content).decode("ascii")
            return f"data:{ctype};base64,{b64}"
    except Exception as exc:
        logger.warning("Failed to fetch QQ avatar for %s: %s", author_id, exc)
    return None


def _pick_typography(content: str) -> tuple[int, float]:
    """Scale quote typography gently by character count."""
    length = len(content)
    if length <= 28:
        return 26, 1.65
    if length <= 80:
        return 22, 1.7
    if length <= 180:
        return 19, 1.72
    return 17, 1.72


async def render_quote_card(
    quote_id: int,
    author_id: int,
    author_name: str,
    content: str,
    created_at: int,
) -> Path:
    """Render a 760px-wide 2x Retina JPEG (quality 90) quote card and return its Path."""
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    avatar_data_uri = await _fetch_avatar_data_uri(author_id)

    clean_name = (author_name or str(author_id)).strip()
    author_initial = clean_name[0].upper() if clean_name else "?"
    date_str = datetime.fromtimestamp(int(created_at), tz=CN_TZ).strftime("%Y-%m-%d")
    font_size, line_height = _pick_typography(content)

    template = _jinja_env.get_template("quote_card.html")
    html_content = template.render(
        quote_id=int(quote_id),
        author_name=clean_name,
        author_initial=author_initial,
        content=content,
        date_str=date_str,
        avatar_data_uri=avatar_data_uri,
        font_size=font_size,
        line_height=line_height,
    )

    out_path = TEMP_DIR / f"quote_{int(quote_id)}_{int(time.time() * 1000)}.jpg"
    async with new_context(
        viewport={"width": CARD_WIDTH, "height": 900},
        device_scale_factor=CARD_SCALE_FACTOR,
    ) as context:
        page = await context.new_page()
        await page.set_content(html_content, wait_until="domcontentloaded", timeout=15000)
        await page.locator(".card-canvas").screenshot(
            path=str(out_path),
            type="jpeg",
            quality=CARD_JPEG_QUALITY,
        )
    return out_path
