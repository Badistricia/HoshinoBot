"""2x Retina Playwright card renderer with panoramic multi-photo strip support & fast JPEG output."""
from __future__ import annotations

import asyncio
import base64
import html
import logging
import os
import re
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import httpx
from jinja2 import Environment, FileSystemLoader, select_autoescape
from playwright.async_api import async_playwright

from . import config
from .twitter_api import (
    MediaItem,
    TweetData,
    format_count,
    format_duration,
    get_http_client,
    rewrite_pbs_image_url,
)

logger = logging.getLogger("xsummary.renderer")

_jinja_env = Environment(
    loader=FileSystemLoader(str(config.TEMPLATE_DIR)),
    autoescape=select_autoescape(["html", "xml"]),
)

_playwright_instance = None
_browser_instance = None
_browser_loop = None
_browser_lock: Optional[asyncio.Lock] = None
_browser_lock_loop = None

_HIGHLIGHT_RE = re.compile(
    r"(https?://[^\s<]+|@[A-Za-z0-9_]{1,30}|#[^\s#<]+)"
)


def _get_lock() -> asyncio.Lock:
    global _browser_lock, _browser_lock_loop
    loop = asyncio.get_running_loop()
    if _browser_lock is None or _browser_lock_loop is not loop:
        _browser_lock = asyncio.Lock()
        _browser_lock_loop = loop
    return _browser_lock


async def _close_browser_unlocked() -> None:
    global _playwright_instance, _browser_instance, _browser_loop
    try:
        if _browser_instance is not None:
            await _browser_instance.close()
    except Exception:
        pass
    try:
        if _playwright_instance is not None:
            await _playwright_instance.stop()
    except Exception:
        pass
    _browser_instance = None
    _playwright_instance = None
    _browser_loop = None


async def _get_browser():
    global _playwright_instance, _browser_instance, _browser_loop
    loop = asyncio.get_running_loop()
    async with _get_lock():
        if _browser_instance is not None:
            if _browser_loop is loop and _browser_instance.is_connected():
                return _browser_instance
            await _close_browser_unlocked()

        _playwright_instance = await async_playwright().start()
        launch_args = [
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--disable-setuid-sandbox",
        ]
        chrome_path = "/usr/bin/google-chrome"
        if os.path.exists(chrome_path):
            _browser_instance = await _playwright_instance.chromium.launch(
                executable_path=chrome_path,
                headless=True,
                args=launch_args,
            )
        else:
            _browser_instance = await _playwright_instance.chromium.launch(
                headless=True,
                args=launch_args,
            )
        _browser_loop = loop
        return _browser_instance


def _format_tweet_text_html(text: str) -> str:
    if not text:
        return ""
    escaped = html.escape(text)
    return _HIGHLIGHT_RE.sub(r'<span class="hl">\1</span>', escaped)


def _choose_photo_layout(photos: List[MediaItem]) -> Tuple[str, int]:
    """Detect tall panoramic strip multi-photos (e.g. 5 tall vertical strips stitched horizontally)."""
    n = len(photos)
    if n <= 1:
        return "", config.CARD_VIEWPORT_WIDTH

    # Check if images are tall vertical strips (height / width >= 1.65)
    ratios = [p.height / p.width for p in photos if p.width > 0 and p.height > 0]
    is_tall_strip = bool(ratios) and all(r >= 1.65 for r in ratios) and n <= 6

    if is_tall_strip:
        width = config.CARD_WIDE_VIEWPORT_WIDTH if n >= 3 else config.CARD_VIEWPORT_WIDTH
        return "layout-strip", width
    if n == 2:
        return "layout-2", config.CARD_VIEWPORT_WIDTH
    if n == 3:
        return "layout-3", config.CARD_VIEWPORT_WIDTH
    if n == 4:
        return "layout-4", config.CARD_VIEWPORT_WIDTH
    return "layout-many", config.CARD_WIDE_VIEWPORT_WIDTH


