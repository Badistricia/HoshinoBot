# -*- coding: utf-8 -*-
"""Multi-engine reverse image search implementations."""
from __future__ import annotations

import asyncio
import html
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from ._config import (
    ENGINE_TIMEOUT,
    USER_AGENT,
    build_async_client,
    get_saucenao_api_key,
)
from ._image_utils import fetch_thumbnail_b64

logger = logging.getLogger("hoshino.modules.picsearch.engines")

_ENGINE_PRIORITY = {
    "Trace.moe": 100,
    "SauceNAO": 90,
    "IQDB": 80,
    "Yandex": 75,
    "Ascii2D": 70,
    "百度识图": 65,
}


@dataclass
class SearchHit:
    engine: str
    title: str
    url: str
    similarity: Optional[float] = None
    author: str = ""
    site: str = ""
    thumbnail_b64: str = ""
    extra: Dict[str, Any] = field(default_factory=dict)
    thumbnail_url: str = ""


@dataclass
class EngineStatus:
    name: str
    ok: bool
    count: int = 0
    error: str = ""


@dataclass
class EngineResult:
    status: EngineStatus
    hits: List[SearchHit] = field(default_factory=list)
    tags: List[str] = field(default_factory=list)


def _extract_domain(url: str) -> str:
    if not url:
        return ""
    try:
        host = urlparse(url).netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        return host
    except Exception:
        return ""


def _clean_text(text: Any, max_len: int = 160) -> str:
    if text is None:
        return ""
    s = re.sub(r"\s+", " ", html.unescape(str(text))).strip()
    if len(s) > max_len:
        return s[: max_len - 1].rstrip() + "…"
    return s


