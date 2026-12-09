# -*- coding: utf-8 -*-
"""BWIKI official PCR character voice fetcher/cache manager for xcw voice box."""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup

logger = logging.getLogger("hoshino.modules.xcw.fetcher")

DATA_DIR = Path(__file__).resolve().parent / "data"
VOICES_DIR = DATA_DIR / "voices"
CUSTOM_SCOLD_DIR = VOICES_DIR / "scold"
LAOWU_DIR = VOICES_DIR / "laowu"
CATALOG_PATH = DATA_DIR / "catalog.json"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)

# 看板娘基础角色 ID -> 固定 key（兼容原有目录与快捷指令）
SPECIAL_CID_KEYS: Dict[int, str] = {
    1036: "kyoka",  # 镜华
    1060: "kyaru",  # 凯露
}

# 看板娘保留全换装页面 & 专属纯正本家 scold 池
MASCOT_PAGES: Dict[str, Tuple[str, List[str]]] = {
    "kyoka": ("镜华", ["镜华", "镜华（万圣节）", "镜华（夏日）"]),
    "kyaru": ("凯露", ["凯露", "凯露（夏日）", "凯露（新年）", "凯露（公主）", "凯露（超负荷）", "凯露（插班生）"]),
}

# 首批预热的 20 位热门 PCR 角色（通过 priconne.chara 昵称解析，自动合并同类项）
HOT_CHARA_QUERIES: List[str] = [
    "佩可", "可可萝", "雪菲",
    "优衣", "日和", "怜", "美美", "炸弹人",
    "克总", "511", "nnk", "晶",
    "狼", "黑骑", "布丁", "yly", "充电宝", "初音", "真步", "杏奈",
]

# 仅对镜华 & 凯露本人启用：严格匹配骂人/怼人/嫌弃台词（100% 本人原声）
_STRICT_BWIKI_SCOLD_RE = re.compile(
    r"(?:"
    r"变[～~]?态"
    r"|快忘掉，笨蛋"
    r"|宰、宰了你"
    r"|别随便.*跟我搭话"
    r"|赶紧给我忘掉"
    r"|不要摸我的头"
    r"|一直在摸我的头"
    r"|你在看什么啊"
    r"|不听话的人就要这样对付"
    r"|没有底线的烂好人"
    r"|顔すんな"
    r"|脸太近了啦"
    r")",
    re.IGNORECASE,
)

_MP3_RE = re.compile(r"(https?://patchwiki\.biligame\.com/images/pcr/[^\s\"'<>]+?\.mp3)", re.IGNORECASE)
_BOND_STAT_RE = re.compile(r"^羁绊\s*\d+\s*\|")
_PAREN_RE = re.compile(r"[（(].*?[）)]")
_ZH_NAME_RE = re.compile(r"^[\u4e00-\u9fff]{1,10}$")

_SHORT_BATTLE_LABELS = {
    "普攻",
    "受击",
    "阵亡",
    "胜利",
    "失败",
    "战斗开始",
    "applaud",
    "thanks",
    "第1/2/3波战斗",
    "才能开花",
}

MAX_DIALOG_TEXT_LEN = 60
MAX_AUDIO_BYTES = 135 * 1024  # ~135 KB (~10s)
MIN_AUDIO_BYTES = 1024

_CATALOG_LOCK = asyncio.Lock()
_CHARA_FETCH_LOCKS: Dict[str, asyncio.Lock] = {}
_NOT_FOUND_CACHE: Dict[str, float] = {}
_NOT_FOUND_TTL = 6 * 3600

# 懒初始化的基础角色归并索引
_BASE_NAME_TO_CID: Optional[Dict[str, int]] = None


def _get_base_name_index() -> Dict[str, int]:
    global _BASE_NAME_TO_CID
    if _BASE_NAME_TO_CID is not None:
        return _BASE_NAME_TO_CID

    from hoshino.modules.priconne import _pcr_data

    idx: Dict[str, int] = {}
    # 第一遍：优先记录无括号的原版角色（1000 < cid < 1900）
    for cid, names in sorted(_pcr_data.CHARA_NAME.items()):
        if not names or cid <= 1000:
            continue
        first = str(names[0]).strip()
        if not _PAREN_RE.search(first) and first not in idx:
            idx[first] = cid
    # 第二遍：补充仅有换装/特殊形态的角色
    for cid, names in sorted(_pcr_data.CHARA_NAME.items()):
        if not names or cid <= 1000:
            continue
        base = _PAREN_RE.sub("", str(names[0])).strip()
        if base and base not in idx:
            idx[base] = cid

    _BASE_NAME_TO_CID = idx
    return idx


