# -*- coding: utf-8 -*-
"""抓取歌曲详情、高赞热评并将图片转为内联 Data URI。"""
from __future__ import annotations

import asyncio
import base64
import re
from typing import Any, Dict, List, Optional

import httpx

from hoshino import logger

HTTP_TIMEOUT = 8.0
MAX_IMAGE_BYTES = 4 * 1024 * 1024
MAX_HOT_COMMENTS = 3

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

NETEASE_HEADERS = {
    "User-Agent": USER_AGENT,
    "Referer": "https://music.163.com/",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

QQ_HEADERS = {
    "User-Agent": USER_AGENT,
    "Referer": "https://y.qq.com/",
    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
}


def format_duration_ms(ms: Optional[Any]) -> str:
    """将毫秒时长格式化为 mm:ss 或 h:mm:ss。"""
    try:
        total_sec = int(round(float(ms) / 1000.0))
    except (TypeError, ValueError):
        return ""
    if total_sec <= 0:
        return ""
    hours, rem = divmod(total_sec, 3600)
    minutes, seconds = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def format_count(num: Optional[Any]) -> str:
    """将评论数或点赞数格式化为紧凑中文计数。"""
    try:
        n = int(num)
    except (TypeError, ValueError):
        return "0"
    if n < 0:
        n = 0
    if n >= 100_000_000:
        val = f"{n / 100_000_000:.1f}".rstrip("0").rstrip(".")
        return f"{val}亿"
    if n >= 10_000:
        val = f"{n / 10_000:.1f}".rstrip("0").rstrip(".")
        return f"{val}万"
    return str(n)


def truncate_comment(text: str, max_chars: int = 150, max_lines: int = 4) -> str:
    """规范化并合理截断评论文本，防止极端长文撑爆卡片高度。"""
    if not text:
        return ""
    # 合并连续空行，去除首尾空白
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    lines = [line.strip() for line in cleaned.split("\n")]
    lines = [line for line in lines if line]
    truncated = False

    if len(lines) > max_lines:
        lines = lines[:max_lines]
        truncated = True

    joined = "\n".join(lines)
    if len(joined) > max_chars:
        joined = joined[:max_chars].rstrip()
        truncated = True

    if truncated and not joined.endswith("…"):
        joined += "…"
    return joined


def first_char(name: str) -> str:
    """取用户昵称首字作为头像加载失败时的占位符。"""
    s = (name or "").strip()
    return s[0].upper() if s else "♪"


def _with_netease_resize(url: str, param: str) -> str:
    if not url:
        return ""
    if "music.126.net" in url and "?" not in url:
        return f"{url}?param={param}"
    return url


def _detect_image_mime(content_type: str, data: bytes) -> Optional[str]:
    ct = (content_type or "").split(";")[0].strip().lower()
    if ct.startswith("image/"):
        return ct
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return None


async def _fetch_image_data_uri(
    client: httpx.AsyncClient,
    url: str,
    headers: Dict[str, str],
) -> str:
    """下载图片并编码为 data:image/...;base64,...，失败时返回空字符串。"""
    if not url:
        return ""
    target_url = url.replace("http://", "https://", 1) if url.startswith("http://") else url
    try:
        resp = await client.get(target_url, headers=headers)
        if resp.status_code != 200 or not resp.content:
            return ""
        if len(resp.content) > MAX_IMAGE_BYTES:
            return ""
        mime = _detect_image_mime(resp.headers.get("content-type", ""), resp.content)
        if not mime:
            return ""
        b64 = base64.b64encode(resp.content).decode("ascii")
        return f"data:{mime};base64,{b64}"
    except Exception as exc:
        logger.debug(f"[music] 图片下载失败 ({target_url}): {type(exc).__name__}: {exc}")
        return ""


async def _fetch_json(
    client: httpx.AsyncClient,
    url: str,
    headers: Dict[str, str],
) -> Dict[str, Any]:
    try:
        resp = await client.get(url, headers=headers)
        if resp.status_code != 200:
            logger.warning(f"[music] 接口返回非 200 ({resp.status_code}): {url}")
            return {}
        data = resp.json()
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        logger.warning(f"[music] 接口请求失败 ({url}): {type(exc).__name__}: {exc}")
        return {}


async def _fetch_netease_detail(song: Dict[str, Any]) -> Dict[str, Any]:
    song_id = str(song.get("id", "")).strip()
    detail_url = f"https://music.163.com/api/song/detail/?id={song_id}&ids=%5B{song_id}%5D"
    comment_url = f"https://music.163.com/api/v1/resource/comments/R_SO_4_{song_id}?limit=5&offset=0"

    name = song.get("name") or "未知歌曲"
    artists = song.get("artists") or "未知歌手"
    album = song.get("album") or ""
    cover_url = song.get("image") or ""
    duration_str = ""
    total_comments = 0
    hot_comments: List[Dict[str, Any]] = []

    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT, follow_redirects=True) as client:
        detail_data, comment_data = await asyncio.gather(
            _fetch_json(client, detail_url, NETEASE_HEADERS),
            _fetch_json(client, comment_url, NETEASE_HEADERS),
        )

        # 解析歌曲详情
        songs = detail_data.get("songs") or []
        if songs and isinstance(songs[0], dict):
            info = songs[0]
            name = info.get("name") or name
            api_artists = [
                a.get("name", "").strip()
                for a in (info.get("artists") or [])
                if isinstance(a, dict) and a.get("name")
            ]
            if api_artists:
                artists = " / ".join(api_artists)
            album_info = info.get("album") or {}
            if isinstance(album_info, dict):
                album = album_info.get("name") or album
                cover_url = album_info.get("picUrl") or cover_url
            duration_str = format_duration_ms(info.get("duration"))

        # 解析总评论与 Top 3 高赞热评
        if comment_data:
            try:
                total_comments = int(comment_data.get("total") or 0)
            except (TypeError, ValueError):
                total_comments = 0

            raw_hots = comment_data.get("hotComments") or []
            if isinstance(raw_hots, list):
                valid_hots = [c for c in raw_hots if isinstance(c, dict) and (c.get("content") or "").strip()]
                valid_hots.sort(key=lambda c: int(c.get("likedCount") or 0), reverse=True)
                for idx, item in enumerate(valid_hots[:MAX_HOT_COMMENTS], start=1):
                    user = item.get("user") or {}
                    nickname = (user.get("nickname") or "网易云用户").strip()
                    liked = int(item.get("likedCount") or 0)
                    hot_comments.append(
                        {
                            "rank": idx,
                            "nickname": nickname,
                            "initial": first_char(nickname),
                            "avatar_url": user.get("avatarUrl") or "",
                            "avatar_data_uri": "",
                            "content": truncate_comment(str(item.get("content") or "")),
                            "liked_count": liked,
                            "liked_text": format_count(liked),
                            "time_str": str(item.get("timeStr") or "").strip(),
                        }
                    )

        # 并发下载封面图与热评头像并内联为 Data URI
        img_headers = {
            "User-Agent": USER_AGENT,
            "Referer": "https://music.163.com/",
        }
        image_tasks = [
            _fetch_image_data_uri(client, _with_netease_resize(cover_url, "600y600"), img_headers)
        ]
        for hc in hot_comments:
            image_tasks.append(
                _fetch_image_data_uri(
                    client,
                    _with_netease_resize(hc["avatar_url"], "120y120"),
                    img_headers,
                )
            )
        image_results = await asyncio.gather(*image_tasks)
        cover_data_uri = image_results[0]
        for hc, avatar_uri in zip(hot_comments, image_results[1:]):
            hc["avatar_data_uri"] = avatar_uri
            hc.pop("avatar_url", None)

    top_liked = max((c["liked_count"] for c in hot_comments), default=0)
    song_url = song.get("url") or f"https://music.163.com/song?id={song_id}"

    return {
        "platform": "163",
        "platform_name": "网易云音乐",
        "song_id": song_id,
        "name": name,
        "artists": artists,
        "album": album,
        "duration": duration_str,
        "url": song_url,
        "cover_data_uri": cover_data_uri,
        "total_comments": total_comments,
        "total_comments_text": format_count(total_comments) if total_comments > 0 else "",
        "top_liked": top_liked,
        "top_liked_text": format_count(top_liked) if top_liked > 0 else "",
        "hot_comments": hot_comments,
    }


