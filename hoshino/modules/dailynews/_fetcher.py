# -*- coding: utf-8 -*-
"""Data fetcher for dailynews using local 60s service with public mirror fallback."""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

from hoshino import aiorequests

logger = logging.getLogger("hoshino.dailynews")

LOCAL_API_URL = "http://127.0.0.1:4399/v2/60s"
FALLBACK_API_URL = "https://60s.viki.moe/v2/60s"
LOCAL_TIMEOUT_SEC = 8
FALLBACK_TIMEOUT_SEC = 10

_WEEKDAYS_CN = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")


def _fallback_weekday(now: datetime) -> str:
    return _WEEKDAYS_CN[now.weekday()]


def _normalize_payload(payload: Any, source: str) -> Optional[Dict[str, Any]]:
    if not isinstance(payload, dict):
        return None
    if payload.get("code") != 200:
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None

    raw_news = data.get("news")
    if not isinstance(raw_news, list):
        return None
    news_items: List[str] = [str(item).strip() for item in raw_news if str(item).strip()]
    if not news_items:
        return None

    now = datetime.now()
    date_str = str(data.get("date") or now.strftime("%Y-%m-%d")).strip()
    day_of_week = str(data.get("day_of_week") or _fallback_weekday(now)).strip()
    lunar_date = str(data.get("lunar_date") or "").strip()
    tip = str(data.get("tip") or "").strip()
    cover = str(data.get("cover") or "").strip()

    return {
        "date": date_str,
        "day_of_week": day_of_week,
        "lunar_date": lunar_date,
        "news": news_items[:15],
        "tip": tip,
        "cover": cover,
        "source": source,
    }


async def _fetch_from(url: str, timeout: int, source: str) -> Optional[Dict[str, Any]]:
    try:
        resp = await aiorequests.get(url, timeout=timeout)
        if resp.status_code != 200:
            logger.warning("dailynews %s returned HTTP %s", source, resp.status_code)
            return None
        payload = await resp.json()
        normalized = _normalize_payload(payload, source)
        if normalized is None:
            logger.warning("dailynews %s returned invalid payload", source)
        return normalized
    except Exception as exc:
        logger.warning("dailynews %s request failed: %s", source, exc)
        return None


async def fetch_60s_news() -> Dict[str, Any]:
    """Fetch 60s daily news from local Docker service, falling back to public mirror."""
    data = await _fetch_from(LOCAL_API_URL, LOCAL_TIMEOUT_SEC, "local")
    if data is not None:
        return data

    logger.info("Local 60s API unavailable, falling back to public mirror.")
    data = await _fetch_from(FALLBACK_API_URL, FALLBACK_TIMEOUT_SEC, "mirror")
    if data is not None:
        return data

    raise RuntimeError("每日早报数据源暂时不可用（本地服务与公共镜像均请求失败）")


def format_news_text(data: Dict[str, Any]) -> str:
    """Format daily news as plain text fallback when image rendering fails."""
    header_parts = [p for p in (data.get("date"), data.get("day_of_week"), data.get("lunar_date")) if p]
    lines = [
        "【每日 60 秒 · 晨间简报】",
        " · ".join(header_parts),
        "",
    ]
    for idx, item in enumerate(data.get("news") or [], start=1):
        lines.append(f"{idx:02d}. {item}")
    tip = (data.get("tip") or "").strip()
    if tip:
        lines.extend(["", f"【每日微语】{tip}"])
    return "\n".join(lines)