def resolve_character(query: str, min_score: int = 61) -> Optional[Dict[str, Any]]:
    """Resolve user query via priconne.chara roster and merge variants into base character.

    Uses exact lookup first, then whole-string fuzz.ratio (avoiding WRatio partial-substring
    false positives like 'qwertyuiop' -> 'yui' scoring 90).
    Returns dict with keys: base_cid, chara_key, display_name, aliases, matched_name, score.
    Returns None if confidence < min_score (default > 60%).
    """
    from fuzzywuzzy import fuzz, process
    from hoshino import util
    from hoshino.modules.priconne import _pcr_data, chara

    q = (query or "").strip()
    if not q or len(q) > 24:
        return None

    cid = chara.name2id(q)
    if cid != chara.UNKNOWN:
        matched_name = q
        score = 100
    else:
        norm_q = util.normalize_str(q)
        best = process.extractOne(norm_q, chara.roster._roster.keys(), scorer=fuzz.ratio)
        if not best:
            return None
        matched_name, score = best
        if int(score) < min_score:
            return None
        cid = chara.roster._roster[matched_name]
        if cid == chara.UNKNOWN:
            return None

    names = _pcr_data.CHARA_NAME.get(cid) or []
    if not names:
        return None

    base_name = _PAREN_RE.sub("", str(names[0])).strip() or str(names[0]).strip()
    base_idx = _get_base_name_index()
    base_cid = base_idx.get(base_name, cid)
    base_names = _pcr_data.CHARA_NAME.get(base_cid) or names

    chara_key = SPECIAL_CID_KEYS.get(base_cid, f"c{base_cid}")
    display_name = _PAREN_RE.sub("", str(base_names[0])).strip() or base_name

    # 收集该基础角色可用的中文候选名（用于 BWIKI 页面查找）
    aliases: List[str] = []
    for n in [display_name] + list(base_names) + list(names):
        cand = _PAREN_RE.sub("", str(n)).strip()
        if cand and _ZH_NAME_RE.match(cand) and cand not in aliases:
            aliases.append(cand)

    return {
        "base_cid": base_cid,
        "chara_key": chara_key,
        "display_name": display_name,
        "aliases": aliases[:10],
        "matched_name": matched_name,
        "score": int(score),
    }


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _parse_bwiki_voices(
    html_text: str,
    chara_key: str,
    display_name: str,
    page_name: str,
    allow_scold: bool = False,
) -> List[Dict[str, Any]]:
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
        is_scold = bool(allow_scold and _STRICT_BWIKI_SCOLD_RE.search(joined))

        if is_short_battle:
            continue
        if not is_scold and len(joined) > MAX_DIALOG_TEXT_LEN:
            continue

        tags = ["normal", "daily"]
        if is_scold:
            tags.append("scold")

        vid = hashlib.md5(url.encode("utf-8")).hexdigest()[:12]
        entries.append(
            {
                "id": f"{chara_key}_{vid}",
                "chara": chara_key,
                "chara_name": display_name,
                "variant": page_name,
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
    enforce_size_limit: bool = True,
) -> Optional[Dict[str, Any]]:
    target = VOICES_DIR / entry["file"]
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file() and target.stat().st_size >= MIN_AUDIO_BYTES:
        return entry

    async with sem:
        try:
            resp = await client.get(entry["url"])
            size = len(resp.content)
            if resp.status_code != 200 or size < MIN_AUDIO_BYTES:
                return None
            if enforce_size_limit and "scold" not in (entry.get("tags") or []) and size > MAX_AUDIO_BYTES:
                return None
            target.write_bytes(resp.content)
            return entry
        except Exception as exc:
            logger.debug("Failed to download voice %s: %s", entry["url"], exc)
            return None


async def _discover_bwiki_pages(
    client: httpx.AsyncClient,
    aliases: List[str],
    max_pages: int = 2,
) -> Tuple[Optional[str], List[Tuple[str, str]]]:
    """Find BWIKI page(s) with MP3 voices for a character.

    Returns (canonical_bwiki_name, [(page_name, html_text), ...]).
    """
    primary_name: Optional[str] = None
    pages_html: List[Tuple[str, str]] = []

    # 1. 先按候选中文名直接探测原版页面
    for cand in aliases:
        url = f"https://wiki.biligame.com/pcr/{quote(cand)}"
        try:
            resp = await client.get(url)
            if resp.status_code == 200 and "此页面目前没有内容" not in resp.text and _MP3_RE.search(resp.text):
                primary_name = cand
                pages_html.append((cand, resp.text))
                break
        except Exception:
            continue

    # 2. 若未命中，再走 BWIKI opensearch 兜底查找
    if not primary_name and aliases:
        try:
            os_resp = await client.get(
                f"https://wiki.biligame.com/pcr/api.php?action=opensearch&search={quote(aliases[0])}&limit=8&format=json"
            )
            if os_resp.status_code == 200:
                titles = os_resp.json()[1]
                for t in titles:
                    if "点评" in t or "攻略" in t:
                        continue
                    r = await client.get(f"https://wiki.biligame.com/pcr/{quote(t)}")
                    if r.status_code == 200 and _MP3_RE.search(r.text):
                        primary_name = _PAREN_RE.sub("", t).strip() or t
                        pages_html.append((t, r.text))
                        break
        except Exception:
            pass

    if not primary_name:
        return None, []

    # 3. 若需要补充换装页（合并同类项），通过 opensearch 最多再拉 1 个换装页
    if len(pages_html) < max_pages:
        try:
            os_resp = await client.get(
                f"https://wiki.biligame.com/pcr/api.php?action=opensearch&search={quote(primary_name)}&limit=10&format=json"
            )
            if os_resp.status_code == 200:
                existing = {p for p, _ in pages_html}
                for t in os_resp.json()[1]:
                    if len(pages_html) >= max_pages:
                        break
                    if t in existing or "点评" in t or "攻略" in t:
                        continue
                    if not t.startswith(primary_name):
                        continue
                    r = await client.get(f"https://wiki.biligame.com/pcr/{quote(t)}")
                    if r.status_code == 200 and _MP3_RE.search(r.text):
                        pages_html.append((t, r.text))
                        existing.add(t)
        except Exception:
            pass

    return primary_name, pages_html


def _save_catalog_unlocked(voices: List[Dict[str, Any]]) -> None:
    CATALOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = CATALOG_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"voices": voices}, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(CATALOG_PATH)


