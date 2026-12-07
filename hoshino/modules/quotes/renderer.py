"""2x Retina museum quote card renderer using shared hoshino.util.browser singleton."""
from __future__ import annotations

import base64
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

import httpx
from jinja2 import Environment, FileSystemLoader, select_autoescape

from hoshino.util.browser import new_context

logger = logging.getLogger("quotes.renderer")

MODULE_DIR = Path(__file__).resolve().parent
DATA_DIR = MODULE_DIR / "data"
TEMPLATE_DIR = MODULE_DIR / "templates"
TEMP_DIR = MODULE_DIR / "temp"

CARD_WIDTH = 760
CARD_SCALE_FACTOR = 2
CARD_JPEG_QUALITY = 90
CN_TZ = timezone(timedelta(hours=8))

_EXT_MIME = {
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}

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


def _load_local_images_data_uris(
    images: Optional[List[str]],
    data_dir: Optional[Path] = None,
) -> List[str]:
    """Load local quote images under data/images/ as Base64 Data URIs; skip missing ones."""
    if not images:
        return []
    base_data_dir = (data_dir or DATA_DIR).resolve()
    images_root = (base_data_dir / "images").resolve()
    result: List[str] = []
    for rel_path in images:
        if not isinstance(rel_path, str) or not rel_path.strip():
            continue
        rel = Path(rel_path.strip())
        if rel.is_absolute():
            logger.warning("Skipping absolute image path: %s", rel_path)
            continue
        try:
            candidate = (base_data_dir / rel).resolve()
            if not candidate.is_relative_to(images_root) or candidate == images_root:
                logger.warning("Skipping image path outside data/images/: %s", rel_path)
                continue
            if not candidate.is_file():
                logger.warning("Quote image file missing, skipping: %s", candidate)
                continue
            raw = candidate.read_bytes()
            if not raw:
                continue
            mime = _EXT_MIME.get(candidate.suffix.lower(), "image/webp")
            b64 = base64.b64encode(raw).decode("ascii")
            result.append(f"data:{mime};base64,{b64}")
        except Exception as exc:
            logger.warning("Failed to load local quote image %s: %s", rel_path, exc)
    return result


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
    images: Optional[List[str]] = None,
    data_dir: Optional[Path] = None,
    saver_name: Optional[str] = None,
) -> Path:
    """Render a 760px-wide 2x Retina JPEG (quality 90) quote card and return its Path."""
    TEMP_DIR.mkdir(parents=True, exist_ok=True)
    avatar_data_uri = await _fetch_avatar_data_uri(author_id)
    image_data_uris = _load_local_images_data_uris(images, data_dir=data_dir)

    clean_name = (author_name or str(author_id)).strip()
    clean_saver_name = (saver_name or "").strip()
    author_initial = clean_name[0].upper() if clean_name else "?"
    date_str = datetime.fromtimestamp(int(created_at), tz=CN_TZ).strftime("%Y-%m-%d")

    clean_content = (content or "").strip()
    has_text = bool(clean_content)
    has_images = bool(image_data_uris)

    if has_text and has_images:
        layout_mode = "mixed"
        display_content = clean_content
    elif has_images:
        layout_mode = "image"
        display_content = ""
    elif has_text:
        layout_mode = "text"
        display_content = clean_content
    else:
        layout_mode = "text"
        display_content = "[图片已丢失]"

    font_size, line_height = _pick_typography(display_content)

    template = _jinja_env.get_template("quote_card.html")
    html_content = template.render(
        quote_id=int(quote_id),
        author_name=clean_name,
        saver_name=clean_saver_name,
        author_initial=author_initial,
        content=display_content,
        date_str=date_str,
        avatar_data_uri=avatar_data_uri,
        image_data_uris=image_data_uris,
        layout_mode=layout_mode,
        font_size=font_size,
        line_height=line_height,
    )

    out_path = TEMP_DIR / f"quote_{int(quote_id)}_{int(time.time() * 1000)}.jpg"
    async with new_context(
        viewport={"width": CARD_WIDTH, "height": 900},
        device_scale_factor=CARD_SCALE_FACTOR,
    ) as context:
        page = await context.new_page()
        await page.set_content(html_content, wait_until="load", timeout=15000)
        await page.locator(".card-canvas").screenshot(
            path=str(out_path),
            type="jpeg",
            quality=CARD_JPEG_QUALITY,
        )
    return out_path