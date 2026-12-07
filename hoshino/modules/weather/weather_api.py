# -*- coding: utf-8 -*-
"""Open-Meteo weather, geocoding, and air-quality client."""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import httpx

logger = logging.getLogger("hoshino.weather.api")

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
AIR_QUALITY_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"

REQUEST_TIMEOUT = 12.0
PROXY_URL: Optional[str] = os.environ.get("WEATHER_PROXY_URL") or None
FALLBACK_PROXY_URL: Optional[str] = "http://127.0.0.1:7891"

_WEEKDAY_ZH = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

# WMO Weather interpretation codes (WW) -> (Chinese label, icon, theme)
WMO_WEATHER_MAP: Dict[int, Tuple[str, str, str]] = {
    0: ("晴朗", "☀️", "sunny"),
    1: ("大部晴朗", "🌤️", "sunny"),
    2: ("多云", "⛅", "cloudy"),
    3: ("阴天", "☁️", "cloudy"),
    45: ("有雾", "🌫️", "cloudy"),
    48: ("冻雾", "🌫️", "cloudy"),
    51: ("轻度毛毛雨", "🌦️", "rainy"),
    53: ("中度毛毛雨", "🌦️", "rainy"),
    55: ("浓毛毛雨", "🌧️", "rainy"),
    56: ("轻度冻毛毛雨", "🌧️", "rainy"),
    57: ("浓冻毛毛雨", "🌧️", "rainy"),
    61: ("小雨", "🌦️", "rainy"),
    63: ("中雨", "🌧️", "rainy"),
    65: ("大雨", "🌧️", "rainy"),
    66: ("轻度冻雨", "🌧️", "rainy"),
    67: ("强冻雨", "🌧️", "rainy"),
    71: ("小雪", "🌨️", "snowy"),
    73: ("中雪", "❄️", "snowy"),
    75: ("大雪", "❄️", "snowy"),
    77: ("米雪", "🌨️", "snowy"),
    80: ("阵雨", "🌦️", "rainy"),
    81: ("中阵雨", "🌧️", "rainy"),
    82: ("强阵雨", "⛈️", "rainy"),
    85: ("小阵雪", "🌨️", "snowy"),
    86: ("强阵雪", "❄️", "snowy"),
    95: ("雷阵雨", "⛈️", "rainy"),
    96: ("雷雨夹小冰雹", "⛈️", "rainy"),
    99: ("雷雨夹大冰雹", "⛈️", "rainy"),
}

__all__ = [
    "PROXY_URL",
    "FALLBACK_PROXY_URL",
    "WMO_WEATHER_MAP",
    "DailyForecast",
    "WeatherReport",
    "resolve_weather_meta",
    "classify_aqi",
    "generate_advice",
    "fetch_weather",
]


@dataclass(slots=True)
class DailyForecast:
    """Single day forecast summary."""

    date: str
    day_label: str
    weather_code: int
    condition: str
    icon: str
    theme: str
    temp_min: float
    temp_max: float
    precip_prob: Optional[int]


@dataclass(slots=True)
class WeatherReport:
    """Normalized weather + air quality report for rendering or API consumers."""

    city: str
    region: str
    latitude: float
    longitude: float
    timezone: str
    observed_at: str
    temperature: float
    apparent_temperature: float
    humidity: int
    wind_speed: float
    weather_code: int
    condition: str
    icon: str
    theme: str
    is_day: bool
    today_min: float
    today_max: float
    today_precip_prob: Optional[int]
    us_aqi: Optional[int]
    pm2_5: Optional[float]
    aqi_level: str
    aqi_badge_class: str
    advice: str
    daily: List[DailyForecast]


def resolve_weather_meta(code: int, is_day: bool = True) -> Tuple[str, str, str]:
    """Map WMO weather code + day/night flag to (label, emoji_icon, theme_class)."""
    label, icon, theme = WMO_WEATHER_MAP.get(code, ("未知天气", "🌡️", "cloudy"))
    if not is_day:
        if code == 0:
            icon = "🌙"
        elif code == 1:
            icon = "🌙"
        if theme in ("sunny", "cloudy"):
            theme = "night"
    return label, icon, theme