def _format_timestamp(seconds: Any) -> str:
    try:
        total = max(0, int(round(float(seconds))))
    except (TypeError, ValueError):
        return "00:00"
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def _make_soup(markup: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(markup, "lxml")
    except Exception:
        return BeautifulSoup(markup, "html.parser")


def _normalize_url_key(url: str) -> str:
    if not url:
        return ""
    try:
        p = urlparse(url)
        host = p.netloc.lower().removeprefix("www.")
        path = p.path.rstrip("/")
        return f"{host}{path}"
    except Exception:
        return url.strip().lower()


def _is_cf_blocked(status_code: int, body: str) -> bool:
    if status_code in (403, 429, 503):
        lower = body[:4000].lower()
        if any(
            marker in lower
            for marker in (
                "just a moment",
                "cf-browser-verification",
                "cloudflare",
                "challenge-platform",
                "attention required",
            )
        ):
            return True
        if status_code == 403:
            return True
    return False


# ---------------------------------------------------------------------------
# 1. SauceNAO (JSON API when api_key is set, HTML web search otherwise)
# ---------------------------------------------------------------------------
def _parse_saucenao_html(html_text: str) -> List[SearchHit]:
    soup = _make_soup(html_text)
    hits: List[SearchHit] = []
    for res in soup.select("div.result"):
        if "result-hidden" in (res.get("class") or []):
            continue
        sim_el = res.select_one(".resultsimilarityinfo")
        if not sim_el:
            continue
        sim_m = re.search(r"(\d+(?:\.\d+)?)\s*%", sim_el.get_text(" ", strip=True))
        if not sim_m:
            continue
        sim = float(sim_m.group(1))
        if sim < 45.0:
            continue

        title_el = res.select_one(".resulttitle")
        title = _clean_text(title_el.get_text(" ", strip=True) if title_el else "")

        col = res.select_one(".resultcontentcolumn")
        url = ""
        author = ""
        if col:
            for a in col.select("a[href]"):
                href = str(a.get("href") or "").strip()
                if href.startswith(("http://", "https://")) and "saucenao.com" not in href:
                    if not url:
                        url = href
            col_text = col.get_text("\n", strip=True)
            for pat in (
                r"(?:Member|Creator|Author|Artist|Twitter)\s*[:：]\s*([^\n]+)",
            ):
                m_auth = re.search(pat, col_text, re.IGNORECASE)
                if m_auth:
                    author = _clean_text(m_auth.group(1), 80)
                    break

        img_el = res.select_one(".resultimage img")
        thumb_url = ""
        if img_el:
            src = str(img_el.get("data-src2") or img_el.get("data-src") or img_el.get("src") or "").strip()
            if src.startswith("//"):
                src = "https:" + src
            elif src.startswith("/"):
                src = urljoin("https://saucenao.com", src)
            if src.startswith(("http://", "https://")) and "static/banner" not in src:
                thumb_url = src

        site = _extract_domain(url) or "saucenao.com"
        hits.append(
            SearchHit(
                engine="SauceNAO",
                title=title or "SauceNAO 命中结果",
                url=url,
                similarity=round(sim, 1),
                author=author,
                site=site,
                thumbnail_url=thumb_url,
            )
        )
        if len(hits) >= 6:
            break
    return hits


async def _search_saucenao_impl(jpeg_bytes: bytes) -> EngineResult:
    api_key = get_saucenao_api_key()
    async with build_async_client(use_proxy=True, timeout=ENGINE_TIMEOUT) as client:
        if not api_key:
            # Free web HTML mode (no API key needed)
            resp = await client.post(
                "https://saucenao.com/search.php",
                data={"db": "999"},
                files={"file": ("image.jpg", jpeg_bytes, "image/jpeg")},
            )
            if resp.status_code == 429:
                return EngineResult(EngineStatus("SauceNAO", False, 0, "rate_limited"))
            if _is_cf_blocked(resp.status_code, resp.text):
                return EngineResult(EngineStatus("SauceNAO", False, 0, "blocked"))
            resp.raise_for_status()
            hits = _parse_saucenao_html(resp.text)
            return EngineResult(EngineStatus("SauceNAO", True, len(hits)), hits=hits)

        params: Dict[str, Any] = {
            "output_type": 2,
            "db": 999,
            "numres": 6,
            "api_key": api_key,
        }
        resp = await client.post(
            "https://saucenao.com/search.php",
            params=params,
            files={"file": ("image.jpg", jpeg_bytes, "image/jpeg")},
        )
        if resp.status_code == 429:
            return EngineResult(EngineStatus("SauceNAO", False, 0, "rate_limited"))
        if resp.status_code == 403:
            return EngineResult(EngineStatus("SauceNAO", False, 0, "blocked"))
        resp.raise_for_status()
        payload = resp.json()

    header_info = payload.get("header") or {}
    if isinstance(header_info, dict) and header_info.get("status", 0) < 0:
        err_msg = _clean_text(header_info.get("message") or "api_error", 60)
        return EngineResult(EngineStatus("SauceNAO", False, 0, err_msg))

    raw_results = payload.get("results") or []
    hits: List[SearchHit] = []
    for item in raw_results:
        hdr = item.get("header") or {}
        data = item.get("data") or {}
        try:
            sim = float(hdr.get("similarity", 0))
        except (TypeError, ValueError):
            sim = 0.0
        if sim < 45.0:
            continue

        ext_urls = data.get("ext_urls") or []
        url = ""
        if isinstance(ext_urls, list) and ext_urls:
            url = str(ext_urls[0]).strip()
        elif data.get("pixiv_id"):
            url = f"https://www.pixiv.net/artworks/{data['pixiv_id']}"
        elif data.get("danbooru_id"):
            url = f"https://danbooru.donmai.us/posts/{data['danbooru_id']}"
        elif data.get("tweet_id"):
            handle = data.get("twitter_user_handle") or "i"
            url = f"https://x.com/{handle}/status/{data['tweet_id']}"

        title = _clean_text(
            data.get("title")
            or data.get("eng_name")
            or data.get("jp_name")
            or data.get("material")
            or data.get("source")
            or hdr.get("index_name")
            or "SauceNAO 命中结果"
        )

        author_val = (
            data.get("member_name")
            or data.get("author_name")
            or data.get("creator")
            or data.get("twitter_user_handle")
            or data.get("pawoo_user_display_name")
            or ""
        )
        if isinstance(author_val, list):
            author_val = ", ".join(str(x) for x in author_val if x)
        author = _clean_text(author_val, 80)

        site = _extract_domain(url) or _clean_text(hdr.get("index_name", "saucenao.com"), 40)
        thumb_url = str(hdr.get("thumbnail") or "").strip()

        hits.append(
            SearchHit(
                engine="SauceNAO",
                title=title,
                url=url,
                similarity=round(sim, 1),
                author=author,
                site=site,
                thumbnail_url=thumb_url,
                extra={"index_name": str(hdr.get("index_name") or "")},
            )
        )

    return EngineResult(EngineStatus("SauceNAO", True, len(hits)), hits=hits)


# ---------------------------------------------------------------------------
# 2. IQDB (Anime/Illustration multi-booru search)
# ---------------------------------------------------------------------------
async def _search_iqdb_impl(jpeg_bytes: bytes) -> EngineResult:
    async with build_async_client(
        use_proxy=True,
        timeout=ENGINE_TIMEOUT,
        follow_redirects=True,
    ) as client:
        resp = await client.post(
            "https://iqdb.org/",
            files={"file": ("image.jpg", jpeg_bytes, "image/jpeg")},
        )
        if _is_cf_blocked(resp.status_code, resp.text):
            return EngineResult(EngineStatus("IQDB", False, 0, "blocked"))
        if resp.status_code >= 400:
            return EngineResult(EngineStatus("IQDB", False, 0, f"http_{resp.status_code}"))
        html_text = resp.text

    soup = _make_soup(html_text)
    hits: List[SearchHit] = []
    for box in soup.select("div#pages > div"):
        header_th = box.select_one("th")
        header_txt = header_th.get_text(" ", strip=True) if header_th else ""
        if "Your image" in header_txt or "No relevant matches" in header_txt:
            continue
        link_el = box.select_one("td.image a[href]") or box.select_one("a[href]")
        if not link_el:
            continue
        url = str(link_el.get("href") or "").strip()
        if url.startswith("//"):
            url = "https:" + url
        if not url.startswith(("http://", "https://")):
            continue

        text_all = box.get_text(" ", strip=True)
        sim_m = re.search(r"(\d+(?:\.\d+)?)\s*%\s*similarity", text_all, re.IGNORECASE)
        sim = float(sim_m.group(1)) if sim_m else None
        if sim is not None and sim < 55.0:
            continue

        img_el = box.select_one("td.image img")
        thumb_url = ""
        title = ""
        if img_el:
            src = str(img_el.get("src") or "").strip()
            if src:
                thumb_url = urljoin("https://iqdb.org", src)
            alt = str(img_el.get("alt") or img_el.get("title") or "").strip()
            if alt:
                title = _clean_text(alt, 120)

        site = _extract_domain(url) or "iqdb.org"
        if not title:
            title = f"{site} · {header_txt or '相似插画'}"

        hits.append(
            SearchHit(
                engine="IQDB",
                title=title,
                url=url,
                similarity=round(sim, 1) if sim is not None else None,
                site=site,
                thumbnail_url=thumb_url,
            )
        )
        if len(hits) >= 4:
            break

    return EngineResult(EngineStatus("IQDB", True, len(hits)), hits=hits)


# ---------------------------------------------------------------------------
# 2b. Ascii2D (kept for compatibility)
# ---------------------------------------------------------------------------
async def _search_ascii2d_impl(jpeg_bytes: bytes) -> EngineResult:
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": "https://ascii2d.net/",
        "Origin": "https://ascii2d.net",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "ja,zh-CN;q=0.9,en;q=0.8",
    }
    async with build_async_client(
        use_proxy=True,
        timeout=ENGINE_TIMEOUT,
        headers=headers,
        follow_redirects=True,
    ) as client:
        resp = await client.post(
            "https://ascii2d.net/search/file",
            files={"file": ("image.jpg", jpeg_bytes, "image/jpeg")},
        )
        if _is_cf_blocked(resp.status_code, resp.text):
            return EngineResult(EngineStatus("Ascii2D", False, 0, "blocked"))
        if resp.status_code >= 400:
            return EngineResult(EngineStatus("Ascii2D", False, 0, f"http_{resp.status_code}"))
        html_text = resp.text

    soup = _make_soup(html_text)
    boxes = soup.select("div.item-box")
    hits: List[SearchHit] = []

    for box in boxes:
        detail = box.select_one("div.detail-box")
        if detail is None:
            continue
        links = detail.select("h6 a[href]")
        if not links:
            links = detail.select("a[href]")
        if not links:
            continue

        title_link = links[0]
        title = _clean_text(title_link.get_text(" ", strip=True))
        url = str(title_link.get("href") or "").strip()
        if url.startswith("/"):
            url = urljoin("https://ascii2d.net", url)

        author = ""
        if len(links) >= 2:
            author = _clean_text(links[1].get_text(" ", strip=True), 80)

        # Fallback: external detail text for Twitter/other sources
        if not title:
            ext_text = detail.select_one("div.external")
            title = _clean_text(ext_text.get_text(" ", strip=True) if ext_text else "Ascii2D 匹配结果")

        img_tag = box.select_one("div.image-box img")
        thumb_url = ""
        if img_tag:
            src = str(img_tag.get("src") or img_tag.get("data-src") or "").strip()
            if src:
                thumb_url = urljoin("https://ascii2d.net", src)

        hits.append(
            SearchHit(
                engine="Ascii2D",
                title=title or "Ascii2D 特征匹配",
                url=url,
                similarity=None,
                author=author,
                site=_extract_domain(url) or "ascii2d.net",
                thumbnail_url=thumb_url,
            )
        )
        if len(hits) >= 4:
            break

    return EngineResult(EngineStatus("Ascii2D", True, len(hits)), hits=hits)


