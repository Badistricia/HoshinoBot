import asyncio
import json
import os
import shutil
import tempfile
from datetime import datetime

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import config

try:
    from playwright.async_api import async_playwright
    PLAYWRIGHT_AVAILABLE = True
except ImportError:
    PLAYWRIGHT_AVAILABLE = False


MODULE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(MODULE_DIR, 'templates')
TEMP_DIR = os.path.join(MODULE_DIR, 'temp_comments')
BROWSER_CONFIG_PATH = os.path.join(os.path.dirname(MODULE_DIR), 'dailySum', 'data', 'browser_config.json')
DEFAULT_CHROME_PATH = '/usr/bin/google-chrome'
CARD_LOGICAL_WIDTH = 720
DEVICE_SCALE_FACTOR = 2

_jinja_env = Environment(
    loader=FileSystemLoader(TEMPLATE_DIR),
    autoescape=select_autoescape(['html', 'xml']),
)

_playwright_instance = None
_browser_instance = None
_browser_lock = None
_browser_loop = None


def _format_number(num):
    try:
        num = int(num or 0)
    except (TypeError, ValueError):
        return '0'
    if num >= 100000000:
        return f'{num / 100000000:.1f}亿'
    if num >= 10000:
        return f'{num / 10000:.1f}万'
    return str(num)


def _format_time(timestamp):
    try:
        timestamp = int(timestamp or 0)
    except (TypeError, ValueError):
        return ''
    if timestamp <= 0:
        return ''
    return datetime.fromtimestamp(timestamp).strftime('%Y-%m-%d')


def _format_pubdate(timestamp):
    try:
        timestamp = int(timestamp or 0)
    except (TypeError, ValueError):
        return ''
    if timestamp <= 0:
        return ''
    return datetime.fromtimestamp(timestamp).strftime('%Y-%m-%d %H:%M')


def _format_duration(duration):
    try:
        duration = int(duration or 0)
    except (TypeError, ValueError):
        duration = 0
    if duration < 0:
        duration = 0
    minutes = duration // 60
    seconds = duration % 60
    if minutes >= 60:
        hours = minutes // 60
        minutes = minutes % 60
        return f'{hours}:{minutes:02d}:{seconds:02d}'
    return f'{minutes}:{seconds:02d}'


def _truncate_text(text, max_length):
    text = (text or '').strip()
    if len(text) <= max_length:
        return text
    return text[:max_length].rstrip() + '...'


def _normalize_image_url(url):
    url = (url or '').strip()
    if url.startswith('//'):
        return 'https:' + url
    if url.startswith('http://'):
        return 'https://' + url[len('http://'):]
    return url


def _load_browser_path():
    if os.path.exists(DEFAULT_CHROME_PATH):
        return DEFAULT_CHROME_PATH
    try:
        if os.path.exists(BROWSER_CONFIG_PATH):
            with open(BROWSER_CONFIG_PATH, 'r', encoding='utf-8') as f:
                browser_path = json.load(f).get('browser_path', '')
            if browser_path and os.path.exists(browser_path):
                return browser_path
    except Exception:
        return ''
    return ''


def _get_browser_lock():
    global _browser_lock, _browser_loop, _browser_instance, _playwright_instance
    loop = asyncio.get_running_loop()
    if _browser_lock is None or _browser_loop is not loop:
        _browser_lock = asyncio.Lock()
        _browser_loop = loop
        _browser_instance = None
        _playwright_instance = None
    return _browser_lock


async def _close_browser_unlocked():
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
            'args': [
                '--no-sandbox',
                '--disable-dev-shm-usage',
                '--disable-gpu',
                '--disable-setuid-sandbox',
            ],
        }
        browser_path = _load_browser_path()
        if browser_path:
            launch_options['executable_path'] = browser_path

        try:
            browser = await pw.chromium.launch(**launch_options)
        except Exception:
            if 'executable_path' in launch_options:
                launch_options.pop('executable_path', None)
                browser = await pw.chromium.launch(**launch_options)
            else:
                await pw.stop()
                raise

        _playwright_instance = pw
        _browser_instance = browser
        return _browser_instance


async def close_browser():
    """显式关闭复用的 Playwright 浏览器实例。"""
    if _browser_lock is None:
        return
    try:
        lock = _get_browser_lock()
    except RuntimeError:
        return
    async with lock:
        await _close_browser_unlocked()


