"""HoshinoBot plugin: 群聊语录库 / 入典卡片 (quotes)."""
from __future__ import annotations

import asyncio
import html
import re
import uuid
from collections import deque
from io import BytesIO
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Tuple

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
- [降权语录 编号 / 屏蔽语录 编号 / 恢复语录 编号] 调整语录权重（低权20 / 软删屏蔽0 / 普通100，仅管理员）
- [导入精华 / 同步精华] 一键导入本群精华消息为语录（仅管理员）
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
_IMPORTING_GROUPS: set[int] = set()
_RECENT_QUOTE_IDS: Dict[int, Deque[int]] = {}
_RECENT_WINDOW_SIZE = 8


def _get_recent_ids(group_id: int) -> Deque[int]:
    gid = int(group_id)
    dq = _RECENT_QUOTE_IDS.get(gid)
    if dq is None:
        dq = deque(maxlen=_RECENT_WINDOW_SIZE)
        _RECENT_QUOTE_IDS[gid] = dq
    return dq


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


def _extract_content_and_images(
    raw_msg: Any,
    fallback_raw_str: str = "",
) -> Tuple[str, List[str]]:
    """Extract cleaned plain text and up to 3 deduplicated image URLs from OneBot11 segments or CQ string."""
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
        raw_str = str(fallback_raw_str or raw_msg or "")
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


def _extract_content_and_images_from_msg_info(
    msg_info: Dict[str, Any],
) -> Tuple[str, List[str]]:
    """Extract cleaned plain text and up to 3 deduplicated image URLs from OneBot11 get_msg info."""
    return _extract_content_and_images(
        msg_info.get("message"),
        fallback_raw_str=str(msg_info.get("raw_message") or ""),
    )


def _extract_sender_name(sender: Any, fallback_uid: int) -> str:
    if isinstance(sender, dict):
        name = sender.get("card") or sender.get("nickname")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return str(fallback_uid)