# ---------------------------------------------------------------------------
# 3. Trace.moe
# ---------------------------------------------------------------------------
async def _search_tracemoe_impl(jpeg_bytes: bytes) -> EngineResult:
    async with build_async_client(use_proxy=True, timeout=ENGINE_TIMEOUT) as client:
        resp = await client.post(
            "https://api.trace.moe/search",
            params={"anilistInfo": ""},
            files={"image": ("image.jpg", jpeg_bytes, "image/jpeg")},
        )
        if resp.status_code == 429:
            return EngineResult(EngineStatus("Trace.moe", False, 0, "rate_limited"))
        resp.raise_for_status()
        payload = resp.json()

    if payload.get("error"):
        return EngineResult(EngineStatus("Trace.moe", False, 0, _clean_text(payload["error"], 60)))

    hits: List[SearchHit] = []
    for item in (payload.get("result") or [])[:5]:
        anilist = item.get("anilist")
        if isinstance(anilist, dict):
            titles = anilist.get("title") or {}
            native_title = _clean_text(titles.get("native") or "")
            romaji_title = _clean_text(titles.get("romaji") or "")
            english_title = _clean_text(titles.get("english") or "")
            anilist_id = anilist.get("id")
            is_adult = bool(anilist.get("isAdult", False))
        else:
            native_title = _clean_text(item.get("filename") or "未知番剧")
            romaji_title = ""
            english_title = ""
            anilist_id = anilist if isinstance(anilist, int) else None
            is_adult = False

        display_title = native_title or english_title or romaji_title or _clean_text(item.get("filename"))
        sim = round(float(item.get("similarity", 0.0)) * 100.0, 1)
        ep = item.get("episode")
        ep_str = f"第 {ep} 话" if ep not in (None, "") else "剧场版/OVA"
        t_from = _format_timestamp(item.get("from"))
        t_to = _format_timestamp(item.get("to"))
        time_range = f"{t_from} - {t_to}" if t_to != t_from else t_from

        url = f"https://anilist.co/anime/{anilist_id}" if anilist_id else "https://trace.moe/"
        thumb_url = str(item.get("image") or "").strip()

        hits.append(
            SearchHit(
                engine="Trace.moe",
                title=display_title,
                url=url,
                similarity=sim,
                author=romaji_title or english_title,
                site="anilist.co",
                thumbnail_url=thumb_url,
                extra={
                    "native": native_title,
                    "romaji": romaji_title,
                    "english": english_title,
                    "episode": ep_str,
                    "time_from": t_from,
                    "time_range": time_range,
                    "is_adult": is_adult,
                },
            )
        )

    return EngineResult(EngineStatus("Trace.moe", True, len(hits)), hits=hits)


