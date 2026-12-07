"""HoshinoBot plugin: 群聊语录库 / 入典卡片 (quotes)."""
from __future__ import annotations

import html
import re
from pathlib import Path
from typing import Any, Dict, Optional

from nonebot.command import SwitchException

from hoshino import Service, priv
from hoshino.typing import CQEvent, Message, MessageSegment

from . import renderer, store

sv_help = """
群聊语录库 / 入典卡片：
- 回复某条群聊消息并发送「入典 / 记录语录 / 记语录 / 入库」收录为语录卡片
- [语录 / 来句语录 / 随机语录] 随机抽取本群一条语录
- [语录 @某人] 随机抽取该群友的一条语录
- [查语录 关键词 / 搜索语录 关键词] 搜索群内语录（最多显示 10 条）
- [看语录 编号] 生成并查看指定编号语录卡片
- [删语录 编号 / 删除语录 编号] 删除指定编号语录（管理员或原收录者）
""".strip()

sv = Service("quotes", enable_on_default=True, bundle="通用", help_=sv_help)

store.init_db()

_SAVE_TRIGGERS = ("入典", "记录语录", "记语录", "入库")
_REPLY_RE = re.compile(r"\[CQ:reply,id=(-?\d+)[^\]]*\]")
_CQ_RE = re.compile(r"\[CQ:[^\]]+\]")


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


def _extract_plain_text_from_msg_info(msg_info: Dict[str, Any]) -> str:
    raw_msg = msg_info.get("message")
    if isinstance(raw_msg, list):
        parts = [
            str(seg.get("data", {}).get("text", ""))
            for seg in raw_msg
            if isinstance(seg, dict) and seg.get("type") == "text"
        ]
        text = "".join(parts)
    else:
        text = str(msg_info.get("raw_message") or raw_msg or "")
        text = _CQ_RE.sub("", text)
        text = html.unescape(text)
    text = _CQ_RE.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    return text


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

    content = _extract_plain_text_from_msg_info(msg_info)
    if not content:
        await bot.send(ev, "被引用的消息没有可入典的文字内容哦~")
        return

    sender = msg_info.get("sender") or {}
    raw_author_id = sender.get("user_id") or msg_info.get("user_id")
    try:
        author_id = int(raw_author_id)
    except (TypeError, ValueError):
        await bot.send(ev, "无法识别原作者 QQ，入典失败~")
        return

    author_name = (sender.get("card") or sender.get("nickname") or str(author_id)).strip()
    qid = store.add_quote(
        group_id=ev.group_id,
        author_id=author_id,
        author_name=author_name,
        content=content,
        saver_id=ev.user_id,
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

    lines = []
    for row in rows:
        preview = " ".join(row["content"].split())
        if len(preview) > 60:
            preview = preview[:57] + "..."
        lines.append(f"#{row['id']} {row['author_name']}: {preview}")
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