async def _resolve_saver_name(bot, group_id: int, quote: Dict[str, Any]) -> str:
    """Return saver_name from quote row, or lazily query group member info for legacy rows."""
    stored = (quote.get("saver_name") or "").strip()
    if stored:
        return stored
    try:
        saver_id = int(quote.get("saver_id") or 0)
    except (TypeError, ValueError):
        return ""
    if saver_id <= 0:
        return ""
    try:
        info = await bot.get_group_member_info(group_id=int(group_id), user_id=saver_id)
        if isinstance(info, dict):
            name = (info.get("card") or info.get("nickname") or "").strip()
            if name:
                qid = quote.get("id")
                if qid:
                    try:
                        store.update_saver_name(int(group_id), int(qid), name)
                    except Exception:
                        pass
                return name
    except Exception as exc:
        sv.logger.debug("Lazy lookup saver_name failed for %s in group %s: %s", saver_id, group_id, exc)
    return str(saver_id)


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
        saver_name = await _resolve_saver_name(bot, ev.group_id, quote)
        card_path = await renderer.render_quote_card(
            quote_id=quote["id"],
            author_id=quote["author_id"],
            author_name=quote["author_name"],
            content=quote["content"],
            created_at=quote["created_at"],
            images=quote.get("images") or [],
            saver_name=saver_name,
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
    saver_name = _extract_sender_name(getattr(ev, "sender", None), ev.user_id)
    qid = store.add_quote(
        group_id=ev.group_id,
        author_id=author_id,
        author_name=author_name,
        content=content,
        saver_id=ev.user_id,
        saver_name=saver_name,
        images=saved_images,
    )
    if qid is None:
        await bot.send(ev, "入典失败，该条语录已存在~")
        return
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

    recent = _get_recent_ids(ev.group_id)
    quote = store.get_random_quote(ev.group_id, exclude_ids=recent)
    if quote is None:
        await bot.send(ev, "本群还没有入典语录哦，回复消息发送「入典」即可收录~")
        return
    recent.append(int(quote["id"]))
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

    recent = _get_recent_ids(ev.group_id)
    quote = store.get_random_quote(ev.group_id, author_id=target_uid, exclude_ids=recent)
    if quote is None:
        await bot.send(ev, "这位群友还没有入典语录哦~")
        return
    recent.append(int(quote["id"]))
    await _send_quote_card(bot, ev, quote)


async def _set_weight_cmd(bot, ev: CQEvent, weight: int, label: str):
    if not priv.check_priv(ev, priv.ADMIN):
        await bot.send(ev, "仅群管理员可调整语录权重哦~")
        return
    raw_id = ev.message.extract_plain_text().strip().lstrip("#")
    if not raw_id.isdigit():
        await bot.send(ev, f"请提供正确的语录编号，例如：降权语录 12")
        return
    qid = int(raw_id)
    ok = store.set_quote_weight(ev.group_id, qid, weight)
    if not ok:
        await bot.send(ev, f"本群未找到编号 #{qid} 的语录哦~")
        return
    await bot.send(ev, f"已将语录 #{qid} 设为【{label}】(权重 {weight})")


@sv.on_prefix(("降权语录",))
async def demote_quote_cmd(bot, ev: CQEvent):
    await _set_weight_cmd(bot, ev, 20, "低权")


@sv.on_prefix(("屏蔽语录",))
async def mute_quote_cmd(bot, ev: CQEvent):
    await _set_weight_cmd(bot, ev, 0, "屏蔽/软删")


@sv.on_prefix(("恢复语录",))
async def restore_quote_cmd(bot, ev: CQEvent):
    await _set_weight_cmd(bot, ev, 100, "普通")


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


@sv.on_fullmatch(("导入精华", "同步精华"))
async def import_essence_quotes_cmd(bot, ev: CQEvent):
    if not priv.check_priv(ev, priv.ADMIN):
        await bot.send(ev, "只有群管理员或群主才能导入群精华哦~")
        return

    gid = int(ev.group_id)
    if gid in _IMPORTING_GROUPS:
        await bot.send(ev, "本群正在导入群精华中，请稍候~")
        return

    _IMPORTING_GROUPS.add(gid)
    try:
        try:
            raw_essence = await bot.get_essence_msg_list(group_id=gid)
        except Exception as exc:
            sv.logger.warning("get_essence_msg_list(%s) failed: %s", gid, exc)
            await bot.send(ev, "获取群精华消息列表失败，请确认协议端支持该接口并稍后再试~")
            return

        if isinstance(raw_essence, dict) and isinstance(raw_essence.get("data"), list):
            essence_list = raw_essence["data"]
        elif isinstance(raw_essence, list):
            essence_list = raw_essence
        else:
            essence_list = []

        if not essence_list:
            await bot.send(ev, "本群当前没有可导入的精华消息~")
            return

        imported = 0
        skipped_existing = 0
        skipped_invalid = 0

        for item in essence_list:
            if not isinstance(item, dict):
                skipped_invalid += 1
                continue

            raw_msg_id = item.get("message_id")
            try:
                essence_msg_id = int(raw_msg_id)
            except (TypeError, ValueError):
                skipped_invalid += 1
                continue

            if store.has_essence_quote(gid, essence_msg_id):
                skipped_existing += 1
                continue

            content_text, image_urls = _extract_content_and_images(item.get("content"))
            if not content_text and not image_urls:
                skipped_invalid += 1
                continue

            try:
                author_id = int(item.get("sender_id"))
            except (TypeError, ValueError):
                skipped_invalid += 1
                continue

            author_name = str(item.get("sender_nick") or author_id).strip() or str(author_id)

            try:
                operator_id = int(item.get("operator_id"))
            except (TypeError, ValueError):
                operator_id = int(ev.user_id)

            operator_nick = str(item.get("operator_nick") or operator_id).strip() or str(operator_id)

            created_at: Optional[int] = None
            raw_time = item.get("operator_time")
            if raw_time is not None:
                try:
                    parsed_time = int(raw_time)
                    if parsed_time > 0:
                        created_at = parsed_time
                except (TypeError, ValueError):
                    created_at = None

            saved_images: List[str] = []
            if image_urls:
                saved_images = await _download_and_save_images(gid, image_urls)
                if not content_text and not saved_images:
                    skipped_invalid += 1
                    continue

            qid = store.add_quote(
                group_id=gid,
                author_id=author_id,
                author_name=author_name,
                content=content_text,
                saver_id=operator_id,
                saver_name=operator_nick,
                essence_msg_id=essence_msg_id,
                created_at=created_at,
                images=saved_images,
            )
            if qid is None:
                if saved_images:
                    store._cleanup_image_files(saved_images)
                skipped_existing += 1
            else:
                imported += 1

        await bot.send(
            ev,
            f"已从群精华导入 {imported} 条语录（跳过已存在 {skipped_existing} 条、空白/无效 {skipped_invalid} 条）",
        )
    finally:
        _IMPORTING_GROUPS.discard(gid)