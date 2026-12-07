# -*- coding: utf-8 -*-
"""Image extraction, downloading, and Pillow preprocessing utilities."""
from __future__ import annotations

import base64
import html
import io
import logging
import re
from dataclasses import dataclass
from typing import Any, Iterable, List, Optional

import httpx
from PIL import Image, ImageOps

from ._config import (
    IMAGE_DOWNLOAD_TIMEOUT,
    MAX_IMAGE_BYTES,
    MAX_THUMB_BYTES,
    THUMB_TIMEOUT,
    build_async_client,
)

logger = logging.getLogger("hoshino.modules.picsearch.image")

_CQ_IMAGE_RE = re.compile(r"\[CQ:image,([^\]]+)\]")
_CQ_REPLY_RE = re.compile(r"\[CQ:reply,[^\]]*id=(-?\d+)[^\]]*\]")


@dataclass
class PreparedImage:
    jpeg_bytes: bytes
    thumb_b64: str
    width: int
    height: int
    orig_width: int
    orig_height: int


def _parse_cq_params(param_str: str) -> dict:
    params = {}
    for part in param_str.split(","):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        params[k.strip()] = html.unescape(v.strip())
    return params


def extract_image_urls_from_message(message: Any) -> List[str]:
    """Extract image URLs from a OneBot/Hoshino message (segments list or CQ string)."""
    urls: List[str] = []
    if message is None:
        return urls

    if isinstance(message, str):
        for match in _CQ_IMAGE_RE.finditer(message):
            params = _parse_cq_params(match.group(1))
            url = params.get("url") or params.get("file") or ""
            if url.startswith(("http://", "https://")) and url not in urls:
                urls.append(url)
        return urls

    if isinstance(message, Iterable):
        for seg in message:
            seg_type = ""
            seg_data: Any = None
            if isinstance(seg, dict):
                seg_type = str(seg.get("type", ""))
                seg_data = seg.get("data") or {}
            else:
                seg_type = str(getattr(seg, "type", ""))
                seg_data = getattr(seg, "data", None) or {}
            if seg_type == "image" and isinstance(seg_data, dict):
                raw_url = seg_data.get("url") or seg_data.get("file") or ""
                url = html.unescape(str(raw_url).strip())
                if url.startswith(("http://", "https://")) and url not in urls:
                    urls.append(url)

    # Fallback: stringify message if it wraps CQ text inside text segments
    if not urls:
        text_repr = str(message)
        if "[CQ:image," in text_repr:
            for match in _CQ_IMAGE_RE.finditer(text_repr):
                params = _parse_cq_params(match.group(1))
                url = params.get("url") or params.get("file") or ""
                if url.startswith(("http://", "https://")) and url not in urls:
                    urls.append(url)
    return urls


def extract_reply_id(ev: Any) -> Optional[int]:
    """Extract replied message ID from a Hoshino CQEvent."""
    msg = getattr(ev, "message", None)
    if isinstance(msg, Iterable) and not isinstance(msg, (str, bytes)):
        for seg in msg:
            seg_type = seg.get("type") if isinstance(seg, dict) else getattr(seg, "type", None)
            if seg_type == "reply":
                seg_data = seg.get("data", {}) if isinstance(seg, dict) else getattr(seg, "data", {})
                if isinstance(seg_data, dict) and seg_data.get("id") is not None:
                    try:
                        return int(seg_data["id"])
                    except (TypeError, ValueError):
                        pass

    raw = getattr(ev, "raw_message", None) or str(msg or "")
    match = _CQ_REPLY_RE.search(str(raw))
    if match:
        try:
            return int(match.group(1))
        except ValueError:
            return None
    return None


async def resolve_image_url(bot: Any, ev: Any) -> Optional[str]:
    """Resolve the first image URL from the current message or its replied message."""
    urls = extract_image_urls_from_message(getattr(ev, "message", None))
    if urls:
        return urls[0]

    raw_msg = getattr(ev, "raw_message", None)
    if raw_msg:
        urls = extract_image_urls_from_message(raw_msg)
        if urls:
            return urls[0]

    reply_id = extract_reply_id(ev)
    if reply_id is not None:
        try:
            replied = await bot.get_msg(message_id=reply_id)
        except Exception as exc:
            logger.warning("get_msg(message_id=%s) failed: %s", reply_id, exc)
            return None

        if isinstance(replied, dict):
            for key in ("message", "raw_message"):
                urls = extract_image_urls_from_message(replied.get(key))
                if urls:
                    return urls[0]
            # Some OneBot implementations nest data under "data"
            nested = replied.get("data")
            if isinstance(nested, dict):
                for key in ("message", "raw_message"):
                    urls = extract_image_urls_from_message(nested.get(key))
                    if urls:
                        return urls[0]
    return None


