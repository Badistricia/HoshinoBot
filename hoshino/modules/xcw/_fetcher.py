# -*- coding: utf-8 -*-
"""BWIKI & curated tsundere scold voice fetcher/cache manager for xcw voice box."""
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
CUSTOM_SCOLD_DIR = VOICES_DIR / "scold"
CATALOG_PATH = DATA_DIR / "catalog.json"
PROXY_URL = "http://127.0.0.1:7891"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)

CHARA_PAGES = {
    "kyoka": "镜华",
    "kyaru": "凯露",
}

# 经过人工核验的真正怼人/傲娇骂人 BWIKI 台词关键词（绝不混入温和日常）
_STRICT_BWIKI_SCOLD_RE = re.compile(
    r"(?:别随便.*搭话|宰、宰了你|赶紧给我忘掉|不要摸我的头|变态|不审者|无路赛)",
    re.IGNORECASE,
)

# 精选经典二次元傲娇骂人短音频（Baka / Hentai / Urusai）
CURATED_SCOLD_CLIPS = [
    ("scold_urusai_shana", "无路赛！（夏娜）", "https://www.myinstants.com/media/sounds/urusai.mp3"),
    ("scold_urusai_x3", "无路赛！无路赛！无路赛！", "https://www.myinstants.com/media/sounds/urusai-x3.mp3"),
    ("scold_baka_hentai_urusai", "Baka! Hentai! Urusai! Mo shiranai!", "https://www.myinstants.com/media/sounds/ubaka-hentai-urusai-mo-shiranai-pekora-u.mp3"),
    ("scold_moo_urusai", "Moo! Urusai!", "https://www.myinstants.com/media/sounds/aqua-hurts-her-back-due-to-lack-of-exercise-mp3cut.mp3"),
    ("scold_tsundere_baka", "Tsundere Baka!", "https://www.myinstants.com/media/sounds/tsundere-baka-lol.mp3"),
    ("scold_baka_cirno", "Baka!", "https://www.myinstants.com/media/sounds/baka-cirno.mp3"),
    ("scold_oi_oi_baka", "Oi oi baka!", "https://www.myinstants.com/media/sounds/oi-oi-baka_ZPZFcW3.mp3"),
]

_MP3_RE = re.compile(r"(https?://patchwiki\.biligame\.com/images/pcr/[^\s\"'<>]+?\.mp3)", re.IGNORECASE)
_BOND_STAT_RE = re.compile(r"^羁绊\s*\d+\s*\|")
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

        if not joined or _BOND_STAT_RE.match(joined) or joined in ("Cygames", "1星立绘语音文字", "3星立绘语音文字", "6星立绘语音文字"):
            continue
        if "立绘语音文字" in joined and len(joined) < 16:
            continue

        seen_urls.add(url)
        is_short_battle = joined in _SHORT_BATTLE_LABELS
        is_scold = bool(_STRICT_BWIKI_SCOLD_RE.search(joined))

        tags = ["normal"]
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


def _build_proxy_client(timeout: float = 15.0) -> httpx.AsyncClient:
    headers = {"User-Agent": USER_AGENT}
    try:
        return httpx.AsyncClient(proxy=PROXY_URL, timeout=timeout, follow_redirects=True, headers=headers)
    except TypeError:
        return httpx.AsyncClient(proxies=PROXY_URL, timeout=timeout, follow_redirects=True, headers=headers)


async def refresh_voice_catalog(max_per_chara: int = 35) -> Dict[str, int]:
    """Fetch Kyoka/Kyaru voices from BWIKI and curated tsundere scold clips."""
    VOICES_DIR.mkdir(parents=True, exist_ok=True)
    CUSTOM_SCOLD_DIR.mkdir(parents=True, exist_ok=True)

    headers = {"User-Agent": USER_AGENT, "Referer": "https://wiki.biligame.com/"}
    sem = asyncio.Semaphore(6)
    all_saved: List[Dict[str, Any]] = []
    counts: Dict[str, int] = {"kyoka": 0, "kyaru": 0, "scold_extra": 0}

    # 1. BWIKI direct download (Kyoka & Kyaru)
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
            parsed.sort(key=lambda e: (0 if "scold" in e["tags"] else (1 if "daily" in e["tags"] else 2)))
            selected = parsed[:max_per_chara]

            results = await asyncio.gather(*(_download_one(client, sem, e) for e in selected))
            saved = [r for r in results if r is not None]
            all_saved.extend(saved)
            counts[chara_key] = len(saved)

    # 2. Curated scold clips via proxy (Baka / Hentai / Urusai)
    scold_entries = [
        {
            "id": cid,
            "chara": "scold",
            "text": text,
            "url": url,
            "tags": ["scold"],
            "file": f"scold/{cid}.mp3",
        }
        for cid, text, url in CURATED_SCOLD_CLIPS
    ]
    async with _build_proxy_client(timeout=15.0) as pclient:
        s_results = await asyncio.gather(*(_download_one(pclient, sem, e) for e in scold_entries))
        s_saved = [r for r in s_results if r is not None]
        all_saved.extend(s_saved)
        counts["scold_extra"] = len(s_saved)

    if all_saved:
        CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = CATALOG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"voices": all_saved}, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(CATALOG_PATH)

    return counts


def load_catalog() -> List[Dict[str, Any]]:
    voices: List[Dict[str, Any]] = []
    known_files = set()
    if CATALOG_PATH.is_file():
        try:
            data = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
            for v in data.get("voices") or []:
                rel = str(v.get("file", ""))
                if isinstance(v, dict) and rel and (VOICES_DIR / rel).is_file():
                    voices.append(v)
                    known_files.add(rel)
        except Exception:
            pass

    # Auto-discover any custom user-dropped MP3/OGG/WAV inside data/voices/scold/
    if CUSTOM_SCOLD_DIR.is_dir():
        for p in sorted(CUSTOM_SCOLD_DIR.iterdir()):
            if p.is_file() and p.suffix.lower() in (".mp3", ".ogg", ".wav", ".amr") and p.stat().st_size > 1024:
                rel = f"scold/{p.name}"
                if rel not in known_files:
                    voices.append(
                        {
                            "id": f"custom_{p.stem}",
                            "chara": "scold",
                            "text": p.stem,
                            "tags": ["scold"],
                            "file": rel,
                        }
                    )
                    known_files.add(rel)
    return voices
