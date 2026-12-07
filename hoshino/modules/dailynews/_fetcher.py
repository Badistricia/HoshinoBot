# -*- coding: utf-8 -*-
"""Data fetcher for dailynews using local 60s service with public mirror fallback."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from hoshino import aiorequests

logger = logging.getLogger("hoshino.dailynews")

LOCAL_API_URL = "http://127.0.0.1:4399/v2/60s"
FALLBACK_API_URL = "https://60s.viki.moe/v2/60s"
LOCAL_MOYU_URL = "http://127.0.0.1:4399/v2/moyu"
LOCAL_TIMEOUT_SEC = 8
FALLBACK_TIMEOUT_SEC = 10
MOYU_TIMEOUT_SEC = 5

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

    now = datetime.now(timezone(timedelta(hours=8)))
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


def _safe_int(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return None


def _clamp_pct(val: Any) -> Optional[int]:
    num = _safe_int(val)
    if num is None:
        return None
    return max(0, min(100, num))


def _normalize_moyu(payload: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(payload, dict) or payload.get("code") != 200:
        return None
    data = payload.get("data")
    if not isinstance(data, dict):
        return None

    date_info = data.get("date") if isinstance(data.get("date"), dict) else {}
    lunar_info = date_info.get("lunar") if isinstance(date_info.get("lunar"), dict) else {}
    month_cn = str(lunar_info.get("monthCN") or "").strip()
    day_cn = str(lunar_info.get("dayCN") or "").strip()
    year_gz = str(lunar_info.get("yearGanZhi") or "").strip()
    lunar_date = ""
    if month_cn and day_cn:
        lunar_date = f"{year_gz}年{month_cn}{day_cn}" if year_gz else f"{month_cn}{day_cn}"

    today_info = data.get("today") if isinstance(data.get("today"), dict) else {}
    solar_term = str(today_info.get("solarTerm") or "").strip()
    is_weekend = bool(today_info.get("isWeekend", False))
    is_holiday = bool(today_info.get("isHoliday", False))

    progress = data.get("progress") if isinstance(data.get("progress"), dict) else {}
    week_pct = _clamp_pct((progress.get("week") or {}).get("percentage") if isinstance(progress.get("week"), dict) else None)
    month_pct = _clamp_pct((progress.get("month") or {}).get("percentage") if isinstance(progress.get("month"), dict) else None)
    year_pct = _clamp_pct((progress.get("year") or {}).get("percentage") if isinstance(progress.get("year"), dict) else None)

    next_holiday = data.get("nextHoliday") if isinstance(data.get("nextHoliday"), dict) else {}
    next_holiday_name = str(next_holiday.get("name") or "").strip()
    next_holiday_days = _safe_int(next_holiday.get("daysUntil"))

    next_weekend = data.get("nextWeekend") if isinstance(data.get("nextWeekend"), dict) else {}
    countdown = data.get("countdown") if isinstance(data.get("countdown"), dict) else {}
    to_weekend = _safe_int(countdown.get("toWeekEnd"))
    if to_weekend is None:
        to_weekend = _safe_int(next_weekend.get("daysUntil"))
    to_friday = _safe_int(countdown.get("toFriday"))
    to_month_end = _safe_int(countdown.get("toMonthEnd"))
    to_year_end = _safe_int(countdown.get("toYearEnd"))

    moyu_quote = str(data.get("moyuQuote") or "").strip()

    has_any = any(
        v is not None and v != ""
        for v in (to_weekend, to_friday, to_year_end, next_holiday_days, year_pct, moyu_quote, solar_term)
    )
    if not has_any:
        return None

    return {
        "solar_term": solar_term,
        "is_weekend": is_weekend,
        "is_holiday": is_holiday,
        "lunar_date": lunar_date,
        "to_weekend": to_weekend,
        "to_friday": to_friday,
        "to_month_end": to_month_end,
        "to_year_end": to_year_end,
        "next_holiday_name": next_holiday_name,
        "next_holiday_days": next_holiday_days,
        "week_pct": week_pct,
        "month_pct": month_pct,
        "year_pct": year_pct,
        "moyu_quote": moyu_quote,
    }


async def _fetch_moyu() -> Optional[Dict[str, Any]]:
    try:
        resp = await aiorequests.get(LOCAL_MOYU_URL, timeout=MOYU_TIMEOUT_SEC)
        if resp.status_code != 200:
            logger.warning("dailynews moyu returned HTTP %s", resp.status_code)
            return None
        payload = await resp.json()
        normalized = _normalize_moyu(payload)
        if normalized is None:
            logger.warning("dailynews moyu returned invalid payload")
        return normalized
    except Exception as exc:
        logger.warning("dailynews moyu request failed: %s", exc)
        return None


async def _fetch_60s_with_fallback() -> Dict[str, Any]:
    data = await _fetch_from(LOCAL_API_URL, LOCAL_TIMEOUT_SEC, "local")
    if data is not None:
        return data

    logger.info("Local 60s API unavailable, falling back to public mirror.")
    data = await _fetch_from(FALLBACK_API_URL, FALLBACK_TIMEOUT_SEC, "mirror")
    if data is not None:
        return data

    raise RuntimeError("每日早报数据源暂时不可用（本地服务与公共镜像均请求失败）")


async def fetch_60s_news() -> Dict[str, Any]:
    """Fetch 60s daily news (with mirror fallback) concurrently with local moyu calendar."""
    data, moyu = await asyncio.gather(_fetch_60s_with_fallback(), _fetch_moyu())
    data["moyu"] = moyu
    if not data.get("lunar_date") and moyu and moyu.get("lunar_date"):
        data["lunar_date"] = moyu["lunar_date"]
    return data


def format_news_text(data: Dict[str, Any]) -> str:
    """Format daily news as plain text fallback when image rendering fails."""
    moyu = data.get("moyu") if isinstance(data.get("moyu"), dict) else None
    header_parts = [p for p in (data.get("date"), data.get("day_of_week"), data.get("lunar_date")) if p]
    if moyu and moyu.get("solar_term"):
        header_parts.append(moyu["solar_term"])
    lines = [
        "【每日 60 秒 · 晨间简报】",
        " · ".join(header_parts),
        "",
    ]
    for idx, item in enumerate(data.get("news") or [], start=1):
        lines.append(f"{idx:02d}. {item}")
    if moyu:
        stats = []
        if moyu.get("to_weekend") is not None:
            stats.append(f"距周末 {moyu['to_weekend']} 天")
        if moyu.get("next_holiday_name") and moyu.get("next_holiday_days") is not None:
            stats.append(f"距{moyu['next_holiday_name']} {moyu['next_holiday_days']} 天")
        elif moyu.get("to_friday") is not None:
            stats.append(f"距周五 {moyu['to_friday']} 天")
        if moyu.get("to_year_end") is not None:
            stats.append(f"距年底 {moyu['to_year_end']} 天")
        if moyu.get("year_pct") is not None:
            stats.append(f"本年进度 {moyu['year_pct']}%")
        if stats:
            lines.extend(["", f"【摸鱼人日历】{' ｜ '.join(stats)}"])
        if moyu.get("moyu_quote"):
            lines.append(moyu["moyu_quote"])
    tip = (data.get("tip") or "").strip()
    if tip:
        lines.extend(["", f"【每日微语】{tip}"])
    return "\n".join(lines)
