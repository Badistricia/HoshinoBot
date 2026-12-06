# -*- coding: utf-8 -*-
"""Shared Playwright Chrome singleton with idle auto-reclaim."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from typing import Optional

try:
    from playwright.async_api import Browser, Playwright, async_playwright
    PLAYWRIGHT_AVAILABLE = True
except ImportError:
    Browser = object  # type: ignore[misc,assignment]
    Playwright = object  # type: ignore[misc,assignment]
    async_playwright = None
    PLAYWRIGHT_AVAILABLE = False

logger = logging.getLogger("hoshino.util.browser")

DEFAULT_CHROME_PATH = "/usr/bin/google-chrome"
LAUNCH_ARGS = [
    "--no-sandbox",
    "--disable-dev-shm-usage",
    "--disable-gpu",
    "--disable-setuid-sandbox",
]

REAP_CHECK_INTERVAL_SEC = 60.0
IDLE_TIMEOUT_SEC = 900.0

_playwright_instance: Optional[Playwright] = None
_browser_instance: Optional[Browser] = None
_browser_loop: Optional[asyncio.AbstractEventLoop] = None
_browser_lock: Optional[asyncio.Lock] = None
_browser_lock_loop: Optional[asyncio.AbstractEventLoop] = None
_reaper_task: Optional[asyncio.Task] = None

_active_contexts: int = 0
_last_used: float = 0.0

__all__ = [
    "PLAYWRIGHT_AVAILABLE",
    "get_browser",
    "new_context",
    "close_browser",
]


def _get_lock() -> asyncio.Lock:
    global _browser_lock, _browser_lock_loop, _browser_instance, _playwright_instance
    global _browser_loop, _reaper_task, _active_contexts, _last_used
    loop = asyncio.get_running_loop()
    if _browser_lock is None or _browser_lock_loop is not loop:
        _browser_lock = asyncio.Lock()
        _browser_lock_loop = loop
        _browser_instance = None
        _playwright_instance = None
        _browser_loop = None
        _active_contexts = 0
        _last_used = 0.0
        if _reaper_task is not None and not _reaper_task.done():
            _reaper_task.cancel()
        _reaper_task = None
    return _browser_lock


async def _close_browser_unlocked() -> None:
    global _playwright_instance, _browser_instance, _browser_loop
    global _reaper_task, _active_contexts, _last_used
    browser = _browser_instance
    pw = _playwright_instance
    reaper = _reaper_task
    _browser_instance = None
    _playwright_instance = None
    _browser_loop = None
    _reaper_task = None
    _active_contexts = 0
    _last_used = 0.0

    try:
        current = asyncio.current_task()
    except RuntimeError:
        current = None
    if reaper is not None and reaper is not current and not reaper.done():
        reaper.cancel()

    if browser is not None:
        try:
            await browser.close()
        except Exception:
            pass
    if pw is not None:
        try:
            await pw.stop()
        except Exception:
            pass


async def _idle_reaper() -> None:
    try:
        while True:
            await asyncio.sleep(REAP_CHECK_INTERVAL_SEC)
            lock = _get_lock()
            async with lock:
                if _browser_instance is None:
                    return
                if not _browser_instance.is_connected():
                    await _close_browser_unlocked()
                    return
                if (
                    _active_contexts <= 0
                    and _last_used > 0.0
                    and (time.monotonic() - _last_used) >= IDLE_TIMEOUT_SEC
                ):
                    logger.info(
                        "Shared Chrome idle for >=%ds with 0 active contexts; reclaiming.",
                        int(IDLE_TIMEOUT_SEC),
                    )
                    await _close_browser_unlocked()
                    return
    except asyncio.CancelledError:
        return
    except Exception as exc:
        logger.warning("Shared browser idle reaper exited with error: %s", exc)


def _ensure_reaper_unlocked() -> None:
    global _reaper_task
    if _reaper_task is None or _reaper_task.done():
        _reaper_task = asyncio.create_task(_idle_reaper())


async def get_browser() -> Browser:
    """Return the shared headless Chrome instance, launching or relaunching if needed."""
    global _playwright_instance, _browser_instance, _browser_loop, _last_used
    if not PLAYWRIGHT_AVAILABLE or async_playwright is None:
        raise RuntimeError("Playwright is not installed")

    loop = asyncio.get_running_loop()
    async with _get_lock():
        if (
            _browser_instance is not None
            and _browser_loop is loop
            and _browser_instance.is_connected()
        ):
            _last_used = time.monotonic()
            _ensure_reaper_unlocked()
            return _browser_instance

        await _close_browser_unlocked()

        pw = await async_playwright().start()
        launch_options = {
            "headless": True,
            "args": list(LAUNCH_ARGS),
        }
        if os.path.exists(DEFAULT_CHROME_PATH):
            launch_options["executable_path"] = DEFAULT_CHROME_PATH

        try:
            browser = await pw.chromium.launch(**launch_options)
        except Exception:
            if "executable_path" in launch_options:
                launch_options.pop("executable_path", None)
                try:
                    browser = await pw.chromium.launch(**launch_options)
                except Exception:
                    await pw.stop()
                    raise
            else:
                await pw.stop()
                raise

        _playwright_instance = pw
        _browser_instance = browser
        _browser_loop = loop
        _last_used = time.monotonic()
        _ensure_reaper_unlocked()
        return _browser_instance


@asynccontextmanager
async def new_context(**kwargs):
    """Acquire an isolated Playwright BrowserContext from the shared singleton."""
    global _active_contexts, _last_used
    if not PLAYWRIGHT_AVAILABLE:
        raise RuntimeError("Playwright is not installed")

    context = None
    last_exc: Optional[Exception] = None
    for attempt in range(2):
        browser = await get_browser()
        try:
            context = await browser.new_context(**kwargs)
            break
        except Exception as exc:
            last_exc = exc
            logger.warning("browser.new_context failed (attempt %d): %s", attempt + 1, exc)
            await close_browser()

    if context is None:
        raise last_exc or RuntimeError("Failed to create Playwright BrowserContext")

    _active_contexts += 1
    _last_used = time.monotonic()
    try:
        yield context
    finally:
        try:
            await context.close()
        except Exception:
            pass
        _active_contexts = max(0, _active_contexts - 1)
        _last_used = time.monotonic()


async def close_browser() -> None:
    """Explicitly close the shared Chrome and Playwright instances."""
    if _browser_lock is None:
        return
    try:
        lock = _get_lock()
    except RuntimeError:
        return
    async with lock:
        await _close_browser_unlocked()