def classify_aqi(us_aqi: Optional[int]) -> Tuple[str, str]:
    """Return (Chinese AQI level, CSS badge class) for US AQI value."""
    if us_aqi is None:
        return "暂无", "aqi-unknown"
    if us_aqi <= 50:
        return "优", "aqi-good"
    if us_aqi <= 100:
        return "良", "aqi-moderate"
    if us_aqi <= 150:
        return "轻度污染", "aqi-sensitive"
    if us_aqi <= 200:
        return "中度污染", "aqi-unhealthy"
    if us_aqi <= 300:
        return "重度污染", "aqi-very-unhealthy"
    return "严重污染", "aqi-hazardous"


def generate_advice(
    temperature: float,
    apparent_temperature: float,
    weather_code: int,
    today_precip_prob: Optional[int],
    us_aqi: Optional[int],
) -> str:
    """Generate concise, practical Chinese weather advice."""
    tips: List[str] = []

    is_rain = weather_code in {51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99}
    is_snow = weather_code in {71, 73, 75, 77, 85, 86}

    if is_snow:
        tips.append("有降雪天气，注意防滑保暖")
    elif is_rain or (today_precip_prob is not None and today_precip_prob >= 50):
        tips.append("降水概率较高，出门记得带伞")
    elif today_precip_prob is not None and today_precip_prob >= 30:
        tips.append("局部可能有雨，备把雨伞更稳妥")

    if apparent_temperature <= 0 or temperature <= 2:
        tips.append("天气寒冷，注意添衣防寒")
    elif apparent_temperature <= 10 or temperature <= 10:
        tips.append("体感偏凉，建议穿外套保暖")
    elif apparent_temperature >= 33 or temperature >= 32:
        tips.append("天气炎热，注意防晒补水")

    if us_aqi is not None:
        if us_aqi >= 151:
            tips.append("空气污染较重，外出建议佩戴口罩")
        elif us_aqi >= 101 and len(tips) < 2:
            tips.append("空气质量一般，敏感人群减少久留户外")

    if not tips:
        return "天气舒适宜人，适合外出活动"
    return "；".join(tips[:2])


