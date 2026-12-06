"""X / Twitter URL extraction & concurrent dual-source API fetcher (fxtwitter + syndication)."""
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Literal, Optional
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx

from . import config

logger = logging.getLogger("xsummary.api")

CN_TZ = timezone(timedelta(hours=8))

TWEET_URL_RE = re.compile(
    r"https?://(?:(?:www|mobile)\.)?"
    r"(?:x\.com|twitter\.com|fxtwitter\.com|vxtwitter\.com|fixupx\.com|fixvx\.com)"
    r"/(?:i/web|[A-Za-z0-9_]{1,30})/status/(\d+)(?:[/?#][^\s<>\"'\]）)]*)?",
    re.IGNORECASE,
)

CQ_JSON_RE = re.compile(r"\[CQ:json,data=([^\]]+)\]")

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
}

_shared_client: Optional[httpx.AsyncClient] = None
_shared_client_loop = None


def get_http_client() -> httpx.AsyncClient:
    """Return a reusable keep-alive AsyncClient bound to the current event loop."""
    global _shared_client, _shared_client_loop
    loop = asyncio.get_running_loop()
    if _shared_client is None or _shared_client.is_closed or _shared_client_loop is not loop:
        kwargs: Dict[str, Any] = {
            "timeout": config.MEDIA_TIMEOUT,
            "headers": DEFAULT_HEADERS,
            "follow_redirects": True,
            "limits": httpx.Limits(max_connections=20, max_keepalive_connections=10),
        }
        if config.PROXY_URL:
            kwargs["proxy"] = config.PROXY_URL
        _shared_client = httpx.AsyncClient(**kwargs)
        _shared_client_loop = loop
    return _shared_client


async def close_http_client() -> None:
    global _shared_client, _shared_client_loop
    if _shared_client is not None and not _shared_client.is_closed:
        await _shared_client.aclose()
    _shared_client = None
    _shared_client_loop = None


@dataclass
class MediaItem:
    kind: Literal["photo", "video", "gif"]
    url: str
    thumbnail_url: str
    width: int = 0
    height: int = 0
    duration_sec: float = 0.0


@dataclass
class TweetData:
    tweet_id: str
    url: str
    author_name: str
    author_handle: str
    author_avatar_url: str
    verified: bool = False
    created_at_cn: str = ""
    text: str = ""
    media: List[MediaItem] = field(default_factory=list)
    quote: Optional["TweetData"] = None
    card_title: Optional[str] = None
    card_desc: Optional[str] = None
    card_domain: Optional[str] = None
    card_image_url: Optional[str] = None
    replies: Optional[int] = None
    retweets: Optional[int] = None
    likes: Optional[int] = None
    views: Optional[int] = None
    possibly_sensitive: bool = False
    source: str = "fxtwitter"

    @property
    def photos(self) -> List[MediaItem]:
        return [m for m in self.media if m.kind == "photo"]

    @property
    def videos(self) -> List[MediaItem]:
        return [m for m in self.media if m.kind in ("video", "gif")]


def _collect_urls_from_json(obj: Any, out: List[str]) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ("qqdocurl", "jumpUrl", "url", "link") and isinstance(v, str):
                out.append(v)
            else:
                _collect_urls_from_json(v, out)
    elif isinstance(obj, list):
        for item in obj:
            _collect_urls_from_json(item, out)


def extract_tweet_ids(raw_message: str, limit: int = config.MAX_TWEETS_PER_MSG) -> List[str]:
    """Extract unique tweet IDs from plain text and QQ JSON share cards."""
    candidates: List[str] = [raw_message]

    for m in CQ_JSON_RE.finditer(raw_message):
        payload = html.unescape(m.group(1))
        try:
            parsed = json.loads(payload)
            _collect_urls_from_json(parsed, candidates)
        except Exception:
            candidates.append(payload)

    seen = set()
    ids: List[str] = []
    for text in candidates:
        for match in TWEET_URL_RE.finditer(text):
            tid = match.group(1)
            if tid not in seen:
                seen.add(tid)
                ids.append(tid)
                if len(ids) >= limit:
                    return ids
    return ids


def rewrite_pbs_image_url(url: str, size: str = "medium") -> str:
    """Rewrite pbs.twimg.com media URL to requested size (small/medium/large)."""
    if not url or "pbs.twimg.com/media/" not in url:
        return url
    parsed = urlparse(url)
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    if "format" not in params:
        path = parsed.path
        if "." in path.rsplit("/", 1)[-1]:
            base, ext = path.rsplit(".", 1)
            ext_lower = ext.lower()
            if ext_lower in ("jpg", "jpeg", "png", "webp"):
                parsed = parsed._replace(path=base)
                params["format"] = "jpg" if ext_lower == "jpeg" else ext_lower
            else:
                params["format"] = "jpg"
        else:
            params["format"] = "jpg"
    params["name"] = size
    return urlunparse(parsed._replace(query=urlencode(params)))


