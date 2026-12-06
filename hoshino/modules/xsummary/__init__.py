"""HoshinoBot plugin: X / Twitter link parser with 2x Retina card & on-demand multi-photo expansion."""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Dict, List, Tuple

import httpx
from nonebot import Message, MessageSegment

from hoshino import Service

from . import config
from .card_renderer import render_tweet_card
from .twitter_api import extract_tweet_ids, fetch_tweet, get_http_client, rewrite_pbs_image_url
from .video_handler import download_and_prepare_video

sv_help = """
自动解析群内 X / Twitter 推文链接并生成高清卡片：
- 发送 x.com / twitter.com / fxtwitter 等链接自动解析
- 多图/横屏拼图完整展示，回复「展开原图」可获取全部高清原图
- 支持短视频 / GIF 自动发送
""".strip()

sv = Service("xsummary", enable_on_default=True, bundle="通用", help_=sv_help)

# (group_id, tweet_id) -> monotonic timestamp
_recent_tweets: Dict[Tuple[int, str], float] = {}

# group_id -> (timestamp, tweet_id, [photo_urls])
_group_multi_photos: Dict[int, Tuple[float, str, List[str]]] = {}


def _is_duplicate(group_id: int, tweet_id: str) -> bool:
    now = time.monotonic()
    expired = [k for k, ts in _recent_tweets.items() if now - ts > config.DEDUP_TTL_SECONDS]
    for k in expired:
        _recent_tweets.pop(k, None)
    key = (group_id, tweet_id)
    if key in _recent_tweets:
        return True
    _recent_tweets[key] = now
    return False


async def _download_photo_file(
    client: httpx.AsyncClient, url: str, idx: int, tweet_id: str
) -> Path | None:
    target = rewrite_pbs_image_url(url, size="large")
    out = config.TEMP_DIR / f"orig_{tweet_id}_{idx}_{int(time.time() * 1000)}.jpg"
    try:
        resp = await client.get(target, timeout=config.MEDIA_TIMEOUT)
        if resp.status_code == 200 and resp.content:
            out.write_bytes(resp.content)
            return out
    except Exception as exc:
        sv.logger.warning("Download original photo failed (%s): %s", target, exc)
    return None


@sv.on_message("group")
async def auto_x_parse(bot, ev):
    raw_msg = str(ev.message)
    tweet_ids = extract_tweet_ids(raw_msg, limit=config.MAX_TWEETS_PER_MSG)
    if not tweet_ids:
        return

    gid = ev.group_id
    for tid in tweet_ids:
        if _is_duplicate(gid, tid):
            continue

        tweet = await fetch_tweet(tid)
        if tweet is None:
            if not config.FAIL_SILENTLY:
                await bot.send(ev, "推文解析失败或不可访问")
            continue

        card_path: Path | None = None
        try:
            card_path = await render_tweet_card(tweet)
            msg = Message(MessageSegment.image(f"file:///{card_path}"))

            photos = tweet.photos
            if len(photos) > 1:
                _group_multi_photos[gid] = (time.monotonic(), tid, [p.url for p in photos])
                msg.append(
                    MessageSegment.text(
                        f"\n📷 共 {len(photos)} 张图，回复「展开原图」可获取全部高清原图"
                    )
                )

            await bot.send(ev, msg)
        except Exception as exc:
            sv.logger.exception("Failed to render/send tweet %s: %s", tid, exc)
            continue
        finally:
            if card_path is not None:
                card_path.unlink(missing_ok=True)

        if config.SEND_VIDEO and tweet.videos:
            vid = tweet.videos[0]
            if vid.url and vid.duration_sec <= config.VIDEO_MAX_DURATION:
                mp4_path = await download_and_prepare_video(vid.url, tid, vid.duration_sec)
                if mp4_path is not None:
                    try:
                        await bot.send(ev, MessageSegment.video(f"file:///{mp4_path}"))
                    except Exception as exc:
                        sv.logger.warning("Send video failed for %s: %s", tid, exc)
                    finally:
                        mp4_path.unlink(missing_ok=True)


@sv.on_fullmatch(("展开原图", "看原图", "推文原图"))
async def expand_multi_photos(bot, ev):
    gid = ev.group_id
    cached = _group_multi_photos.get(gid)
    if not cached:
        return

    ts, tid, photo_urls = cached
    if time.monotonic() - ts > config.MULTI_PHOTO_CACHE_TTL:
        _group_multi_photos.pop(gid, None)
        return

    config.TEMP_DIR.mkdir(parents=True, exist_ok=True)
    client = get_http_client()

    files: List[Path] = []
    try:
        results = await asyncio.gather(
            *(_download_photo_file(client, u, i + 1, tid) for i, u in enumerate(photo_urls))
        )
        files = [p for p in results if p is not None]

        if not files:
            await bot.send(ev, "原图拉取失败，请稍后再试~")
            return

        try:
            self_id = str(ev.self_id)
            nodes = [
                {
                    "type": "node",
                    "data": {
                        "name": "凯留",
                        "uin": self_id,
                        "content": str(MessageSegment.image(f"file:///{p}")),
                    },
                }
                for p in files
            ]
            await bot.send_group_forward_msg(group_id=gid, messages=nodes)
        except Exception as exc:
            sv.logger.warning("Forward multi-photos failed (%s), falling back to direct send", exc)
            combined = Message()
            for p in files:
                combined.append(MessageSegment.image(f"file:///{p}"))
            await bot.send(ev, combined)
    finally:
        for p in files:
            p.unlink(missing_ok=True)


@sv.scheduled_job("cron", hour="4", minute="10")
async def cleanup_temp_files():
    if not config.TEMP_DIR.exists():
        return
    cutoff = time.time() - 86400
    for p in config.TEMP_DIR.iterdir():
        try:
            if p.is_file() and p.stat().st_mtime < cutoff:
                p.unlink(missing_ok=True)
        except Exception:
            pass
