"""HoshinoBot plugin: 群聊语录库 / 入典卡片 (quotes)."""
from __future__ import annotations

import asyncio
import html
import re
import uuid
from io import BytesIO
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
from nonebot.command import SwitchException
from PIL import Image, ImageOps

from hoshino import Service, priv
from hoshino.typing import CQEvent, Message, MessageSegment

from . import renderer, store

sv_help = """
群聊语录库 / 入典卡片：
- 回复某条群聊消息（文字、图片或图文）并发送「入典 / 记录语录 / 记语录 / 入库」收录为语录卡片
- [语录 / 来句语录 / 随机语录] 随机抽取本群一条语录
- [语录 @某人] 随机抽取该群友的一条语录
- [查语录 关键词 / 搜索语录 关键词] 搜索群内语录（支持搜「图片」，最多显示 10 条）
- [看语录 编号] 生成并查看指定编号语录卡片
- [删语录 编号 / 删除语录 编号] 删除指定编号语录（管理员或原收录者）
""".strip()

sv = Service("quotes", enable_on_default=True, bundle="通用", help_=sv_help)

store.init_db()

_SAVE_TRIGGERS = ("入典", "记录语录", "记语录", "入库")
_REPLY_RE = re.compile(r"\[CQ:reply,id=(-?\d+)[^\]]*\]")
_CQ_RE = re.compile(r"\[CQ:[^\]]+\]")
_CQ_MEDIA_RE = re.compile(r"\[CQ:(image|mface),([^\]]+)\]")
_CQ_PARAM_RE = re.compile(r"([a-zA-Z0-9_]+)=([^,\]]*)")

MAX_IMAGES_PER_QUOTE = 3
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_GIF_BYTES = 6 * 1024 * 1024
MAX_IMAGE_DIM = 1280


def _extract_reply_id(ev: CQEvent) -> Optional[int]:
    for seg in ev.message:
        if seg.type == "reply" and seg.data.get("id") is not None:
            try:
                return int(seg.data["id"])
            except (TypeError, ValueError):
                pass
    match = _REPLY_RE.search(str(ev.message))
    if match:
        try:
            return int(match.group(1))
        except (TypeError, ValueError):
            return None
    return None


def _is_http_url(val: Any) -> bool:
    if not isinstance(val, str):
        return False
    lowered = val.strip().lower()
    return lowered.startswith("http://") or lowered.startswith("https://")


def _append_unique_url(urls: List[str], seen: set[str], raw_url: Any) -> None:
    if len(urls) >= MAX_IMAGES_PER_QUOTE or not isinstance(raw_url, str):
        return
    cleaned = html.unescape(raw_url).strip()
    if not _is_http_url(cleaned) or cleaned in seen:
        return
    seen.add(cleaned)
    urls.append(cleaned)


def _extract_content_and_images_from_msg_info(
    msg_info: Dict[str, Any],
) -> Tuple[str, List[str]]:
    """Extract cleaned plain text and up to 3 deduplicated image URLs from OneBot11 get_msg info."""
    raw_msg = msg_info.get("message")
    image_urls: List[str] = []
    seen_urls: set[str] = set()

    if isinstance(raw_msg, list):
        text_parts: List[str] = []
        for seg in raw_msg:
            if not isinstance(seg, dict):
                continue
            seg_type = seg.get("type")
            data = seg.get("data") or {}
            if not isinstance(data, dict):
                continue
            if seg_type == "text":
                text_parts.append(str(data.get("text", "")))
            elif seg_type == "image":
                url = data.get("url")
                if _is_http_url(url):
                    _append_unique_url(image_urls, seen_urls, url)
                elif _is_http_url(data.get("file")):
                    _append_unique_url(image_urls, seen_urls, data.get("file"))
            elif seg_type == "mface":
                url = data.get("url")
                if _is_http_url(url):
                    _append_unique_url(image_urls, seen_urls, url)
        text = "".join(text_parts)
    else:
        raw_str = str(msg_info.get("raw_message") or raw_msg or "")
        for match in _CQ_MEDIA_RE.finditer(raw_str):
            seg_type = match.group(1)
            params_str = match.group(2)
            params = {k: html.unescape(v).strip() for k, v in _CQ_PARAM_RE.findall(params_str)}
            if seg_type == "image":
                if _is_http_url(params.get("url")):
                    _append_unique_url(image_urls, seen_urls, params.get("url"))
                elif _is_http_url(params.get("file")):
                    _append_unique_url(image_urls, seen_urls, params.get("file"))
            elif seg_type == "mface":
                if _is_http_url(params.get("url")):
                    _append_unique_url(image_urls, seen_urls, params.get("url"))
        text = _CQ_RE.sub("", raw_str)
        text = html.unescape(text)

    text = _CQ_RE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    return text, image_urls


