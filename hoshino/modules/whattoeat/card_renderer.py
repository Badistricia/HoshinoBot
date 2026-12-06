# -*- coding: utf-8 -*-
"""
美食推荐卡片渲染器（Jinja2 + Playwright 2x Retina）
- 复用异步单例 Chromium（/usr/bin/google-chrome），带协程锁与异常自动恢复
- 支持单菜推荐卡（560px @ 2x -> 1120px）与多选盲盒卡（680px @ 2x -> 1360px）
"""

import asyncio
import base64
import io
import os
import random
from datetime import datetime
from typing import List, Optional, Sequence
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, select_autoescape
from PIL import Image

from . import config

try:
    from playwright.async_api import async_playwright
    PLAYWRIGHT_AVAILABLE = True
except ImportError:
    PLAYWRIGHT_AVAILABLE = False

MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(MODULE_DIR, "templates")
DEFAULT_CHROME_PATH = "/usr/bin/google-chrome"

SINGLE_LOGICAL_WIDTH = 560
MULTI_LOGICAL_WIDTH = 680
DEVICE_SCALE_FACTOR = 2

_WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

_jinja_env = Environment(
    loader=FileSystemLoader(TEMPLATE_DIR),
    autoescape=select_autoescape(["html", "xml"]),
)

_playwright_instance = None
_browser_instance = None
_browser_lock: Optional[asyncio.Lock] = None
_browser_loop = None


def _get_browser_lock() -> asyncio.Lock:
    global _browser_lock, _browser_loop, _browser_instance, _playwright_instance
    loop = asyncio.get_running_loop()
    if _browser_lock is None or _browser_loop is not loop:
        _browser_lock = asyncio.Lock()
        _browser_loop = loop
        _browser_instance = None
        _playwright_instance = None
    return _browser_lock


async def _close_browser_unlocked() -> None:
    global _browser_instance, _playwright_instance
    browser = _browser_instance
    pw = _playwright_instance
    _browser_instance = None
    _playwright_instance = None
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


async def _get_browser():
    global _browser_instance, _playwright_instance
    lock = _get_browser_lock()
    if _browser_instance is not None and _browser_instance.is_connected():
        return _browser_instance

    async with lock:
        if _browser_instance is not None and _browser_instance.is_connected():
            return _browser_instance

        await _close_browser_unlocked()
        pw = await async_playwright().start()
        launch_options = {
            "args": [
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-gpu",
                "--disable-setuid-sandbox",
            ],
        }
        if os.path.exists(DEFAULT_CHROME_PATH):
            launch_options["executable_path"] = DEFAULT_CHROME_PATH

        try:
            browser = await pw.chromium.launch(**launch_options)
        except Exception:
            if "executable_path" in launch_options:
                launch_options.pop("executable_path", None)
                browser = await pw.chromium.launch(**launch_options)
            else:
                await pw.stop()
                raise

        _playwright_instance = pw
        _browser_instance = browser
        return _browser_instance


async def close_browser() -> None:
    """显式关闭复用的 Playwright 浏览器实例。"""
    if _browser_lock is None:
        return
    try:
        lock = _get_browser_lock()
    except RuntimeError:
        return
    async with lock:
        await _close_browser_unlocked()


def _encode_image_data_uri(image_path: Optional[str], max_width: int = 1000) -> str:
    """读取本地图片并按需缩放编码为 JPEG data URI，兼顾画质与渲染速度。"""
    if not image_path or not os.path.isfile(image_path):
        return ""
    try:
        with Image.open(image_path) as im:
            im = im.convert("RGB")
            w, h = im.size
            if w > max_width:
                new_h = max(1, int(h * (max_width / w)))
                im = im.resize((max_width, new_h), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=88, optimize=True)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            return f"data:image/jpeg;base64,{b64}"
    except Exception:
        return ""


