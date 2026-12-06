"""Download and optionally compress X / Twitter MP4 videos & GIFs."""
from __future__ import annotations

import asyncio
import logging
import time
from pathlib import Path
from typing import Any, Dict, Optional

import httpx

from . import config

logger = logging.getLogger("xsummary.video")


async def download_and_prepare_video(
    video_url: str,
    tweet_id: str,
    duration_sec: float = 0.0,
) -> Optional[Path]:
    """Download MP4 with size limit; compress via ffmpeg if > VIDEO_TARGET_MB."""
    if not video_url:
        return None
    if duration_sec > config.VIDEO_MAX_DURATION:
        logger.info("Skip video %s: duration %.1fs > %ss", tweet_id, duration_sec, config.VIDEO_MAX_DURATION)
        return None

    config.TEMP_DIR.mkdir(parents=True, exist_ok=True)
    ts = int(time.time() * 1000)
    raw_path = config.TEMP_DIR / f"vid_{tweet_id}_{ts}_raw.mp4"
    max_bytes = int(config.VIDEO_MAX_DOWNLOAD_MB * 1024 * 1024)

    client_kwargs: Dict[str, Any] = {
        "timeout": config.VIDEO_DOWNLOAD_TIMEOUT,
        "follow_redirects": True,
        "headers": {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
        },
    }
    if config.PROXY_URL:
        client_kwargs["proxy"] = config.PROXY_URL

    try:
        downloaded = 0
        async with httpx.AsyncClient(**client_kwargs) as client:
            async with client.stream("GET", video_url) as resp:
                if resp.status_code != 200:
                    logger.warning("Video HTTP %s for %s", resp.status_code, tweet_id)
                    return None
                clen = resp.headers.get("content-length")
                if clen and int(clen) > max_bytes:
                    logger.info("Skip video %s: content-length %s > limit", tweet_id, clen)
                    return None
                with open(raw_path, "wb") as f:
                    async for chunk in resp.aiter_bytes(65536):
                        downloaded += len(chunk)
                        if downloaded > max_bytes:
                            logger.info("Abort video %s: exceeded %s MB", tweet_id, config.VIDEO_MAX_DOWNLOAD_MB)
                            raw_path.unlink(missing_ok=True)
                            return None
                        f.write(chunk)
    except Exception as exc:
        logger.warning("Video download failed for %s: %s", tweet_id, exc)
        raw_path.unlink(missing_ok=True)
        return None

    size_mb = raw_path.stat().st_size / (1024 * 1024)
    if size_mb <= config.VIDEO_TARGET_MB:
        return raw_path

    # Compress with ffmpeg to fit under VIDEO_TARGET_MB
    comp_path = config.TEMP_DIR / f"vid_{tweet_id}_{ts}_comp.mp4"
    cmd = [
        "ffmpeg", "-y", "-i", str(raw_path),
        "-vf", "scale='min(720,iw)':-2",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
        "-c:a", "aac", "-b:a", "96k",
        "-movflags", "+faststart",
        str(comp_path),
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.wait(), timeout=90)
        raw_path.unlink(missing_ok=True)
        if proc.returncode == 0 and comp_path.exists():
            return comp_path
        comp_path.unlink(missing_ok=True)
    except Exception as exc:
        logger.warning("ffmpeg compress failed for %s: %s", tweet_id, exc)
        raw_path.unlink(missing_ok=True)
        comp_path.unlink(missing_ok=True)
    return None