async def _fetch_data_uri(
    client: httpx.AsyncClient,
    url: Optional[str],
    size: str = "medium",
) -> Optional[str]:
    if not url:
        return None
    target = rewrite_pbs_image_url(url, size=size)
    try:
        resp = await client.get(target, timeout=config.MEDIA_TIMEOUT)
        if resp.status_code == 200 and resp.content:
            ctype = (resp.headers.get("content-type") or "image/jpeg").split(";")[0].strip()
            if not ctype.startswith("image/"):
                ctype = "image/jpeg"
            b64 = base64.b64encode(resp.content).decode("ascii")
            return f"data:{ctype};base64,{b64}"
    except Exception as exc:
        logger.warning("Prefetch image failed (%s): %s", target, exc)
    return None


async def render_tweet_card(tweet: TweetData) -> Path:
    """Render tweet into a fast 2x Retina JPEG card and return its path."""
    config.TEMP_DIR.mkdir(parents=True, exist_ok=True)
    client = get_http_client()

    photos = tweet.photos
    grid_layout_class, canvas_width = _choose_photo_layout(photos)
    is_multi_photo = len(photos) > 1
    photo_size = "small" if is_multi_photo else "medium"

    # Build concurrent prefetch tasks
    tasks: Dict[str, asyncio.Future] = {
        "avatar": _fetch_data_uri(client, tweet.author_avatar_url, "medium"),
        "card_image": _fetch_data_uri(
            client, tweet.card_image_url if not tweet.media else None, "medium"
        ),
        "quote_avatar": _fetch_data_uri(
            client, tweet.quote.author_avatar_url if tweet.quote else None, "medium"
        ),
        "quote_media": _fetch_data_uri(
            client,
            tweet.quote.media[0].thumbnail_url if (tweet.quote and tweet.quote.media) else None,
            "small",
        ),
    }

    if is_multi_photo:
        for i, p in enumerate(photos[:9]):
            tasks[f"photo_{i}"] = _fetch_data_uri(client, p.thumbnail_url, photo_size)
    elif tweet.media:
        tasks["primary_media"] = _fetch_data_uri(client, tweet.media[0].thumbnail_url, "medium")

    keys = list(tasks.keys())
    results = await asyncio.gather(*(tasks[k] for k in keys), return_exceptions=True)
    fetched: Dict[str, Optional[str]] = {
        k: (r if isinstance(r, str) else None) for k, r in zip(keys, results)
    }

    photo_items: List[Optional[str]] = (
        [fetched.get(f"photo_{i}") for i in range(min(len(photos), 9))]
        if is_multi_photo
        else []
    )
    primary_media = tweet.media[0] if (tweet.media and not is_multi_photo) else None
    video_duration_str = ""
    video_too_long = False
    if primary_media and primary_media.kind in ("video", "gif"):
        video_duration_str = format_duration(primary_media.duration_sec)
        if primary_media.kind == "video" and primary_media.duration_sec > config.VIDEO_MAX_DURATION:
            video_too_long = True

    template = _jinja_env.get_template("tweet_card.html")
    html_content = template.render(
        canvas_width=canvas_width,
        tweet=tweet,
        formatted_text=_format_tweet_text_html(tweet.text),
        avatar_data_uri=fetched.get("avatar"),
        photo_items=photo_items,
        grid_layout_class=grid_layout_class,
        primary_media=primary_media,
        primary_media_data_uri=fetched.get("primary_media"),
        video_duration_str=video_duration_str,
        video_too_long=video_too_long,
        card_image_data_uri=fetched.get("card_image"),
        quote_avatar_data_uri=fetched.get("quote_avatar"),
        quote_media_data_uri=fetched.get("quote_media"),
        stats={
            "replies": format_count(tweet.replies),
            "retweets": format_count(tweet.retweets),
            "likes": format_count(tweet.likes),
            "views": format_count(tweet.views),
        },
    )

    out_path = config.TEMP_DIR / f"tweet_{tweet.tweet_id}_{int(time.time() * 1000)}.jpg"
    browser = await _get_browser()
    context = await browser.new_context(
        viewport={"width": canvas_width, "height": 1200},
        device_scale_factor=config.CARD_SCALE_FACTOR,
    )
    try:
        page = await context.new_page()
        await page.set_content(html_content, wait_until="domcontentloaded", timeout=15000)
        card = page.locator(".card-canvas")
        await card.screenshot(
            path=str(out_path),
            type="jpeg",
            quality=config.CARD_JPEG_QUALITY,
        )
    finally:
        await context.close()

    return out_path
