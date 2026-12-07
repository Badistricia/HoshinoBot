"""SQLite WAL chat history store shared by dailySum reports and wordcloud."""
from __future__ import annotations

import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import config

CN_TZ = timezone(timedelta(hours=8))

_CQ_NESTED_RE = re.compile(r"\[CQ:[a-zA-Z0-9_-]+(?:,(?:[^\[\]]|\[[^\]]*\])*)?\]")
_CQ_RESIDUE_RE = re.compile(r",?(?:file|url|sub_type|file_size|summary|cache|proxy|timeout)=[^\s\]]+\]?")
_URL_RE = re.compile(r"https?://\S+")


def clean_message_text(raw: str) -> str:
    """Strip CQ codes (including nested brackets like summary=[动画表情]) and collapse whitespace."""
    text = raw or ""
    text = _CQ_NESTED_RE.sub("", text)
    text = _CQ_RESIDUE_RE.sub("", text)
    text = " ".join(text.split()).strip()
    return text


def _connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    db_path = db_path or config.DB_PATH
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def init_db(db_path: Optional[Path] = None) -> None:
    with _connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                nickname TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_group_time ON messages(group_id, created_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_messages_group_user_time ON messages(group_id, user_id, created_at)"
        )


def record_message(
    group_id: int,
    user_id: int,
    nickname: str,
    raw_content: str,
    created_at: Optional[int] = None,
) -> bool:
    text = clean_message_text(raw_content)
    if not text:
        return False
    ts = int(created_at if created_at is not None else time.time())
    with _connect() as conn:
        conn.execute(
            "INSERT INTO messages (group_id, user_id, nickname, content, created_at) VALUES (?, ?, ?, ?, ?)",
            (int(group_id), int(user_id), (nickname or str(user_id))[:64], text[:1000], ts),
        )
    return True


def day_range_ts(day_offset: int = 0) -> Tuple[int, int, str]:
    """Return (start_ts, end_ts, 'YYYY-MM-DD') for today (0) or yesterday (1) in Asia/Shanghai."""
    now_cn = datetime.now(CN_TZ)
    target = (now_cn - timedelta(days=day_offset)).replace(hour=0, minute=0, second=0, microsecond=0)
    start_ts = int(target.timestamp())
    end_ts = int((target + timedelta(days=1)).timestamp())
    return start_ts, end_ts, target.strftime("%Y-%m-%d")


def week_range_ts() -> Tuple[int, int, str]:
    """Return (start_ts, end_ts, 'MM-DD ~ MM-DD') for the past 7 days in Asia/Shanghai."""
    now_cn = datetime.now(CN_TZ)
    start_dt = (now_cn - timedelta(days=6)).replace(hour=0, minute=0, second=0, microsecond=0)
    end_dt = now_cn + timedelta(seconds=1)
    label = f"{start_dt.strftime('%m-%d')} ~ {now_cn.strftime('%m-%d')}"
    return int(start_dt.timestamp()), int(end_dt.timestamp()), label


def get_messages(
    group_id: int,
    start_ts: int,
    end_ts: int,
    user_id: Optional[int] = None,
) -> List[Dict[str, Any]]:
    sql = (
        "SELECT user_id, nickname, content, created_at FROM messages "
        "WHERE group_id = ? AND created_at >= ? AND created_at < ?"
    )
    params: List[Any] = [int(group_id), int(start_ts), int(end_ts)]
    if user_id is not None:
        sql += " AND user_id = ?"
        params.append(int(user_id))
    sql += " ORDER BY created_at ASC"

    with _connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [
        {"user_id": r[0], "nickname": r[1], "content": r[2], "created_at": r[3]}
        for r in rows
    ]


def get_stats(group_id: int, start_ts: int, end_ts: int) -> Dict[str, Any]:
    """Compute exact message count, active users, top 5 speakers, and 24-hour distribution."""
    msgs = get_messages(group_id, start_ts, end_ts)
    total = len(msgs)
    user_counts: Dict[int, int] = {}
    user_names: Dict[int, str] = {}
    hourly = [0] * 24

    for m in msgs:
        uid = m["user_id"]
        user_counts[uid] = user_counts.get(uid, 0) + 1
        user_names[uid] = m["nickname"]
        hour = datetime.fromtimestamp(m["created_at"], tz=CN_TZ).hour
        hourly[hour] += 1

    top_users = sorted(user_counts.items(), key=lambda kv: kv[1], reverse=True)[:5]
    top_speakers = [
        {"user_id": uid, "nickname": user_names[uid], "count": cnt}
        for uid, cnt in top_users
    ]
    peak_hour = max(range(24), key=lambda h: hourly[h]) if total > 0 else 0
    max_hourly = max(hourly) if total > 0 else 1

    return {
        "total_messages": total,
        "active_users": len(user_counts),
        "top_speakers": top_speakers,
        "hourly": hourly,
        "max_hourly": max(max_hourly, 1),
        "peak_hour": peak_hour,
    }


def get_active_groups(start_ts: int, end_ts: int, min_messages: int = 1) -> List[int]:
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT group_id, COUNT(*) AS cnt FROM messages
            WHERE created_at >= ? AND created_at < ?
            GROUP BY group_id HAVING cnt >= ?
            """,
            (int(start_ts), int(end_ts), int(min_messages)),
        ).fetchall()
    return [int(r[0]) for r in rows]


def prune_old_messages(retention_days: int = config.RETENTION_DAYS) -> int:
    cutoff = int(time.time()) - retention_days * 86400
    with _connect() as conn:
        cur = conn.execute("DELETE FROM messages WHERE created_at < ?", (cutoff,))
        deleted = cur.rowcount
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
    return deleted


def strip_urls_for_wordcloud(text: str) -> str:
    return _URL_RE.sub("", text)
