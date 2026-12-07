# -*- coding: utf-8 -*-
"""Data fetcher and cover inliner for Epic Games weekly freebies."""
from __future__ import annotations

import asyncio
import base64
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import httpx

logger = logging.getLogger("hoshino.epic")

LOCAL_API_URL = "http://127.0.0.1:4399/v2/epic"
FALLBACK_API_URL = "https://60s.viki.moe/v2/epic"
LOCAL_TIMEOUT_SEC = 8.0
FALLBACK_TIMEOUT_SEC = 10.0

COVER_TIMEOUT_SEC = 6.0
PROXY_URL = "http://127.0.0.1:7891"
MAX_COVER_BYTES = 8 * 1024 * 1024
COVER_CONCURRENCY = 4

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)


def _create_async_client(
    timeout: float,
    proxy: Optional[str] = None,
    trust_env: bool = False,
) -> httpx.AsyncClient:
    """Create httpx.AsyncClient compatible with both proxy and legacy proxies kwargs."""
    base_kwargs: Dict[str, Any] = {
        "timeout": timeout,
        "follow_redirects": True,
        "trust_env": trust_env,
        "headers": {"User-Agent": _USER_AGENT},
    }
    if not proxy:
        return httpx.AsyncClient(**base_kwargs)
    try:
        return httpx.AsyncClient(proxy=proxy, **base_kwargs)
    except TypeError:
        return httpx.AsyncClient(proxies=proxy, **base_kwargs)


def _format_short_time(raw: str) -> str:
    """Compact timestamp string like '2026/12/11 00:00:00' into 'MM/DD HH:MM'."""
    text = (raw or "").strip()
    if not text:
        return ""

    normalized = text.replace("T", " ").rstrip("Z")
    for fmt in (
        "%Y/%m/%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y-%m-%d %H:%M",
        "%Y/%m/%d",
        "%Y-%m-%d",
    ):
        try:
            dt = datetime.strptime(normalized[:19], fmt)
            return dt.strftime("%m/%d %H:%M")
        except ValueError:
            continue
    return text[:16]