def _process_and_save_image_bytes(
    raw_bytes: bytes,
    group_id: int,
    data_dir: Optional[Path] = None,
) -> Optional[str]:
    """Validate and persist image bytes under data/images/<group_id>/, returning relative path."""
    base_data_dir = data_dir or store.DATA_DIR
    group_dir = base_data_dir / "images" / str(int(group_id))
    group_dir.mkdir(parents=True, exist_ok=True)

    with Image.open(BytesIO(raw_bytes)) as img:
        is_animated_gif = img.format == "GIF" and getattr(img, "n_frames", 1) > 1
        if is_animated_gif and len(raw_bytes) <= MAX_GIF_BYTES:
            img.load()
            filename = f"{uuid.uuid4().hex}.gif"
            target = group_dir / filename
            target.write_bytes(raw_bytes)
            return f"images/{int(group_id)}/{filename}"

        if img.format == "GIF":
            img.seek(0)
            frame = img.copy()
        else:
            frame = ImageOps.exif_transpose(img)

        has_alpha = frame.mode in ("RGBA", "LA") or ("transparency" in frame.info)
        target_mode = "RGBA" if has_alpha else "RGB"
        if frame.mode != target_mode:
            frame = frame.convert(target_mode)

        if max(frame.size) > MAX_IMAGE_DIM:
            frame.thumbnail((MAX_IMAGE_DIM, MAX_IMAGE_DIM), Image.Resampling.LANCZOS)

        filename = f"{uuid.uuid4().hex}.webp"
        target = group_dir / filename
        frame.save(str(target), format="WEBP", quality=86, method=4)
        return f"images/{int(group_id)}/{filename}"


async def _download_and_save_images(
    group_id: int,
    urls: List[str],
    data_dir: Optional[Path] = None,
) -> List[str]:
    """Download up to 3 image URLs (<=8MB each), validate via Pillow, and save locally."""
    saved_paths: List[str] = []
    if not urls:
        return saved_paths

    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
        for url in urls[:MAX_IMAGES_PER_QUOTE]:
            try:
                async with client.stream("GET", url) as resp:
                    if resp.status_code != 200:
                        sv.logger.warning(
                            "Quote image download HTTP %s for %s", resp.status_code, url
                        )
                        continue
                    cl_header = resp.headers.get("content-length")
                    if cl_header and cl_header.isdigit() and int(cl_header) > MAX_IMAGE_BYTES:
                        sv.logger.warning(
                            "Quote image exceeds 8MB limit (Content-Length=%s): %s",
                            cl_header,
                            url,
                        )
                        continue
                    chunks: List[bytes] = []
                    total = 0
                    too_large = False
                    async for chunk in resp.aiter_bytes(65536):
                        total += len(chunk)
                        if total > MAX_IMAGE_BYTES:
                            too_large = True
                            break
                        chunks.append(chunk)
                    if too_large or total == 0:
                        sv.logger.warning("Quote image skipped (empty or >8MB): %s", url)
                        continue
                    raw_bytes = b"".join(chunks)

                rel_path = await asyncio.to_thread(
                    _process_and_save_image_bytes,
                    raw_bytes,
                    group_id,
                    data_dir,
                )
                if rel_path:
                    saved_paths.append(rel_path)
            except Exception as exc:
                sv.logger.warning("Failed to download/save quote image %s: %s", url, exc)

    return saved_paths


async def _send_quote_card(
    bot,
    ev: CQEvent,
    quote: Dict[str, Any],
    footer_text: Optional[str] = None,
) -> None:
    card_path: Optional[Path] = None
    try:
        card_path = await renderer.render_quote_card(
            quote_id=quote["id"],
            author_id=quote["author_id"],
            author_name=quote["author_name"],
            content=quote["content"],
            created_at=quote["created_at"],
            images=quote.get("images") or [],
        )
        msg = Message(MessageSegment.image(f"file:///{card_path}"))
        if footer_text:
            msg.append(MessageSegment.text(f"\n{footer_text}"))
        await bot.send(ev, msg)
    except Exception as exc:
        sv.logger.exception("Render/send quote card failed for #%s: %s", quote.get("id"), exc)
        await bot.send(ev, "语录卡片渲染失败，请稍后再试~")
    finally:
        if card_path is not None:
            card_path.unlink(missing_ok=True)