def _build_template_context(video_info, comments, comment_status=''):
    video_info = video_info or {}
    owner = video_info.get('owner') or {}
    stat = video_info.get('stat') or {}
    max_text_length = int(getattr(config, 'HOT_COMMENTS_MAX_TEXT_LENGTH', 280))

    author = (owner.get('name') or '未知UP主').strip()
    bvid = (video_info.get('bvid') or '').strip()
    desc_raw = (video_info.get('desc') or '').strip()
    if desc_raw in ('-', '无', '暂无简介'):
        desc_raw = ''
    desc = _truncate_text(desc_raw, 180)

    formatted_comments = []
    for idx, comment in enumerate(comments or [], start=1):
        uname = (comment.get('uname') or '未知用户').strip()
        message = _truncate_text(comment.get('message'), max_text_length)
        if not message:
            continue
        sub_replies = []
        for child in (comment.get('replies') or [])[:2]:
            child_msg = _truncate_text(child.get('message'), 120)
            if not child_msg:
                continue
            sub_replies.append({
                'uname': (child.get('uname') or '未知用户').strip(),
                'message': child_msg,
                'like': _format_number(child.get('like')),
            })
        formatted_comments.append({
            'rank': idx,
            'uname': uname,
            'initial': uname[:1].upper() if uname else 'B',
            'avatar': _normalize_image_url(comment.get('avatar') or ''),
            'message': message,
            'like': _format_number(comment.get('like')),
            'reply_count': _format_number(comment.get('reply_count')),
            'ctime': _format_time(comment.get('ctime')),
            'replies': sub_replies,
        })

    return {
        'title': (video_info.get('title') or '未知标题').strip(),
        'author': author,
        'author_initial': author[:1].upper() if author else 'U',
        'owner_face': _normalize_image_url(owner.get('face') or ''),
        'pubdate': _format_pubdate(video_info.get('pubdate') or video_info.get('ctime')),
        'bvid': bvid,
        'cover': _normalize_image_url(video_info.get('pic') or ''),
        'tname': (video_info.get('tname') or '').strip(),
        'duration': _format_duration(video_info.get('duration')),
        'desc': desc,
        'video_url': f'https://www.bilibili.com/video/{bvid}' if bvid else 'https://www.bilibili.com',
        'stats': {
            'view': _format_number(stat.get('view')),
            'like': _format_number(stat.get('like')),
            'coin': _format_number(stat.get('coin')),
            'favorite': _format_number(stat.get('favorite')),
            'danmaku': _format_number(stat.get('danmaku')),
            'share': _format_number(stat.get('share')),
            'reply': _format_number(stat.get('reply')),
        },
        'comments': formatted_comments,
        'comment_status': (comment_status or '').strip(),
    }


def _build_comment_html(video_info, comments, comment_status=''):
    template = _jinja_env.get_template('video_card.html')
    context = _build_template_context(video_info, comments, comment_status=comment_status)
    return template.render(**context)


async def _wait_for_assets(page):
    await page.evaluate("""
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
                    setTimeout(resolve, 5000);
                });
            }));
        }
    """)


async def render_hot_comments_image(video_info, comments, comment_status=''):
    """把视频信息和热门评论渲染为图片，成功返回图片路径，失败返回None。"""
    if not PLAYWRIGHT_AVAILABLE:
        return None

    os.makedirs(TEMP_DIR, exist_ok=True)
    work_dir = tempfile.mkdtemp(prefix='hot_comments_', dir=TEMP_DIR)
    image_path = os.path.join(work_dir, 'comments.png')
    html_content = _build_comment_html(video_info, comments, comment_status=comment_status)

    for attempt in range(2):
        page = None
        try:
            browser = await _get_browser()
            page = await browser.new_page(
                viewport={'width': CARD_LOGICAL_WIDTH, 'height': 1200},
                device_scale_factor=DEVICE_SCALE_FACTOR,
            )
            await page.set_content(html_content, wait_until='domcontentloaded', timeout=20000)
            await _wait_for_assets(page)
            await page.wait_for_timeout(120)

            container = await page.query_selector('.card-canvas')
            if container:
                await container.screenshot(path=image_path, type='png')
            else:
                await page.screenshot(path=image_path, full_page=True, type='png')

            if os.path.exists(image_path) and os.path.getsize(image_path) > 0:
                return image_path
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

    shutil.rmtree(work_dir, ignore_errors=True)
    return None