async def _merge_into_catalog(chara_key: str, new_items: List[Dict[str, Any]]) -> None:
    async with _CATALOG_LOCK:
        existing = []
        if CATALOG_PATH.is_file():
            try:
                existing = json.loads(CATALOG_PATH.read_text(encoding="utf-8")).get("voices") or []
            except Exception:
                existing = []
        kept = [v for v in existing if v.get("chara") != chara_key]
        kept.extend(new_items)
        _save_catalog_unlocked(kept)


async def fetch_character_voices(
    chara_key: str,
    display_name: str,
    aliases: List[str],
    max_clips: int = 20,
    explicit_pages: Optional[List[str]] = None,
    allow_scold: bool = False,
) -> List[Dict[str, Any]]:
    """Fetch and cache voices for a single character from BWIKI, merging into catalog.json."""
    now = time.time()
    if chara_key in _NOT_FOUND_CACHE and now - _NOT_FOUND_CACHE[chara_key] < _NOT_FOUND_TTL:
        return []

    lock = _CHARA_FETCH_LOCKS.setdefault(chara_key, asyncio.Lock())
    async with lock:
        # Double-check if another coroutine already fetched it
        if not explicit_pages:
            cached = [v for v in load_catalog() if v.get("chara") == chara_key]
            if cached:
                return cached

        VOICES_DIR.mkdir(parents=True, exist_ok=True)
        headers = {"User-Agent": USER_AGENT, "Referer": "https://wiki.biligame.com/"}
        sem = asyncio.Semaphore(6)

        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, headers=headers) as client:
            pages_html: List[Tuple[str, str]] = []
            canonical_name = display_name

            if explicit_pages:
                for page_name in explicit_pages:
                    try:
                        resp = await client.get(f"https://wiki.biligame.com/pcr/{quote(page_name)}")
                        if resp.status_code == 200 and _MP3_RE.search(resp.text):
                            pages_html.append((page_name, resp.text))
                    except Exception as exc:
                        logger.warning("Failed to fetch BWIKI page %s: %s", page_name, exc)
            else:
                bwiki_name, pages_html = await _discover_bwiki_pages(client, aliases, max_pages=2)
                if bwiki_name:
                    canonical_name = bwiki_name

            if not pages_html:
                _NOT_FOUND_CACHE[chara_key] = time.time()
                return []

            combined: List[Dict[str, Any]] = []
            seen_ids = set()
            seen_texts = set()
            for page_name, html_text in pages_html:
                for item in _parse_bwiki_voices(
                    html_text,
                    chara_key=chara_key,
                    display_name=canonical_name,
                    page_name=page_name,
                    allow_scold=allow_scold,
                ):
                    norm_txt = re.sub(r"\s+", "", item["text"])
                    if item["id"] in seen_ids or norm_txt in seen_texts:
                        continue
                    seen_ids.add(item["id"])
                    seen_texts.add(norm_txt)
                    combined.append(item)

            scold_items = [e for e in combined if "scold" in e["tags"]]
            daily_items = [e for e in combined if "scold" not in e["tags"]]
            # 多取几个候选防止个别超体积被跳过后不足 max_clips
            candidate_daily = daily_items[: max(0, max_clips - len(scold_items) + 6)]

            results = await asyncio.gather(
                *(
                    _download_one(client, sem, e, enforce_size_limit=not allow_scold)
                    for e in (scold_items + candidate_daily)
                )
            )
            saved_all = [r for r in results if r is not None]
            saved_scold = [r for r in saved_all if "scold" in (r.get("tags") or [])]
            saved_daily = [r for r in saved_all if "scold" not in (r.get("tags") or [])]
            saved = saved_scold + saved_daily[: max(0, max_clips - len(saved_scold))]

        if not saved:
            _NOT_FOUND_CACHE[chara_key] = time.time()
            return []

        await _merge_into_catalog(chara_key, saved)
        return saved