# ---------------------------------------------------------------------------
# 4. Yandex Images (.com -> .ru fallback)
# ---------------------------------------------------------------------------
def _walk_yandex_json(obj: Any, sites_out: List[Dict[str, Any]], tags_out: List[str]) -> None:
    """Recursively extract Yandex CBIR sites and tags from embedded data-state JSON."""
    if isinstance(obj, dict):
        # Sites block
        if isinstance(obj.get("sites"), list):
            for s in obj["sites"]:
                if isinstance(s, dict) and s.get("url"):
                    sites_out.append(s)
        # Tags block
        if isinstance(obj.get("tags"), list):
            for t in obj["tags"]:
                if isinstance(t, dict) and t.get("text"):
                    tags_out.append(str(t["text"]))
                elif isinstance(t, str) and t.strip():
                    tags_out.append(t.strip())
        # Direct site item heuristic
        if obj.get("url") and obj.get("domain") and (obj.get("title") or obj.get("description")):
            sites_out.append(obj)
        for v in obj.values():
            if isinstance(v, (dict, list)):
                _walk_yandex_json(v, sites_out, tags_out)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _walk_yandex_json(item, sites_out, tags_out)


def _parse_yandex_html(html_text: str, host: str) -> Tuple[List[SearchHit], List[str]]:
    soup = _make_soup(html_text)
    raw_sites: List[Dict[str, Any]] = []
    raw_tags: List[str] = []

    # 1) Embedded data-state JSON attributes
    for node in soup.find_all(attrs={"data-state": True}):
        state_str = node.get("data-state")
        if not state_str:
            continue
        try:
            state_obj = json.loads(state_str)
            _walk_yandex_json(state_obj, raw_sites, raw_tags)
        except Exception:
            continue

    hits: List[SearchHit] = []
    seen_urls = set()

    for s in raw_sites:
        url = str(s.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        key = _normalize_url_key(url)
        if key in seen_urls:
            continue
        seen_urls.add(key)

        title = _clean_text(s.get("title") or s.get("description") or s.get("domain") or "Yandex 来源")
        domain = _clean_text(s.get("domain") or _extract_domain(url), 60)
        thumb = ""
        thumb_obj = s.get("thumb") or s.get("originalImage") or {}
        if isinstance(thumb_obj, dict):
            thumb = str(thumb_obj.get("url") or "").strip()
        elif isinstance(thumb_obj, str):
            thumb = thumb_obj.strip()
        if thumb.startswith("//"):
            thumb = "https:" + thumb

        hits.append(
            SearchHit(
                engine="Yandex",
                title=title,
                url=url,
                similarity=None,
                author="",
                site=domain or _extract_domain(url),
                thumbnail_url=thumb,
            )
        )
        if len(hits) >= 8:
            break

    # 2) DOM fallback if data-state had no sites
    if not hits:
        for item in soup.select("li.CbirSites-Item, div.CbirSites-Item"):
            link = item.select_one("a.CbirSites-ItemTitle, a.Link[href^='http']")
            if not link:
                continue
            url = str(link.get("href") or "").strip()
            if not url.startswith(("http://", "https://")):
                continue
            key = _normalize_url_key(url)
            if key in seen_urls:
                continue
            seen_urls.add(key)
            title = _clean_text(link.get_text(" ", strip=True))
            domain_el = item.select_one(".CbirSites-ItemDomain")
            domain = _clean_text(domain_el.get_text(" ", strip=True) if domain_el else _extract_domain(url), 60)
            img_el = item.select_one("img")
            thumb = str(img_el.get("src") or "").strip() if img_el else ""
            if thumb.startswith("//"):
                thumb = "https:" + thumb
            hits.append(
                SearchHit(
                    engine="Yandex",
                    title=title or domain or "Yandex 来源",
                    url=url,
                    site=domain or _extract_domain(url),
                    thumbnail_url=thumb,
                )
            )
            if len(hits) >= 8:
                break

    # DOM fallback for tags
    if not raw_tags:
        for tag_el in soup.select(".CbirTags-Tag, .Tags-Item, a.Button2_view_default"):
            t = _clean_text(tag_el.get_text(" ", strip=True), 40)
            if t and len(t) >= 2:
                raw_tags.append(t)

    # Deduplicate tags preserving order
    dedup_tags: List[str] = []
    seen_tags = set()
    for t in raw_tags:
        cleaned = _clean_text(t, 40)
        low = cleaned.lower()
        if cleaned and low not in seen_tags:
            seen_tags.add(low)
            dedup_tags.append(cleaned)
        if len(dedup_tags) >= 12:
            break

    return hits, dedup_tags


async def _try_yandex_host(host: str, jpeg_bytes: bytes) -> Tuple[Optional[EngineResult], str]:
    base = f"https://{host}"
    headers = {
        "User-Agent": USER_AGENT,
        "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
        "Referer": f"{base}/images/",
    }
    async with build_async_client(
        use_proxy=True,
        timeout=ENGINE_TIMEOUT,
        headers=headers,
        follow_redirects=True,
    ) as client:
        # Step 1: Upload image to get CBIR search URL
        upload_resp = await client.post(
            f"{base}/images/search",
            params={
                "rpt": "imageview",
                "format": "json",
                "request": '{"blocks":[{"block":"b-page_type_search-by-image__link"}]}',
            },
            files={"upfile": ("blob", jpeg_bytes, "image/jpeg")},
        )
        if upload_resp.status_code in (403, 429) or "showcaptcha" in str(upload_resp.url).lower():
            return None, "captcha"

        query_suffix = ""
        cbir_id = ""
        orig_img_url = ""
        try:
            data = upload_resp.json()
            blocks = data.get("blocks") or []
            if blocks and isinstance(blocks[0], dict):
                params_obj = blocks[0].get("params") or {}
                query_suffix = str(params_obj.get("url") or "").strip()
                cbir_id = str(params_obj.get("cbirId") or params_obj.get("cbir_id") or "").strip()
                orig_img_url = str(params_obj.get("originalImageUrl") or "").strip()
        except Exception:
            query_suffix = ""

        if not cbir_id and not query_suffix:
            return None, "upload_failed"

        if cbir_id:
            req_params = {
                "rpt": "imageview",
                "cbir_id": cbir_id,
                "cbir_page": "sites",
            }
            if orig_img_url:
                req_params["url"] = orig_img_url
            page_resp = await client.get(f"{base}/images/search", params=req_params)
        else:
            if query_suffix.startswith("http"):
                search_url = query_suffix
            elif query_suffix.startswith("?"):
                search_url = f"{base}/images/search{query_suffix}"
            else:
                search_url = f"{base}/images/search?{query_suffix}"
            page_resp = await client.get(search_url)
        final_url = str(page_resp.url).lower()
        body_head = page_resp.text[:3000].lower()
        if (
            page_resp.status_code in (403, 429)
            or "showcaptcha" in final_url
            or "smartcaptcha" in body_head
            or "captcha" in final_url
        ):
            return None, "captcha"
        page_resp.raise_for_status()

        hits, tags = _parse_yandex_html(page_resp.text, host)
        return EngineResult(EngineStatus("Yandex", True, len(hits)), hits=hits, tags=tags), ""


async def _search_yandex_impl(jpeg_bytes: bytes) -> EngineResult:
    last_err = "failed"
    for host in ("yandex.com", "yandex.ru"):
        try:
            result, err = await _try_yandex_host(host, jpeg_bytes)
            if result is not None:
                return result
            last_err = err or "failed"
        except Exception as exc:
            logger.debug("Yandex host %s failed: %s", host, exc)
            last_err = type(exc).__name__
    return EngineResult(EngineStatus("Yandex", False, 0, last_err))


# ---------------------------------------------------------------------------
# 5. Baidu Graph (Direct connection, NO proxy)
# ---------------------------------------------------------------------------
def _extract_baidu_card_data(html_text: str) -> Optional[Any]:
    """Extract window.cardData JSON array from Baidu Graph result page."""
    marker = "window.cardData"
    idx = html_text.find(marker)
    if idx == -1:
        return None
    eq_idx = html_text.find("=", idx)
    if eq_idx == -1:
        return None
    rest = html_text[eq_idx + 1 :].lstrip()
    if not rest:
        return None
    # Match balanced JSON structure ([...] or {...})
    open_ch = rest[0]
    if open_ch not in "[{":
        return None
    close_ch = "]" if open_ch == "[" else "}"
    depth = 0
    in_str = False
    escape = False
    end_pos = -1
    for i, ch in enumerate(rest):
        if in_str:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_str = False
        else:
            if ch == '"':
                in_str = True
            elif ch == open_ch:
                depth += 1
            elif ch == close_ch:
                depth -= 1
                if depth == 0:
                    end_pos = i + 1
                    break
    if end_pos == -1:
        return None
    try:
        return json.loads(rest[:end_pos])
    except Exception:
        return None


def _walk_baidu_items(obj: Any, hits_out: List[SearchHit], tags_out: List[str], seen: set) -> None:
    if isinstance(obj, dict):
        # Guess words / entity names
        for key in ("guessWord", "word", "entityName", "baikeTitle"):
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                tags_out.append(val.strip())

        # Result item with source URL & title
        url = obj.get("url") or obj.get("fromUrl") or obj.get("fromURL") or obj.get("objUrl") or ""
        title = obj.get("title") or obj.get("titleFrom") or obj.get("text") or obj.get("desc") or ""
        if isinstance(url, str) and url.startswith(("http://", "https://")) and isinstance(title, str) and title.strip():
            # Skip baidu internal static/image proxy URLs when looking for source pages
            domain = _extract_domain(url)
            if domain and not domain.endswith(("bdstatic.com", "baiduimg.com")):
                key = _normalize_url_key(url)
                if key not in seen:
                    seen.add(key)
                    thumb = str(
                        obj.get("image_src")
                        or obj.get("thumbUrl")
                        or obj.get("thumbURL")
                        or obj.get("image")
                        or ""
                    ).strip()
                    hits_out.append(
                        SearchHit(
                            engine="百度识图",
                            title=_clean_text(title),
                            url=url,
                            site=domain,
                            thumbnail_url=thumb if thumb.startswith(("http://", "https://")) else "",
                        )
                    )
        for v in obj.values():
            if isinstance(v, (dict, list)):
                _walk_baidu_items(v, hits_out, tags_out, seen)
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, (dict, list)):
                _walk_baidu_items(item, hits_out, tags_out, seen)


