"""NetEase Cloud Music hot-comment curator for hiumsentences."""
from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import httpx

CN_TZ = timezone(timedelta(hours=8))
DEFAULT_QUOTES_PATH = Path(__file__).resolve().parent / "data" / "live_emo_quotes.json"

SEARCH_URL = "https://music.163.com/api/search/get/web"
COMMENTS_URL_TMPL = "https://music.163.com/api/v1/resource/comments/R_SO_4_{song_id}"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Referer": "https://music.163.com/",
}

# 40 首经久不衰的伤感/深夜/emo 华语代表作 (song, artist)
EMO_TRACKS: Tuple[Tuple[str, str], ...] = (
    ("富士山下", "陈奕迅"),
    ("淘汰", "陈奕迅"),
    ("红玫瑰", "陈奕迅"),
    ("好久不见", "陈奕迅"),
    ("十年", "陈奕迅"),
    ("搁浅", "周杰伦"),
    ("枫", "周杰伦"),
    ("说好的幸福呢", "周杰伦"),
    ("晴天", "周杰伦"),
    ("借口", "周杰伦"),
    ("可惜没如果", "林俊杰"),
    ("修炼爱情", "林俊杰"),
    ("消愁", "毛不易"),
    ("像我这样的人", "毛不易"),
    ("借", "毛不易"),
    ("演员", "薛之谦"),
    ("你还要我怎样", "薛之谦"),
    ("绅士", "薛之谦"),
    ("水星记", "郭顶"),
    ("杀死那个石家庄人", "万能青年旅店"),
    ("理想", "赵雷"),
    ("成都", "赵雷"),
    ("年少有为", "李荣浩"),
    ("说谎", "林宥嘉"),
    ("成全", "林宥嘉"),
    ("我怀念的", "孙燕姿"),
    ("盛夏的果实", "莫文蔚"),
    ("突然好想你", "五月天"),
    ("云烟成雨", "房东的猫"),
    ("易燃易爆", "陈粒"),
    ("爱人错过", "告五人"),
    ("山海", "草东没有派对"),
    ("大风吹", "草东没有派对"),
    ("关于我爱你", "张悬"),
    ("可惜不是你", "梁静茹"),
    ("失落沙洲", "徐佳莹"),
    ("安和桥", "宋冬野"),
    ("清明雨上", "许嵩"),
    ("平凡之路", "朴树"),
    ("山丘", "李宗盛"),
)

BLACKLIST_KEYWORDS: Tuple[str, ...] = (
    "打卡",
    "签到",
    "热评",
    "赞我",
    "点赞",
    "广告",
    "微信",
    "qq",
    "http",
    "www.",
    "祝大家",
    "生日快乐",
    "高考加油",
    "考研上岸",
    "互赞",
    "互关",
    "前排",
    "沙发",
    "日推",
)

MIN_COMMENT_LEN = 18
MAX_COMMENT_LEN = 95
MAX_QUOTES_PER_TRACK = 6

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_REPEAT_CHAR_RE = re.compile(r"(.)\1{4,}")


def filter_comment(
    raw_content: str,
    min_len: int = MIN_COMMENT_LEN,
    max_len: int = MAX_COMMENT_LEN,
) -> Optional[str]:
    """Clean and filter a NetEase comment for melancholic/emo quality."""
    if not raw_content or not isinstance(raw_content, str):
        return None

    cleaned = " ".join(raw_content.replace("\u3000", " ").split()).strip()
    if len(cleaned) < min_len or len(cleaned) > max_len:
        return None

    lowered = cleaned.lower()
    for kw in BLACKLIST_KEYWORDS:
        if kw in lowered:
            return None

    if _REPEAT_CHAR_RE.search(cleaned):
        return None

    if len(_CJK_RE.findall(cleaned)) < 6:
        return None

    return cleaned


def format_quote(content: str, song_name: str) -> str:
    return f"{content}\n——网易云音乐热评《{song_name}》"