async def download_image(url: str) -> bytes:
    """Download image bytes directly (without proxy) with size limit."""
    async with build_async_client(
        use_proxy=False,
        timeout=IMAGE_DOWNLOAD_TIMEOUT,
        headers={"Accept": "image/*,*/*;q=0.8"},
    ) as client:
        async with client.stream("GET", url) as resp:
            resp.raise_for_status()
            chunks: List[bytes] = []
            total = 0
            async for chunk in resp.aiter_bytes(chunk_size=65536):
                total += len(chunk)
                if total > MAX_IMAGE_BYTES:
                    raise ValueError("图片体积超过 20MB 上限")
                chunks.append(chunk)
            return b"".join(chunks)


def _flatten_to_rgb(img: Image.Image) -> Image.Image:
    """Flatten alpha/palette images onto a solid white background and return RGB."""
    if img.mode == "RGB":
        return img

    has_alpha = img.mode in ("RGBA", "LA", "PA") or (
        img.mode == "P" and "transparency" in img.info
    )
    if has_alpha:
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.split()[3])
        return bg

    return img.convert("RGB")


def preprocess_image(
    raw_bytes: bytes,
    *,
    max_side: int = 1400,
    quality: int = 88,
    thumb_max_side: int = 320,
) -> PreparedImage:
    """Normalize EXIF orientation, take first frame, flatten alpha, resize and export JPEG."""
    with Image.open(io.BytesIO(raw_bytes)) as opened:
        if getattr(opened, "is_animated", False):
            try:
                opened.seek(0)
            except Exception:
                pass

        transposed = ImageOps.exif_transpose(opened)
        rgb = _flatten_to_rgb(transposed)
        orig_w, orig_h = rgb.size

        # Main image resize
        main_img = rgb
        if max(orig_w, orig_h) > max_side:
            scale = max_side / float(max(orig_w, orig_h))
            new_size = (max(1, int(round(orig_w * scale))), max(1, int(round(orig_h * scale))))
            main_img = rgb.resize(new_size, Image.Resampling.LANCZOS)

        main_buf = io.BytesIO()
        main_img.save(main_buf, format="JPEG", quality=quality, optimize=True)
        jpeg_bytes = main_buf.getvalue()
        out_w, out_h = main_img.size

        # Thumbnail for UI card header
        thumb_img = main_img.copy()
        thumb_img.thumbnail((thumb_max_side, thumb_max_side), Image.Resampling.LANCZOS)
        thumb_buf = io.BytesIO()
        thumb_img.save(thumb_buf, format="JPEG", quality=82, optimize=True)
        thumb_b64 = "data:image/jpeg;base64," + base64.b64encode(thumb_buf.getvalue()).decode("ascii")

        return PreparedImage(
            jpeg_bytes=jpeg_bytes,
            thumb_b64=thumb_b64,
            width=out_w,
            height=out_h,
            orig_width=orig_w,
            orig_height=orig_h,
        )


async def fetch_thumbnail_b64(
    url: str,
    *,
    use_proxy: bool = True,
    referer: Optional[str] = None,
) -> str:
    """Fetch a remote thumbnail with short timeout and convert to data URI."""
    if not url or not url.startswith(("http://", "https://")):
        return ""
    headers = {"Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8"}
    if referer:
        headers["Referer"] = referer
    try:
        async with build_async_client(
            use_proxy=use_proxy,
            timeout=THUMB_TIMEOUT,
            headers=headers,
        ) as client:
            resp = await client.get(url)
            if resp.status_code != 200 or not resp.content:
                return ""
            if len(resp.content) > MAX_THUMB_BYTES:
                return ""
            content_type = resp.headers.get("content-type", "").split(";")[0].strip().lower()
            # Normalize to compact JPEG thumbnail via Pillow when possible
            try:
                with Image.open(io.BytesIO(resp.content)) as im:
                    if getattr(im, "is_animated", False):
                        im.seek(0)
                    rgb = _flatten_to_rgb(im)
                    rgb.thumbnail((240, 240), Image.Resampling.LANCZOS)
                    out = io.BytesIO()
                    rgb.save(out, format="JPEG", quality=80, optimize=True)
                    encoded = base64.b64encode(out.getvalue()).decode("ascii")
                    return f"data:image/jpeg;base64,{encoded}"
            except Exception:
                if content_type.startswith("image/"):
                    encoded = base64.b64encode(resp.content).decode("ascii")
                    return f"data:{content_type};base64,{encoded}"
                return ""
    except (httpx.HTTPError, Exception):
        return ""