async def _get_json(
    url: str,
    params: Dict[str, Any],
    proxy_url: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute GET request with direct-first + proxy-fallback strategy."""
    active_proxy = proxy_url if proxy_url is not None else PROXY_URL
    proxies_to_try: List[Optional[str]] = [active_proxy]
    if active_proxy is None and FALLBACK_PROXY_URL:
        proxies_to_try.append(FALLBACK_PROXY_URL)

    last_exc: Optional[Exception] = None
    for idx, proxy in enumerate(proxies_to_try):
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT, proxy=proxy) as client:
                resp = await client.get(url, params=params)
                resp.raise_for_status()
                return resp.json()
        except httpx.HTTPError as exc:
            last_exc = exc
            if idx + 1 < len(proxies_to_try):
                logger.warning(
                    "Open-Meteo request failed via proxy=%s (%s); retrying with fallback proxy.",
                    proxy,
                    exc,
                )
    assert last_exc is not None
    raise last_exc


def _format_region(item: Dict[str, Any], city_name: str) -> str:
    parts: List[str] = []
    admin1 = (item.get("admin1") or "").strip()
    country = (item.get("country") or "").strip()
    if admin1 and admin1 != city_name:
        parts.append(admin1)
    if country and country not in parts and country != city_name:
        parts.append(country)
    return " · ".join(parts)


def _format_day_label(date_str: str, index: int) -> str:
    if index == 0:
        return "今天"
    if index == 1:
        return "明天"
    try:
        dt = datetime.strptime(date_str, "%Y-%m-%d")
        return _WEEKDAY_ZH[dt.weekday()]
    except ValueError:
        return date_str[5:]


def _format_observed_at(iso_str: str) -> str:
    if "T" in iso_str:
        date_part, time_part = iso_str.split("T", 1)
        return f"{date_part[5:]} {time_part[:5]}"
    return iso_str



# Open-Meteo geocoding misses or mis-ranks several Simplified Chinese exonyms;
# map those queries to canonical names so major cities resolve accurately.
CITY_ALIASES: Dict[str, str] = {
    "东京": "Tokyo",
    "大阪": "Osaka",
    "横滨": "Yokohama",
    "名古屋": "Nagoya",
    "札幌": "Sapporo",
    "北海道": "Sapporo",
    "福冈": "Fukuoka",
    "冲绳": "Naha",
    "首尔": "Seoul",
    "釜山": "Busan",
    "台北": "Taipei",
    "高雄": "Kaohsiung",
    "纽约": "New York",
    "洛杉矶": "Los Angeles",
    "旧金山": "San Francisco",
    "芝加哥": "Chicago",
    "伦敦": "London",
    "悉尼": "Sydney",
    "墨尔本": "Melbourne",
    "新加坡": "Singapore",
    "曼谷": "Bangkok",
    "多伦多": "Toronto",
    "温哥华": "Vancouver",
    "莫斯科": "Moscow",
}


_MAJOR_FEATURE_CODES = {"PPLC", "PPLA", "PPLA2", "PPLA3", "ADM1", "ADM2", "ADM3"}
_BLOCKED_PSEUDO_PLACES = {
    "火星", "月球", "月亮", "太阳", "水星", "金星", "木星", "土星", "天王星", "海王星",
    "冥王星", "地球", "异世界", "二次元", "提瓦特", "艾泽拉斯", "兰德索尔", "霍心",
}


def _pick_best_city(results: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    valid = []
    for item in results:
        pop = int(item.get("population") or 0)
        fcode = (item.get("feature_code") or "").upper()
        # Reject tiny unnamed villages (e.g. 广东火星村) unless it is a recognized admin center or >=5000 pop
        if pop >= 5000 or fcode in _MAJOR_FEATURE_CODES:
            valid.append(item)
    if not valid:
        return None
    valid.sort(key=lambda x: int(x.get("population") or 0), reverse=True)
    return valid[0]


async def _geocode(city: str, proxy_url: Optional[str] = None) -> Optional[Dict[str, Any]]:
    raw_query = city.strip()
    if not raw_query or raw_query in _BLOCKED_PSEUDO_PLACES:
        return None
    query = CITY_ALIASES.get(raw_query, raw_query)
    if query == raw_query and len(raw_query) > 2 and raw_query.endswith(("市", "区", "县")):
        query = CITY_ALIASES.get(raw_query[:-1], raw_query)
    data = await _get_json(
        GEOCODING_URL,
        {"name": query, "count": 5, "language": "zh", "format": "json"},
        proxy_url=proxy_url,
    )
    results = data.get("results") or []
    if not results and len(query) > 2 and query.endswith(("市", "区", "县")):
        data = await _get_json(
            GEOCODING_URL,
            {"name": query[:-1], "count": 5, "language": "zh", "format": "json"},
            proxy_url=proxy_url,
        )
        results = data.get("results") or []
    return _pick_best_city(results)


async def fetch_weather(
    city: str,
    proxy_url: Optional[str] = None,
) -> Optional[WeatherReport]:
    """Fetch current weather, 5-day forecast, and best-effort air quality for a city."""
    geo = await _geocode(city, proxy_url=proxy_url)
    if geo is None:
        return None

    lat = float(geo["latitude"])
    lon = float(geo["longitude"])
    resolved_city = (geo.get("name") or city).strip()
    region = _format_region(geo, resolved_city)

    forecast_coro = _get_json(
        FORECAST_URL,
        {
            "latitude": lat,
            "longitude": lon,
            "current": "temperature_2m,relative_humidity_2m,apparent_temperature,weather_code,wind_speed_10m,is_day",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "timezone": "auto",
            "forecast_days": 5,
        },
        proxy_url=proxy_url,
    )
    aqi_coro = _get_json(
        AIR_QUALITY_URL,
        {
            "latitude": lat,
            "longitude": lon,
            "current": "us_aqi,pm2_5",
        },
        proxy_url=proxy_url,
    )

    forecast_data, aqi_result = await asyncio.gather(
        forecast_coro,
        aqi_coro,
        return_exceptions=True,
    )
    if isinstance(forecast_data, Exception):
        raise forecast_data

    us_aqi: Optional[int] = None
    pm2_5: Optional[float] = None
    if isinstance(aqi_result, Exception):
        logger.warning("Air quality lookup failed for %s: %s", resolved_city, aqi_result)
    elif isinstance(aqi_result, dict):
        aqi_cur = aqi_result.get("current") or {}
        if aqi_cur.get("us_aqi") is not None:
            us_aqi = int(round(float(aqi_cur["us_aqi"])))
        if aqi_cur.get("pm2_5") is not None:
            pm2_5 = float(aqi_cur["pm2_5"])

    current = forecast_data.get("current") or {}
    daily_raw = forecast_data.get("daily") or {}

    temperature = float(current.get("temperature_2m") or 0.0)
    apparent_temperature = float(current.get("apparent_temperature") or temperature)
    humidity = int(round(float(current.get("relative_humidity_2m") or 0)))
    wind_speed = float(current.get("wind_speed_10m") or 0.0)
    weather_code = int(current.get("weather_code") or 0)
    is_day = bool(int(current.get("is_day") if current.get("is_day") is not None else 1))
    observed_at = _format_observed_at(str(current.get("time") or ""))

    condition, icon, theme = resolve_weather_meta(weather_code, is_day=is_day)

    dates = daily_raw.get("time") or []
    d_codes = daily_raw.get("weather_code") or []
    d_max = daily_raw.get("temperature_2m_max") or []
    d_min = daily_raw.get("temperature_2m_min") or []
    d_precip = daily_raw.get("precipitation_probability_max") or []

    daily_list: List[DailyForecast] = []
    for idx, date_str in enumerate(dates[:5]):
        w_code = int(d_codes[idx]) if idx < len(d_codes) and d_codes[idx] is not None else weather_code
        t_max = float(d_max[idx]) if idx < len(d_max) and d_max[idx] is not None else temperature
        t_min = float(d_min[idx]) if idx < len(d_min) and d_min[idx] is not None else temperature
        p_prob = (
            int(round(float(d_precip[idx])))
            if idx < len(d_precip) and d_precip[idx] is not None
            else None
        )
        d_cond, d_icon, d_theme = resolve_weather_meta(w_code, is_day=True)
        daily_list.append(
            DailyForecast(
                date=str(date_str),
                day_label=_format_day_label(str(date_str), idx),
                weather_code=w_code,
                condition=d_cond,
                icon=d_icon,
                theme=d_theme,
                temp_min=t_min,
                temp_max=t_max,
                precip_prob=p_prob,
            )
        )

    today_min = daily_list[0].temp_min if daily_list else temperature
    today_max = daily_list[0].temp_max if daily_list else temperature
    today_precip_prob = daily_list[0].precip_prob if daily_list else None
    aqi_level, aqi_badge_class = classify_aqi(us_aqi)
    advice = generate_advice(
        temperature=temperature,
        apparent_temperature=apparent_temperature,
        weather_code=weather_code,
        today_precip_prob=today_precip_prob,
        us_aqi=us_aqi,
    )

    return WeatherReport(
        city=resolved_city,
        region=region,
        latitude=lat,
        longitude=lon,
        timezone=str(forecast_data.get("timezone") or geo.get("timezone") or "auto"),
        observed_at=observed_at,
        temperature=temperature,
        apparent_temperature=apparent_temperature,
        humidity=humidity,
        wind_speed=wind_speed,
        weather_code=weather_code,
        condition=condition,
        icon=icon,
        theme=theme,
        is_day=is_day,
        today_min=today_min,
        today_max=today_max,
        today_precip_prob=today_precip_prob,
        us_aqi=us_aqi,
        pm2_5=pm2_5,
        aqi_level=aqi_level,
        aqi_badge_class=aqi_badge_class,
        advice=advice,
        daily=daily_list,
    )