def format_count(n: Optional[int]) -> Optional[str]:
    if n is None:
        return None
    if n >= 100_000_000:
        return f"{n / 100_000_000:.1f}亿"
    if n >= 10_000:
        return f"{n / 10_000:.1f}万"
    return str(n)


def format_duration(sec: float) -> str:
    total = max(0, int(round(sec)))
    mins, rem = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours}:{mins:02d}:{rem:02d}"
    return f"{mins}:{rem:02d}"


def _ts_to_cn_str(ts: Optional[int | float], iso_str: Optional[str] = None) -> str:
    try:
        if ts:
            return datetime.fromtimestamp(float(ts), tz=CN_TZ).strftime("%Y-%m-%d %H:%M")
        if iso_str:
            if "T" in iso_str and iso_str.endswith("Z"):
                dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
            else:
                dt = datetime.strptime(iso_str, "%a %b %d %H:%M:%S %z %Y")
            return dt.astimezone(CN_TZ).strftime("%Y-%m-%d %H:%M")
    except Exception:
        pass
    return ""


def _parse_fxtwitter_tweet(t: dict, depth: int = 0) -> TweetData:
    author = t.get("author") or {}
    handle = author.get("screen_name") or "unknown"
    tid = str(t.get("id") or "")
    url = t.get("url") or f"https://x.com/{handle}/status/{tid}"

    media_list: List[MediaItem] = []
    media_obj = t.get("media") or {}
    all_media = media_obj.get("all")
    if isinstance(all_media, list) and all_media:
        for item in all_media:
            mtype = (item.get("type") or "").lower()
            if mtype == "photo":
                media_list.append(
                    MediaItem(
                        kind="photo",
                        url=item.get("url") or "",
                        thumbnail_url=item.get("url") or "",
                        width=int(item.get("width") or 0),
                        height=int(item.get("height") or 0),
                    )
                )
            elif mtype in ("video", "gif"):
                media_list.append(
                    MediaItem(
                        kind="gif" if mtype == "gif" else "video",
                        url=item.get("url") or "",
                        thumbnail_url=item.get("thumbnail_url") or "",
                        width=int(item.get("width") or 0),
                        height=int(item.get("height") or 0),
                        duration_sec=float(item.get("duration") or 0.0),
                    )
                )
    else:
        for p in media_obj.get("photos") or []:
            media_list.append(
                MediaItem(
                    kind="photo",
                    url=p.get("url") or "",
                    thumbnail_url=p.get("url") or "",
                    width=int(p.get("width") or 0),
                    height=int(p.get("height") or 0),
                )
            )
        for v in media_obj.get("videos") or []:
            vtype = (v.get("type") or "video").lower()
            media_list.append(
                MediaItem(
                    kind="gif" if vtype == "gif" else "video",
                    url=v.get("url") or "",
                    thumbnail_url=v.get("thumbnail_url") or "",
                    width=int(v.get("width") or 0),
                    height=int(v.get("height") or 0),
                    duration_sec=float(v.get("duration") or 0.0),
                )
            )

    quote_data: Optional[TweetData] = None
    if depth == 0 and isinstance(t.get("quote"), dict):
        quote_data = _parse_fxtwitter_tweet(t["quote"], depth=1)

    card = t.get("card") or {}
    card_img = None
    if isinstance(card.get("image"), dict):
        card_img = card["image"].get("url")

    text = (t.get("text") or "").strip()

    return TweetData(
        tweet_id=tid,
        url=url,
        author_name=author.get("name") or handle,
        author_handle=handle,
        author_avatar_url=author.get("avatar_url") or "",
        verified=bool(author.get("verification") or author.get("verified")),
        created_at_cn=_ts_to_cn_str(t.get("created_timestamp"), t.get("created_at")),
        text=text,
        media=media_list,
        quote=quote_data,
        card_title=card.get("title"),
        card_desc=card.get("description"),
        card_domain=card.get("domain"),
        card_image_url=card_img,
        replies=t.get("replies"),
        retweets=t.get("retweets") if t.get("retweets") is not None else t.get("reposts"),
        likes=t.get("likes"),
        views=t.get("views"),
        possibly_sensitive=bool(t.get("possibly_sensitive")),
        source="fxtwitter",
    )