async def _search_song_id(
    client: httpx.AsyncClient,
    song: str,
    artist: str,
) -> Optional[int]:
    try:
        resp = await client.get(
            SEARCH_URL,
            params={"s": f"{song} {artist}", "type": 1, "limit": 1},
        )
        if resp.status_code != 200:
            return None
        data = resp.json()
        songs = (data.get("result") or {}).get("songs") or []
        if not songs:
            return None
        song_id = songs[0].get("id")
        return int(song_id) if song_id is not None else None
    except Exception:
        return None


async def _fetch_hot_comments(
    client: httpx.AsyncClient,
    song_id: int,
    limit: int = 15,
) -> List[Dict[str, Any]]:
    try:
        resp = await client.get(
            COMMENTS_URL_TMPL.format(song_id=int(song_id)),
            params={"limit": int(limit), "offset": 0},
        )
        if resp.status_code != 200:
            return []
        data = resp.json()
        hot = data.get("hotComments")
        return hot if isinstance(hot, list) else []
    except Exception:
        return []


async def _fetch_track_quotes(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    song: str,
    artist: str,
) -> List[str]:
    async with sem:
        song_id = await _search_song_id(client, song, artist)
        if song_id is None:
            return []
        hot_comments = await _fetch_hot_comments(client, song_id, limit=15)

    hot_comments.sort(key=lambda c: int(c.get("likedCount") or 0), reverse=True)
    results: List[str] = []
    seen_local = set()
    for item in hot_comments:
        cleaned = filter_comment(str(item.get("content") or ""))
        if cleaned is None or cleaned in seen_local:
            continue
        seen_local.add(cleaned)
        results.append(format_quote(cleaned, song))
        if len(results) >= MAX_QUOTES_PER_TRACK:
            break
    return results


async def curate_quotes(
    tracks: Sequence[Tuple[str, str]] = EMO_TRACKS,
    concurrency: int = 4,
) -> List[str]:
    sem = asyncio.Semaphore(max(1, int(concurrency)))
    async with httpx.AsyncClient(
        timeout=8.0,
        headers=DEFAULT_HEADERS,
        follow_redirects=True,
    ) as client:
        tasks = [
            _fetch_track_quotes(client, sem, song, artist)
            for song, artist in tracks
        ]
        nested = await asyncio.gather(*tasks, return_exceptions=True)

    quotes: List[str] = []
    seen = set()
    for chunk in nested:
        if isinstance(chunk, Exception) or not isinstance(chunk, list):
            continue
        for quote in chunk:
            if quote not in seen:
                seen.add(quote)
                quotes.append(quote)
    return quotes


def save_live_quotes(
    quotes: Sequence[str],
    path: Optional[Path] = None,
) -> Path:
    target = Path(path) if path is not None else DEFAULT_QUOTES_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": datetime.now(CN_TZ).isoformat(timespec="seconds"),
        "count": len(quotes),
        "quotes": list(quotes),
    }
    tmp_path = target.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, target)
    return target


def load_live_quotes(path: Optional[Path] = None) -> List[str]:
    target = Path(path) if path is not None else DEFAULT_QUOTES_PATH
    if not target.exists():
        return []
    try:
        with open(target, "r", encoding="utf-8") as f:
            data = json.load(f)
        quotes = data.get("quotes") if isinstance(data, dict) else None
        if not isinstance(quotes, list):
            return []
        return [q for q in quotes if isinstance(q, str) and q.strip()]
    except Exception:
        return []


async def refresh_live_quotes(
    tracks: Sequence[Tuple[str, str]] = EMO_TRACKS,
    path: Optional[Path] = None,
) -> int:
    """Fetch fresh hot comments and persist them if non-empty. Returns count saved."""
    quotes = await curate_quotes(tracks=tracks)
    if not quotes:
        return 0
    save_live_quotes(quotes, path=path)
    return len(quotes)
