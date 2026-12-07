# -*- coding: utf-8 -*-
"""Configuration and secret loading for picsearch."""
from __future__ import annotations

import inspect
import json
import logging
import os
from pathlib import Path
from typing import Any, Dict, Optional

import httpx

logger = logging.getLogger("hoshino.modules.picsearch")

MODULE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = MODULE_DIR / "templates"
LOCAL_SECRETS_PATH = MODULE_DIR / "secrets.json"
DAILYSUM_SECRETS_PATH = MODULE_DIR.parent / "dailySum" / "secrets.json"

# Local Mihomo proxy for overseas search engines (SauceNAO, Ascii2D, Trace.moe, Yandex)
PROXY_URL = "http://127.0.0.1:7891"

# Timeouts (seconds)
IMAGE_DOWNLOAD_TIMEOUT = 15.0
ENGINE_TIMEOUT = 14.0
THUMB_TIMEOUT = 4.0
LLM_TIMEOUT = 12.0

# Anti-spam per-user cooldown per group (seconds)
COOLDOWN_SECONDS = 8.0

# Max downloaded image bytes (20 MB)
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_THUMB_BYTES = 5 * 1024 * 1024

# DeepSeek API configuration
DEEPSEEK_API_URL = "https://api.deepseek.com/chat/completions"
DEEPSEEK_MODEL = "deepseek-chat"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)

_HTTPX_USES_SINGULAR_PROXY: Optional[bool] = None


def _load_json_file(path: Path) -> Dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        with path.open("r", encoding="utf-8") as fp:
            data = json.load(fp)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        logger.warning("Failed to load secrets file %s: %s", path, exc)
        return {}


def get_saucenao_api_key() -> Optional[str]:
    """Read optional SauceNAO API key from local secrets.json or env."""
    local_data = _load_json_file(LOCAL_SECRETS_PATH)
    for key_name in ("saucenao_api_key", "SAUCENAO_API_KEY"):
        val = local_data.get(key_name)
        if isinstance(val, str) and val.strip():
            return val.strip()
    env_val = os.environ.get("SAUCENAO_API_KEY", "").strip()
    return env_val or None


def get_deepseek_api_key() -> Optional[str]:
    """Read optional DeepSeek API key from local secrets, dailySum secrets, or env."""
    key_candidates = ("deepseek_api_key", "api_key", "DEEPSEEK_API_KEY")
    for path in (LOCAL_SECRETS_PATH, DAILYSUM_SECRETS_PATH):
        data = _load_json_file(path)
        for key_name in key_candidates:
            val = data.get(key_name)
            if isinstance(val, str) and val.strip():
                return val.strip()
    env_val = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    return env_val or None


def get_httpx_proxy_kwargs(use_proxy: bool) -> Dict[str, Any]:
    """Return version-compatible proxy kwargs for httpx.AsyncClient."""
    global _HTTPX_USES_SINGULAR_PROXY
    if not use_proxy or not PROXY_URL:
        return {}
    if _HTTPX_USES_SINGULAR_PROXY is None:
        try:
            params = inspect.signature(httpx.AsyncClient.__init__).parameters
            _HTTPX_USES_SINGULAR_PROXY = "proxy" in params
        except Exception:
            _HTTPX_USES_SINGULAR_PROXY = True
    if _HTTPX_USES_SINGULAR_PROXY:
        return {"proxy": PROXY_URL}
    return {"proxies": PROXY_URL}


def build_async_client(
    *,
    use_proxy: bool = False,
    timeout: float = ENGINE_TIMEOUT,
    headers: Optional[Dict[str, str]] = None,
    follow_redirects: bool = True,
) -> httpx.AsyncClient:
    """Create a configured httpx.AsyncClient with consistent headers and proxy support."""
    merged_headers = {"User-Agent": USER_AGENT}
    if headers:
        merged_headers.update(headers)
    kwargs: Dict[str, Any] = {
        "timeout": httpx.Timeout(timeout),
        "headers": merged_headers,
        "follow_redirects": follow_redirects,
    }
    kwargs.update(get_httpx_proxy_kwargs(use_proxy))
    return httpx.AsyncClient(**kwargs)