@sv.on_message("group")
async def record_quote(bot, ev: CQEvent):
    plain = ev.message.extract_plain_text().strip()
    if plain not in _SAVE_TRIGGERS:
        return

    reply_id = _extract_reply_id(ev)
    if reply_id is None:
        return

    try:
        msg_info = await bot.get_msg(message_id=reply_id)
    except Exception as exc:
        sv.logger.warning("get_msg(%s) failed: %s", reply_id, exc)
        await bot.send(ev, "获取被回复消息失败，可能消息已过期或被撤回~")
        return

    content, image_urls = _extract_content_and_images_from_msg_info(msg_info)
    if not content and not image_urls:
        await bot.send(ev, "被引用的消息没有可入典的文字或图片内容哦~")
        return

    sender = msg_info.get("sender") or {}
    raw_author_id = sender.get("user_id") or msg_info.get("user_id")
    try:
        author_id = int(raw_author_id)
    except (TypeError, ValueError):
        await bot.send(ev, "无法识别原作者 QQ，入典失败~")
        return

    saved_images: List[str] = []
    if image_urls:
        saved_images = await _download_and_save_images(ev.group_id, image_urls)
        if not content and not saved_images:
            await bot.send(ev, "图片下载失败，暂时无法入典哦~")
            return

    author_name = (sender.get("card") or sender.get("nickname") or str(author_id)).strip()
    qid = store.add_quote(
        group_id=ev.group_id,
        author_id=author_id,
        author_name=author_name,
        content=content,
        saver_id=ev.user_id,
        images=saved_images,
    )
    quote = store.get_quote_by_id(ev.group_id, qid)
    if quote is None:
        await bot.send(ev, f"已入典 #{qid}")
        return
    await _send_quote_card(bot, ev, quote, footer_text=f"已入典 #{qid}")


@sv.on_fullmatch(("语录", "来句语录", "随机语录"))
async def random_quote_cmd(bot, ev: CQEvent):
    # If the message contains non-text segments (e.g. "语录 @某人"), hand off to on_prefix("语录").
    if any(seg.type != "text" for seg in ev.message):
        raise SwitchException(ev.message)

    quote = store.get_random_quote(ev.group_id)
    if quote is None:
        await bot.send(ev, "本群还没有入典语录哦，回复消息发送「入典」即可收录~")
        return
    await _send_quote_card(bot, ev, quote)


@sv.on_prefix(("语录",))
async def random_user_quote_cmd(bot, ev: CQEvent):
    target_uid: Optional[int] = None
    for seg in ev.message:
        if seg.type == "at" and seg.data.get("qq") and str(seg.data["qq"]) != "all":
            try:
                target_uid = int(seg.data["qq"])
                break
            except (TypeError, ValueError):
                continue

    if target_uid is None:
        return

    quote = store.get_random_quote(ev.group_id, author_id=target_uid)
    if quote is None:
        await bot.send(ev, "这位群友还没有入典语录哦~")
        return
    await _send_quote_card(bot, ev, quote)


def _format_search_preview(row: Dict[str, Any]) -> str:
    imgs = row.get("images") or []
    text = " ".join((row.get("content") or "").split())
    if imgs and not text:
        return "[图片]" if len(imgs) == 1 else f"[图片x{len(imgs)}]"
    if imgs and text:
        if len(text) > 55:
            text = text[:52] + "..."
        return f"[图] {text}"
    if len(text) > 60:
        return text[:57] + "..."
    return text


@sv.on_prefix(("查语录", "搜索语录"))
async def search_quotes_cmd(bot, ev: CQEvent):
    keyword = ev.message.extract_plain_text().strip()
    if not keyword:
        await bot.send(ev, "请输入搜索关键词，例如：查语录 关键词")
        return

    rows = store.search_quotes(ev.group_id, keyword, limit=10)
    if not rows:
        await bot.send(ev, f"没有找到包含「{keyword}」的语录~")
        return

    lines = [
        f"#{row['id']} {row['author_name']}: {_format_search_preview(row)}"
        for row in rows
    ]
    await bot.send(ev, "\n".join(lines))


@sv.on_prefix(("看语录",))
async def view_quote_cmd(bot, ev: CQEvent):
    raw = ev.message.extract_plain_text().strip().lstrip("#").strip()
    if not raw.isdigit():
        await bot.send(ev, "请输入语录编号，例如：看语录 1")
        return

    qid = int(raw)
    quote = store.get_quote_by_id(ev.group_id, qid)
    if quote is None:
        await bot.send(ev, f"未找到编号 #{qid} 的语录~")
        return
    await _send_quote_card(bot, ev, quote)


@sv.on_prefix(("删语录", "删除语录"))
async def delete_quote_cmd(bot, ev: CQEvent):
    raw = ev.message.extract_plain_text().strip().lstrip("#").strip()
    if not raw.isdigit():
        await bot.send(ev, "请输入要删除的语录编号，例如：删语录 1")
        return

    qid = int(raw)
    quote = store.get_quote_by_id(ev.group_id, qid)
    if quote is None:
        await bot.send(ev, f"未找到编号 #{qid} 的语录~")
        return

    is_admin = priv.check_priv(ev, priv.ADMIN)
    is_saver = int(ev.user_id) == int(quote["saver_id"])
    if not (is_admin or is_saver):
        await bot.send(ev, "只有群管理员或原收录者才能删除这条语录~")
        return

    if store.delete_quote(ev.group_id, qid):
        await bot.send(ev, f"已删除语录 #{qid}")
    else:
        await bot.send(ev, f"删除语录 #{qid} 失败，请稍后再试~")