def _build_html(
    dishes: Sequence[dict],
    meal_type: str,
    now_dt: Optional[datetime] = None,
    remark: Optional[str] = None,
) -> tuple[str, int]:
    mode = "single" if len(dishes) == 1 else "multi"
    canvas_width = SINGLE_LOGICAL_WIDTH if mode == "single" else MULTI_LOGICAL_WIDTH
    max_img_w = 1000 if mode == "single" else 560

    meta = config.MEAL_META.get(meal_type) or config.MEAL_META["lunch"]
    tz = ZoneInfo(config.TIMEZONE)
    dt = now_dt.astimezone(tz) if now_dt is not None else datetime.now(tz)
    time_str = f"{dt.strftime('%H:%M')} · {_WEEKDAY_CN[dt.weekday()]}"

    if not remark:
        pool_key = "multi" if mode == "multi" else meal_type
        remarks = config.KARYL_REMARKS.get(pool_key) or config.KARYL_REMARKS["lunch"]
        remark = random.choice(remarks)

    render_dishes: List[dict] = []
    for d in dishes:
        render_dishes.append(
            {
                "name": d.get("name", "神秘美食"),
                "tag": d.get("tag") or config.get_dish_tag(d.get("name", ""), meal_type),
                "emoji": d.get("emoji") or config.get_dish_emoji(d.get("name", ""), meal_type),
                "image_data_uri": _encode_image_data_uri(d.get("image_path"), max_width=max_img_w),
            }
        )

    template = _jinja_env.get_template("food_card.html")
    html = template.render(
        mode=mode,
        canvas_width=canvas_width,
        meta=meta,
        is_dark=(meta.get("dark") == "true"),
        time_str=time_str,
        dishes=render_dishes,
        remark=remark,
    )
    return html, canvas_width


async def _wait_for_assets(page) -> None:
    await page.evaluate(
        """
        async () => {
            if (document.fonts && document.fonts.ready) {
                await Promise.race([
                    document.fonts.ready,
                    new Promise(resolve => setTimeout(resolve, 2000)),
                ]);
            }
            const imgs = Array.from(document.querySelectorAll('img'));
            await Promise.all(imgs.map(img => {
                if (img.complete) {
                    return img.decode ? img.decode().catch(() => {}) : Promise.resolve();
                }
                return new Promise(resolve => {
                    const done = () => {
                        if (img.decode) {
                            img.decode().catch(() => {}).finally(resolve);
                        } else {
                            resolve();
                        }
                    };
                    img.addEventListener('load', done, { once: true });
                    img.addEventListener('error', resolve, { once: true });
                    setTimeout(resolve, 4000);
                });
            }));
        }
        """
    )


async def render_food_card_bytes(
    dishes: Sequence[dict],
    meal_type: str,
    now_dt: Optional[datetime] = None,
    remark: Optional[str] = None,
) -> Optional[bytes]:
    """将菜品列表渲染为 2x Retina PNG 字节流，失败返回 None。"""
    if not PLAYWRIGHT_AVAILABLE or not dishes:
        return None

    html_content, canvas_width = _build_html(dishes, meal_type, now_dt=now_dt, remark=remark)

    for attempt in range(2):
        page = None
        try:
            browser = await _get_browser()
            page = await browser.new_page(
                viewport={"width": canvas_width, "height": 900},
                device_scale_factor=DEVICE_SCALE_FACTOR,
            )
            await page.set_content(html_content, wait_until="domcontentloaded", timeout=15000)
            await _wait_for_assets(page)
            await page.wait_for_timeout(80)

            container = await page.query_selector(".card-canvas")
            if container:
                png_bytes = await container.screenshot(type="png")
            else:
                png_bytes = await page.screenshot(full_page=True, type="png")

            if png_bytes:
                return png_bytes
            break
        except Exception:
            if attempt == 0:
                try:
                    async with _get_browser_lock():
                        await _close_browser_unlocked()
                except Exception:
                    pass
                continue
            break
        finally:
            if page is not None:
                try:
                    await page.close()
                except Exception:
                    pass
    return None


async def render_food_card_file(
    dishes: Sequence[dict],
    meal_type: str,
    output_path: str,
    now_dt: Optional[datetime] = None,
    remark: Optional[str] = None,
) -> Optional[str]:
    """将菜品列表渲染并保存到指定 PNG 路径，成功返回路径，失败返回 None。"""
    png_bytes = await render_food_card_bytes(dishes, meal_type, now_dt=now_dt, remark=remark)
    if not png_bytes:
        return None
    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    with open(output_path, "wb") as f:
        f.write(png_bytes)
    return output_path