def _truncate_text(text: str, limit: int = 92) -> str:
    cleaned = " ".join((text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip() + "…"


def _format_price_desc(original_price: Any, original_price_desc: Any) -> str:
    desc = str(original_price_desc or "").strip()
    if desc and desc not in ("0", "¥0", "¥0.00", "$0", "$0.00"):
        return desc
    try:
        price_val = float(original_price)
        if price_val > 0:
            return f"¥{price_val:.2f}"
    except (TypeError, ValueError):
        pass
    return ""


def _normalize_game(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    title = str(raw.get("title") or "").strip()
    if not title:
        return None

    description = " ".join(str(raw.get("description") or "").split())
    free_start = str(raw.get("free_start") or "").strip()
    free_end = str(raw.get("free_end") or "").strip()
    original_price = raw.get("original_price")
    price_desc = _format_price_desc(original_price, raw.get("original_price_desc"))

    return {
        "id": str(raw.get("id") or "").strip(),
        "title": title,
        "cover": str(raw.get("cover") or "").strip(),
        "cover_data_uri": "",
        "original_price": original_price,
        "original_price_desc": price_desc,
        "description": description,
        "short_description": _truncate_text(description, limit=92),
        "seller": str(raw.get("seller") or "").strip(),
        "is_free_now": bool(raw.get("is_free_now")),
        "free_start": free_start,
        "free_end": free_end,
        "free_start_short": _format_short_time(free_start),
        "free_end_short": _format_short_time(free_end),
        "link": str(raw.get("link") or "").strip(),
    }


def _parse_api_payload(payload: Any) -> Optional[List[Dict[str, Any]]]:
    if not isinstance(payload, dict) or payload.get("code") != 200:
        return None
    raw_list = payload.get("data")
    if not isinstance(raw_list, list):
        return None

    games: List[Dict[str, Any]] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        normalized = _normalize_game(item)
        if normalized is not None:
            games.append(normalized)
    return games


async def _fetch_api_from(
    url: str,
    timeout: float,
    source: str,
    trust_env: bool = False,
) -> Optional[List[Dict[str, Any]]]:
    try:
        async with _create_async_client(timeout=timeout, trust_env=trust_env) as client:
            resp = await client.get(url)
            if resp.status_code != 200:
                logger.warning("epic %s returned HTTP %s", source, resp.status_code)
                return None
            payload = resp.json()
    except Exception as exc:
        logger.warning("epic %s request failed: %s", source, exc)
        return None

    games = _parse_api_payload(payload)
    if games is None:
        logger.warning("epic %s returned invalid payload", source)
    return games


def _detect_image_mime(content_type: str, data: bytes) -> str:
    ct = (content_type or "").split(";", 1)[0].strip().lower()
    if ct.startswith("image/"):
        return ct
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return "image/jpeg"


async def _download_cover_once(url: str, proxy: Optional[str]) -> Optional[Tuple[str, bytes]]:
    async with _create_async_client(
        timeout=COVER_TIMEOUT_SEC,
        proxy=proxy,
        trust_env=False,
    ) as client:
        resp = await client.get(url)
        if resp.status_code != 200:
            return None
        content = resp.content
        if not content or len(content) > MAX_COVER_BYTES:
            return None
        mime = _detect_image_mime(resp.headers.get("content-type", ""), content)
        return mime, content


async def _fetch_cover_data_uri(url: str, sem: asyncio.Semaphore) -> str:
    """Download cover image (direct first, proxy fallback) and return data URI."""
    if not url:
        return ""

    async with sem:
        for proxy in (None, PROXY_URL):
            try:
                result = await _download_cover_once(url, proxy=proxy)
                if result is not None:
                    mime, content = result
                    b64 = base64.b64encode(content).decode("ascii")
                    return f"data:{mime};base64,{b64}"
            except Exception as exc:
                mode = "proxy" if proxy else "direct"
                logger.debug("epic cover %s fetch failed (%s): %s", mode, url, exc)
    return ""


async def _inline_covers(games: List[Dict[str, Any]]) -> None:
    if not games:
        return
    sem = asyncio.Semaphore(COVER_CONCURRENCY)
    tasks = [_fetch_cover_data_uri(game.get("cover", ""), sem) for game in games]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    for game, res in zip(games, results):
        if isinstance(res, str) and res:
            game["cover_data_uri"] = res
        else:
            game["cover_data_uri"] = ""


async def fetch_epic_games() -> Dict[str, Any]:
    """Fetch Epic free games from local service with public mirror fallback."""
    source = "local"
    games = await _fetch_api_from(
        LOCAL_API_URL,
        timeout=LOCAL_TIMEOUT_SEC,
        source="local",
        trust_env=False,
    )
    if games is None:
        logger.info("Local Epic API unavailable, falling back to public mirror.")
        source = "mirror"
        games = await _fetch_api_from(
            FALLBACK_API_URL,
            timeout=FALLBACK_TIMEOUT_SEC,
            source="mirror",
            trust_env=True,
        )

    if games is None:
        raise RuntimeError("Epic 喜加一数据源暂时不可用（本地服务与公共镜像均请求失败）")

    await _inline_covers(games)

    free_now = [g for g in games if g.get("is_free_now")]
    upcoming = [g for g in games if not g.get("is_free_now")]
    now = datetime.now(timezone(timedelta(hours=8)))

    return {
        "date": now.strftime("%Y-%m-%d"),
        "fetched_at": now.strftime("%Y-%m-%d %H:%M"),
        "free_now": free_now,
        "upcoming": upcoming,
        "games": games,
        "source": source,
    }


def format_epic_text(games: Any) -> str:
    """Format Epic free games into plain text fallback when card rendering fails."""
    _cn_today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    if isinstance(games, dict):
        free_now = list(games.get("free_now") or [])
        upcoming = list(games.get("upcoming") or [])
        date_str = str(games.get("date") or _cn_today)
    elif isinstance(games, list):
        free_now = [g for g in games if isinstance(g, dict) and g.get("is_free_now")]
        upcoming = [g for g in games if isinstance(g, dict) and not g.get("is_free_now")]
        date_str = _cn_today
    else:
        free_now, upcoming = [], []
        date_str = _cn_today

    lines: List[str] = [f"【Epic 每周喜加一 · {date_str}】"]

    if free_now:
        lines.append(f"\n🔥 本周限免（共 {len(free_now)} 款）")
        for idx, g in enumerate(free_now, start=1):
            price = g.get("original_price_desc") or _format_price_desc(
                g.get("original_price"), ""
            )
            price_part = f"（原价 {price}）" if price else ""
            lines.append(f"{idx}. {g.get('title', '未知游戏')}{price_part}")
            meta_parts = []
            if g.get("seller"):
                meta_parts.append(f"发行商：{g['seller']}")
            end_str = g.get("free_end_short") or _format_short_time(g.get("free_end", ""))
            if end_str:
                meta_parts.append(f"截止：{end_str}")
            if meta_parts:
                lines.append("   " + " | ".join(meta_parts))
            if g.get("link"):
                lines.append(f"   领取：{g['link']}")
    else:
        lines.append("\n当前暂无正在进行的限免游戏。")

    if upcoming:
        lines.append(f"\n⏳ 即将免费（共 {len(upcoming)} 款）")
        for idx, g in enumerate(upcoming, start=1):
            lines.append(f"{idx}. {g.get('title', '未知游戏')}")
            start_str = g.get("free_start_short") or _format_short_time(g.get("free_start", ""))
            end_str = g.get("free_end_short") or _format_short_time(g.get("free_end", ""))
            if start_str and end_str:
                lines.append(f"   时间：{start_str} ~ {end_str}")
            elif start_str:
                lines.append(f"   解锁：{start_str}")

    lines.append("\nEpic Games Store · 每周五 00:00 刷新")
    return "\n".join(lines)