async def _fetch_qq_detail(song: Dict[str, Any]) -> Dict[str, Any]:
    name = song.get("name") or song.get("title") or "未知歌曲"
    artists = song.get("artists") or song.get("content") or "未知歌手"
    album = song.get("album") or ""
    duration_sec = song.get("duration") or song.get("interval") or 0
    duration_str = format_duration_ms(duration_sec * 1000) if duration_sec else ""
    song_url = song.get("url") or ""

    cover_url = song.get("image") or ""
    albummid = str(song.get("albummid") or "").strip()
    if not cover_url and albummid:
        cover_url = f"https://y.gtimg.cn/music/photo_new/T002R500x500M000{albummid}.jpg"

    cover_data_uri = ""
    if cover_url:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT, follow_redirects=True) as client:
            cover_data_uri = await _fetch_image_data_uri(client, cover_url, QQ_HEADERS)

    return {
        "platform": "qq",
        "platform_name": "QQ音乐",
        "song_id": str(song.get("songmid") or song.get("id") or ""),
        "name": name,
        "artists": artists,
        "album": album,
        "duration": duration_str,
        "url": song_url,
        "cover_data_uri": cover_data_uri,
        "total_comments": 0,
        "total_comments_text": "",
        "top_liked": 0,
        "top_liked_text": "",
        "hot_comments": [],
    }


async def fetch_music_detail(song: Dict[str, Any]) -> Dict[str, Any]:
    """根据歌曲来源抓取完整元数据、热评与内联封面/头像。"""
    if song.get("type") == "163" and song.get("id"):
        return await _fetch_netease_detail(song)

    if song.get("subtype") == "qq" or "y.qq.com" in str(song.get("url") or ""):
        return await _fetch_qq_detail(song)

    # 通用兜底来源
    cover_url = song.get("image") or ""
    cover_data_uri = ""
    if cover_url:
        async with httpx.AsyncClient(timeout=HTTP_TIMEOUT, follow_redirects=True) as client:
            cover_data_uri = await _fetch_image_data_uri(
                client, cover_url, {"User-Agent": USER_AGENT}
            )
    return {
        "platform": "other",
        "platform_name": "在线音乐",
        "song_id": str(song.get("id") or ""),
        "name": song.get("name") or song.get("title") or "未知歌曲",
        "artists": song.get("artists") or song.get("content") or "未知歌手",
        "album": song.get("album") or "",
        "duration": "",
        "url": song.get("url") or "",
        "cover_data_uri": cover_data_uri,
        "total_comments": 0,
        "total_comments_text": "",
        "top_liked": 0,
        "top_liked_text": "",
        "hot_comments": [],
    }
