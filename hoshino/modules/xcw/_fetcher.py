# -*- coding: utf-8 -*-
"""BWIKI voice fetcher & local cache manager for Kyoka (xcw) and Kyaru (凯留)."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup

logger = logging.getLogger("hoshino.modules.xcw.fetcher")

DATA_DIR = Path(__file__).resolve().parent / "data"
VOICES_DIR = DATA_DIR / "voices"
CATALOG_PATH = DATA_DIR / "catalog.json"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)

CHARA_PAGES = {
    "kyoka": "镜华",
    "kyaru": "凯露",
}

_MP3_RE = re.compile(r"(https?://patchwiki\.biligame\.com/images/pcr/[^\s\"'<>]+?\.mp3)", re.IGNORECASE)
_BOND_STAT_RE = re.compile(r"^羁绊\s*\d+\s*\|")
_SCOLD_RE = re.compile(
    r"(?:变态|可疑|笨蛋|别碰|别随便|搭话|吵|滚|讨厌|可恶|无路赛|哼|才不是|受击|失败|阵亡|不要|跟踪|暴露|放开|流氓|色狼)",
    re.IGNORECASE,
)
_SHORT_BATTLE_LABELS = {"普攻", "受击", "阵亡", "胜利", "失败", "战斗开始", "applaud", "thanks"}


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _parse_bwiki_voices(html_text: str, chara_key: str) -> List[Dict[str, Any]]:
    soup = BeautifulSoup(html_text, "lxml")
    entries: List[Dict[str, Any]] = []
    seen_urls = set()

    for tr in soup.select("tr"):
        html_str = str(tr)
        m = _MP3_RE.search(html_str)
        if not m:
            continue
        url = m.group(1).strip()
        if url in seen_urls:
            continue

        cells = [_clean_text(td.get_text(" ", strip=True)) for td in tr.select("th, td")]
        cells = [c for c in cells if c and not c.startswith("http")]
        joined = " | ".join(cells)

        # Skip pure bond stat rows (e.g. "羁绊2 | 魔法攻击力+15") and Cygames splash
        if not joined or _BOND_STAT_RE.match(joined) or joined in ("Cygames", "1星立绘语音文字", "3星立绘语音文字", "6星立绘语音文字"):
            continue
        if "立绘语音文字" in joined and len(joined) < 16:
            continue

        seen_urls.add(url)
        is_short_battle = joined in _SHORT_BATTLE_LABELS
        is_scold = bool(_SCOLD_RE.search(joined))

        tags = ["all"]
        if is_scold:
            tags.append("scold")
        if is_short_battle:
            tags.append("battle")
        else:
            tags.append("daily")

        vid = hashlib.md5(url.encode("utf-8")).hexdigest()[:12]
        entries.append(
            {
                "id": f"{chara_key}_{vid}",
                "chara": chara_key,
                "text": joined[:140],
                "url": url,
                "tags": tags,
                "file": f"{chara_key}/{vid}.mp3",
            }
        )

    return entries


async def _download_one(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    entry: Dict[str, Any],
) -> Optional[Dict[str, Any]]:
    target = VOICES_DIR / entry["file"]
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file() and target.stat().st_size > 1024:
        return entry

    async with sem:
        try:
            resp = await client.get(entry["url"])
            if resp.status_code != 200 or len(resp.content) < 1024:
                return None
            target.write_bytes(resp.content)
            return entry
        except Exception as exc:
            logger.debug("Failed to download voice %s: %s", entry["url"], exc)
            return None


async def refresh_voice_catalog(max_per_chara: int = 35) -> Dict[str, int]:
    """Fetch Kyoka and Kyaru voice clips from BWIKI and cache MP3s locally."""
    VOICES_DIR.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": USER_AGENT, "Referer": "https://wiki.biligame.com/"}
    sem = asyncio.Semaphore(6)
    all_saved: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {"kyoka": 0, "kyaru": 0}

    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, headers=headers) as client:
        for chara_key, page_name in CHARA_PAGES.items():
            url = f"https://wiki.biligame.com/pcr/{quote(page_name)}"
            try:
                resp = await client.get(url)
                resp.raise_for_status()
            except Exception as exc:
                logger.warning("Failed to fetch BWIKI page %s: %s", page_name, exc)
                continue

            parsed = _parse_bwiki_voices(resp.text, chara_key)
            # Prioritize scold & daily lines first, then short battle lines
            parsed.sort(key=lambda e: (0 if "scold" in e["tags"] else (1 if "daily" in e["tags"] else 2)))
            selected = parsed[:max_per_chara]

            results = await asyncio.gather(*(_download_one(client, sem, e) for e in selected))
            saved = [r for r in results if r is not None]
            all_saved.extend(saved)
            counts[chara_key] = len(saved)

    if all_saved:
        CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CATALOG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"voices": all_saved}, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(CATALOG_PATH)

    return counts


def load_catalog() -> List[Dict[str, Any]]:
    if not CATALOG_PATH.is_file():
        return []
    try:
        data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
        voices = data.get("voices") or []
        return [v for v in voices if isinstance(v, dict) and (VOICES_DIR / str(v.get("file", ""))).is_file()]
    except Exception:
        return []