def _parse_syndication_tweet(d: dict, depth: int = 0) -> TweetData:
    user = d.get("user") or {}
    handle = user.get("screen_name") or "unknown"
    tid = str(d.get("id_str") or d.get("id") or "")
    url = f"https://x.com/{handle}/status/{tid}"

    avatar = (user.get("profile_image_url_https") or "").replace("_normal.", "_200x200.")

    text = d.get("text") or ""
    entities = d.get("entities") or {}
    for u in entities.get("urls") or []:
        short = u.get("url")
        expanded = u.get("expanded_url") or u.get("display_url")
        if short and expanded:
            text = text.replace(short, expanded)
    for m in entities.get("media") or []:
        short = m.get("url")
        if short:
            text = text.replace(short, "")
    text = html.unescape(text).strip()

    media_list: List[MediaItem] = []
    details = d.get("mediaDetails") or []
    for item in details:
        mtype = (item.get("type") or "").lower()
        if mtype == "photo":
            img_url = item.get("media_url_https") or ""
            orig = item.get("original_info") or {}
            media_list.append(
                MediaItem(
                    kind="photo",
                    url=img_url,
                    thumbnail_url=img_url,
                    width=int(orig.get("width") or 0),
                    height=int(orig.get("height") or 0),
                )
            )
        elif mtype in ("video", "animated_gif"):
            vinfo = item.get("video_info") or {}
            variants = [
                v for v in (vinfo.get("variants") or [])
                if v.get("content_type") == "video/mp4" and v.get("url")
            ]
            variants.sort(key=lambda x: int(x.get("bitrate") or 0), reverse=True)
            best_url = variants[0]["url"] if variants else ""
            dur_ms = float(vinfo.get("duration_millis") or 0.0)
            media_list.append(
                MediaItem(
                    kind="gif" if mtype == "animated_gif" else "video",
                    url=best_url,
                    thumbnail_url=item.get("media_url_https") or "",
                    duration_sec=dur_ms / 1000.0,
                )
            )
    if not media_list:
        for p in d.get("photos") or []:
            media_list.append(
                MediaItem(
                    kind="photo",
                    url=p.get("url") or "",
                    thumbnail_url=p.get("url") or "",
                    width=int(p.get("width") or 0),
                    height=int(p.get("height") or 0),
                )
            )

    quote_data: Optional[TweetData] = None
    if depth == 0 and isinstance(d.get("quoted_tweet"), dict):
        quote_data = _parse_syndication_tweet(d["quoted_tweet"], depth=1)

    return TweetData(
        tweet_id=tid,
        url=url,
        author_name=user.get("name") or handle,
        author_handle=handle,
        author_avatar_url=avatar,
        verified=bool(user.get("is_blue_verified") or user.get("verified")),
        created_at_cn=_ts_to_cn_str(None, d.get("created_at")),
        text=text,
        media=media_list,
        quote=quote_data,
        replies=d.get("conversation_count"),
        retweets=None,
        likes=d.get("favorite_count"),
        views=None,
        possibly_sensitive=bool(d.get("possibly_sensitive")),
        source="syndication",
    )


async def _fetch_fxtwitter(client: httpx.AsyncClient, tweet_id: str) -> Optional[TweetData]:
    try:
        resp = await client.get(
            f"https://api.fxtwitter.com/i/status/{tweet_id}",
            timeout=config.API_TIMEOUT,
        )
        if resp.status_code == 200:
            data = resp.json()
            if data.get("code") == 200 and isinstance(data.get("tweet"), dict):
                return _parse_fxtwitter_tweet(data["tweet"])
        else:
            logger.debug("fxtwitter HTTP %s for %s", resp.status_code, tweet_id)
    except Exception as exc:
        logger.debug("fxtwitter error for %s: %s", tweet_id, exc)
    return None


async def _fetch_syndication(client: httpx.AsyncClient, tweet_id: str) -> Optional[TweetData]:
    try:
        resp = await client.get(
            "https://cdn.syndication.twimg.com/tweet-result",
            params={"id": tweet_id, "token": "1"},
            timeout=config.API_TIMEOUT,
        )
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, dict) and (data.get("id_str") or data.get("text") is not None):
                return _parse_syndication_tweet(data)
        else:
            logger.debug("syndication HTTP %s for %s", resp.status_code, tweet_id)
    except Exception as exc:
        logger.debug("syndication error for %s: %s", tweet_id, exc)
    return None


async def fetch_tweet(tweet_id: str, force_fallback: bool = False) -> Optional[TweetData]:
    """Fetch fxtwitter and syndication concurrently; prefer fxtwitter when both succeed."""
    client = get_http_client()

    if force_fallback:
        return await _fetch_syndication(client, tweet_id)

    fx_res, syn_res = await asyncio.gather(
        _fetch_fxtwitter(client, tweet_id),
        _fetch_syndication(client, tweet_id),
    )
    if fx_res is not None:
        return fx_res
    if syn_res is not None:
        return syn_res
    logger.warning("Both fxtwitter and syndication failed for tweet %s", tweet_id)
    return None