async def _search_baidu_impl(jpeg_bytes: bytes) -> EngineResult:
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": "https://graph.baidu.com/pcpage/index?tpl_from=pc",
        "Origin": "https://graph.baidu.com",
        "Accept": "application/json, text/plain, */*",
    }
    async with build_async_client(
        use_proxy=False,  # Direct connection required for Baidu
        timeout=ENGINE_TIMEOUT,
        headers=headers,
        follow_redirects=True,
    ) as client:
        upload_resp = await client.post(
            "https://graph.baidu.com/upload",
            params={
                "tn": "pc",
                "from": "pc",
                "image_source": "PC_UPLOAD_SEARCH_FILE",
                "range": '{"page_from": "searchIndex"}',
                "extUiData[isLogoShow]": "1",
            },
            files={"image": ("image.jpg", jpeg_bytes, "image/jpeg")},
        )
        upload_resp.raise_for_status()
        payload = upload_resp.json()
        if payload.get("status") not in (0, "0", None):
            msg = _clean_text(payload.get("msg") or "upload_error", 60)
            return EngineResult(EngineStatus("百度识图", False, 0, msg))

        data = payload.get("data") or {}
        result_url = str(data.get("url") or "").strip()
        if not result_url:
            sign = str(data.get("sign") or "").strip()
            if sign:
                result_url = f"https://graph.baidu.com/s?sign={sign}"
        if not result_url:
            return EngineResult(EngineStatus("百度识图", False, 0, "no_result_url"))

        page_resp = await client.get(
            result_url,
            headers={
                "User-Agent": USER_AGENT,
                "Referer": "https://graph.baidu.com/",
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            },
        )
        page_resp.raise_for_status()
        html_text = page_resp.text

    hits: List[SearchHit] = []
    tags: List[str] = []
    seen = set()

    # 1) Parse window.cardData JSON
    card_data = _extract_baidu_card_data(html_text)
    if card_data is not None:
        _walk_baidu_items(card_data, hits, tags, seen)

    # 2) Fallback: parse HTML links if cardData yielded nothing
    if not hits:
        soup = _make_soup(html_text)
        for a in soup.select("a.graph-same-list-item, a[href^='http']"):
            href = str(a.get("href") or "").strip()
            text = _clean_text(a.get_text(" ", strip=True))
            domain = _extract_domain(href)
            if not text or len(text) < 4 or not domain:
                continue
            if any(skip in domain for skip in ("baidu.com", "bdstatic.com", "beian.miit")):
                continue
            key = _normalize_url_key(href)
            if key in seen:
                continue
            seen.add(key)
            hits.append(
                SearchHit(
                    engine="百度识图",
                    title=text,
                    url=href,
                    site=domain,
                )
            )
            if len(hits) >= 8:
                break

    # Deduplicate tags
    dedup_tags: List[str] = []
    seen_tags = set()
    for t in tags:
        c = _clean_text(t, 40)
        if c and c.lower() not in seen_tags:
            seen_tags.add(c.lower())
            dedup_tags.append(c)
        if len(dedup_tags) >= 8:
            break

    return EngineResult(EngineStatus("百度识图", True, len(hits[:8])), hits=hits[:8], tags=dedup_tags)