async def refresh_voice_catalog(include_hot: bool = True) -> Dict[str, int]:
    """Sync mascot voices (Kyoka & Kyaru) and optionally pre-warm 20 hot PCR characters."""
    VOICES_DIR.mkdir(parents=True, exist_ok=True)
    CUSTOM_SCOLD_DIR.mkdir(parents=True, exist_ok=True)
    _NOT_FOUND_CACHE.clear()

    counts: Dict[str, int] = {"kyoka": 0, "kyaru": 0, "scold": 0, "hot_charas": 0, "hot_clips": 0}

    # 1. 看板娘（镜华 & 凯露，保留全换装 + 本家骂我池）
    for key, (dname, pages) in MASCOT_PAGES.items():
        saved = await fetch_character_voices(
            chara_key=key,
            display_name=dname,
            aliases=[dname],
            max_clips=45,
            explicit_pages=pages,
            allow_scold=True,
        )
        counts[key] = len(saved)
        counts["scold"] += sum(1 for r in saved if "scold" in (r.get("tags") or []))

    # 2. 首批热门角色（每角色 20 条精炼对白，不含 scold 标签）
    if include_hot:
        for q in HOT_CHARA_QUERIES:
            info = resolve_character(q, min_score=61)
            if not info or info["chara_key"] in MASCOT_PAGES:
                continue
            saved = await fetch_character_voices(
                chara_key=info["chara_key"],
                display_name=info["display_name"],
                aliases=info["aliases"],
                max_clips=20,
                allow_scold=False,
            )
            if saved:
                counts["hot_charas"] += 1
                counts["hot_clips"] += len(saved)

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
            if p.is_file() and p.suffix.lower() in (".mp3", ".ogg", ".wav", ".amr") and p.stat().st_size >= MIN_AUDIO_BYTES:
                rel = f"scold/{p.name}"
                if rel not in known_files:
                    voices.append(
                        {
                            "id": f"custom_{p.stem}",
                            "chara": "scold",
                            "chara_name": "自定义",
                            "text": p.stem,
                            "tags": ["scold"],
                            "file": rel,
                        }
                    )
                    known_files.add(rel)
    return voices


def load_laowu_voices() -> List[Dict[str, Any]]:
    """Auto-discover 老吴 cat meme audio clips from data/voices/laowu/ (isolated from PCR pool)."""
    items: List[Dict[str, Any]] = []
    if not LAOWU_DIR.is_dir():
        return items
    for p in sorted(LAOWU_DIR.iterdir()):
        if p.is_file() and p.suffix.lower() in (".mp3", ".ogg", ".wav", ".amr") and p.stat().st_size >= MIN_AUDIO_BYTES:
            items.append(
                {
                    "id": f"laowu_{p.stem}",
                    "chara": "laowu",
                    "chara_name": "老吴",
                    "text": p.stem,
                    "tags": ["laowu"],
                    "file": f"laowu/{p.name}",
                }
            )
    return items