# ---------------------------------------------------------------------------
# Guarded runner & mode orchestrator
# ---------------------------------------------------------------------------
async def _run_guarded(name: str, coro) -> EngineResult:
    try:
        return await asyncio.wait_for(coro, timeout=ENGINE_TIMEOUT)
    except asyncio.TimeoutError:
        logger.warning("Search engine %s timed out after %ss", name, ENGINE_TIMEOUT)
        return EngineResult(EngineStatus(name, False, 0, "timeout"))
    except Exception as exc:
        logger.warning("Search engine %s failed: %s", name, exc)
        return EngineResult(EngineStatus(name, False, 0, type(exc).__name__))


def _merge_and_rank_hits(mode: str, results: List[EngineResult]) -> List[SearchHit]:
    all_hits: List[SearchHit] = []
    seen = set()
    for res in results:
        for hit in res.hits:
            key = _normalize_url_key(hit.url) if hit.url else f"{hit.engine}:{hit.title}"
            if key in seen:
                continue
            seen.add(key)
            all_hits.append(hit)

    if mode == "anime":
        all_hits.sort(key=lambda h: (h.similarity or 0.0), reverse=True)
        return all_hits

    if mode == "coser":
        # Prefer SauceNAO high-sim hits, then Yandex/Baidu web sources
        def _coser_score(h: SearchHit) -> float:
            base = 0.0
            if h.engine == "SauceNAO":
                base = 100.0 + (h.similarity or 0.0) if (h.similarity or 0.0) >= 75.0 else 40.0
            elif h.engine == "Yandex":
                base = 85.0
            elif h.engine == "百度识图":
                base = 80.0
            # Boost social/coser platforms
            site_low = (h.site or "").lower()
            if any(
                p in site_low
                for p in ("twitter.com", "x.com", "weibo.com", "bilibili.com", "xiaohongshu.com", "instagram.com", "pixiv.net", "patreon.com", "fantia.jp")
            ):
                base += 15.0
            return base

        all_hits.sort(key=_coser_score, reverse=True)
        return all_hits

    # Default pic mode: high-sim SauceNAO first, then Ascii2D, then Yandex
    def _pic_score(h: SearchHit) -> float:
        sim = h.similarity or 0.0
        if h.engine == "SauceNAO":
            return 120.0 + sim if sim >= 65.0 else 50.0 + sim * 0.5
        return float(_ENGINE_PRIORITY.get(h.engine, 50)) + sim * 0.2

    all_hits.sort(key=_pic_score, reverse=True)
    return all_hits


async def _populate_thumbnails(hits: List[SearchHit], limit: int = 6) -> None:
    targets = hits[:limit]
    if not targets:
        return

    async def _fill(hit: SearchHit) -> None:
        if hit.thumbnail_b64 or not hit.thumbnail_url:
            return
        use_proxy = hit.engine != "百度识图"
        referer = "https://ascii2d.net/" if hit.engine == "Ascii2D" else None
        hit.thumbnail_b64 = await fetch_thumbnail_b64(
            hit.thumbnail_url,
            use_proxy=use_proxy,
            referer=referer,
        )

    await asyncio.gather(*(_fill(h) for h in targets), return_exceptions=True)


async def run_search_mode(
    mode: str,
    jpeg_bytes: bytes,
) -> Tuple[List[EngineStatus], List[SearchHit], List[str]]:
    """Run all engines configured for the requested mode concurrently."""
    if mode == "anime":
        tasks = [
            _run_guarded("Trace.moe", _search_tracemoe_impl(jpeg_bytes)),
        ]
    elif mode == "coser":
        tasks = [
            _run_guarded("Yandex", _search_yandex_impl(jpeg_bytes)),
            _run_guarded("SauceNAO", _search_saucenao_impl(jpeg_bytes)),
            _run_guarded("IQDB", _search_iqdb_impl(jpeg_bytes)),
        ]
    else:
        tasks = [
            _run_guarded("SauceNAO", _search_saucenao_impl(jpeg_bytes)),
            _run_guarded("IQDB", _search_iqdb_impl(jpeg_bytes)),
            _run_guarded("Yandex", _search_yandex_impl(jpeg_bytes)),
        ]

    results: List[EngineResult] = await asyncio.gather(*tasks)
    statuses = [r.status for r in results]

    tags: List[str] = []
    seen_tags = set()
    for r in results:
        for t in r.tags:
            low = t.lower()
            if low not in seen_tags:
                seen_tags.add(low)
                tags.append(t)

    merged_hits = _merge_and_rank_hits(mode, results)
    await _populate_thumbnails(merged_hits, limit=6)
    return statuses, merged_hits, tags
