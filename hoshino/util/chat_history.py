"""Global shared SQLite WAL chat history store for HoshinoBot plugins."""
from __future__ import annotations

import re
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

CN_TZ = timezone(timedelta(hours=8))

DEFAULT_DB_PATH = (
    Path(__file__).resolve().parent.parent
    / "modules"
    / "dailySum"
    / "data"
    / "chat_history.db"
)
DEFAULT_RETENTION_DAYS = 30
MEME_RETENTION_DAYS = 7
MAX_MEMES_PER_USER = 25

_CQ_NESTED_RE = re.compile(r"\[CQ:[a-zA-Z0-9_-]+(?:,(?:[^\[\]]|\[[^\]]*\])*)?\]")
_CQ_RESIDUE_RE = re.compile(
    r",?(?:file|url|sub_type|file_size|summary|cache|proxy|timeout)=[^\s\]]+\]?"
)
_URL_RE = re.compile(r"https?://\S+")


def clean_message_text(raw: str) -> str:
    """Strip CQ codes (including nested brackets like summary=[动画表情]) and collapse whitespace."""
    text = raw or ""
    text = _CQ_NESTED_RE.sub("", text)
    text = _CQ_RESIDUE_RE.sub("", text)
    text = " ".join(text.split()).strip()
    return text


def _connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    resolved = Path(db_path) if db_path is not None else DEFAULT_DB_PATH
    resolved.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(resolved), timeout=10.0)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def init_db(db_path: Optional[Path] = None) -> None:
    with closing(_connect(db_path)) as conn:
        with conn:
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
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_activity (
                    group_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    nickname TEXT NOT NULL DEFAULT '',
                    last_active_at INTEGER NOT NULL DEFAULT 0,
                    msg_count_total INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (group_id, user_id)
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_user_activity_group_time ON user_activity(group_id, last_active_at)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS recent_memes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    group_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    url TEXT NOT NULL,
                    created_at INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_recent_memes_group_user_time ON recent_memes(group_id, user_id, created_at)"
            )


def record_message(
    group_id: int,
    user_id: int,
    nickname: str,
    raw_content: str,
    created_at: Optional[int] = None,
    db_path: Optional[Path] = None,
) -> bool:
    text = clean_message_text(raw_content)
    if not text:
        return False
    ts = int(created_at if created_at is not None else time.time())
    with closing(_connect(db_path)) as conn:
        with conn:
            conn.execute(
                "INSERT INTO messages (group_id, user_id, nickname, content, created_at) VALUES (?, ?, ?, ?, ?)",
                (int(group_id), int(user_id), (nickname or str(user_id))[:64], text[:1000], ts),
            )
    return True


def touch_user_activity(
    group_id: int,
    user_id: int,
    nickname: str,
    ts: Optional[int] = None,
    db_path: Optional[Path] = None,
) -> None:
    now_ts = int(ts if ts is not None else time.time())
    safe_nick = (nickname or str(user_id))[:64]
    with closing(_connect(db_path)) as conn:
        with conn:
            conn.execute(
                """
                INSERT INTO user_activity (group_id, user_id, nickname, last_active_at, msg_count_total)
                VALUES (?, ?, ?, ?, 1)
                ON CONFLICT(group_id, user_id) DO UPDATE SET
                    nickname = CASE WHEN excluded.nickname != '' THEN excluded.nickname ELSE user_activity.nickname END,
                    last_active_at = MAX(user_activity.last_active_at, excluded.last_active_at),
                    msg_count_total = user_activity.msg_count_total + 1
                """,
                (int(group_id), int(user_id), safe_nick, now_ts),
            )


def record_meme(
    group_id: int,
    user_id: int,
    url: str,
    created_at: Optional[int] = None,
    db_path: Optional[Path] = None,
) -> bool:
    clean_url = (url or "").strip()
    if not clean_url.lower().startswith(("http://", "https://")):
        return False
    ts = int(created_at if created_at is not None else time.time())
    gid = int(group_id)
    uid = int(user_id)
    with closing(_connect(db_path)) as conn:
        with conn:
            conn.execute(
                "INSERT INTO recent_memes (group_id, user_id, url, created_at) VALUES (?, ?, ?, ?)",
                (gid, uid, clean_url[:2048], ts),
            )
            conn.execute(
                """
                DELETE FROM recent_memes
                WHERE group_id = ? AND user_id = ?
                  AND id NOT IN (
                      SELECT id FROM recent_memes
                      WHERE group_id = ? AND user_id = ?
                      ORDER BY created_at DESC, id DESC
                      LIMIT ?
                  )
                """,
                (gid, uid, gid, uid, MAX_MEMES_PER_USER),
            )
    return True


def day_range_ts(day_offset: int = 0) -> Tuple[int, int, str]:
    """Return (start_ts, end_ts, 'YYYY-MM-DD') for today (0) or yesterday (1) in Asia/Shanghai."""
    now_cn = datetime.now(CN_TZ)
    target = (now_cn - timedelta(days=day_offset)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    start_ts = int(target.timestamp())
    end_ts = int((target + timedelta(days=1)).timestamp())
    return start_ts, end_ts, target.strftime("%Y-%m-%d")


def week_range_ts() -> Tuple[int, int, str]:
    """Return (start_ts, end_ts, 'MM-DD ~ MM-DD') for the past 7 days in Asia/Shanghai."""
    now_cn = datetime.now(CN_TZ)
    start_dt = (now_cn - timedelta(days=6)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    end_dt = now_cn + timedelta(seconds=1)
    label = f"{start_dt.strftime('%m-%d')} ~ {now_cn.strftime('%m-%d')}"
    return int(start_dt.timestamp()), int(end_dt.timestamp()), label


def get_messages(
    group_id: int,
    start_ts: int,
    end_ts: int,
    user_id: Optional[int] = None,
    db_path: Optional[Path] = None,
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

    with closing(_connect(db_path)) as conn:
        rows = conn.execute(sql, params).fetchall()
    return [
        {"user_id": r[0], "nickname": r[1], "content": r[2], "created_at": r[3]}
        for r in rows
    ]


def get_stats(
    group_id: int,
    start_ts: int,
    end_ts: int,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Compute exact message count, active users, top 5 speakers, and 24-hour distribution."""
    msgs = get_messages(group_id, start_ts, end_ts, db_path=db_path)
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


def get_active_groups(
    start_ts: int,
    end_ts: int,
    min_messages: int = 1,
    db_path: Optional[Path] = None,
) -> List[int]:
    with closing(_connect(db_path)) as conn:
        rows = conn.execute(
            """
            SELECT group_id, COUNT(*) AS cnt FROM messages
            WHERE created_at >= ? AND created_at < ?
            GROUP BY group_id HAVING cnt >= ?
            """,
            (int(start_ts), int(end_ts), int(min_messages)),
        ).fetchall()
    return [int(r[0]) for r in rows]


def get_active_users(
    group_id: int,
    hours: int = 24,
    min_messages: int = 1,
    limit: int = 30,
    exclude_user_ids: Sequence[int] = (),
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    cutoff = int(time.time()) - max(int(hours), 0) * 3600
    excluded = {int(uid) for uid in exclude_user_ids}
    gid = int(group_id)

    users: Dict[int, Dict[str, Any]] = {}
    with closing(_connect(db_path)) as conn:
        msg_rows = conn.execute(
            """
            SELECT user_id, nickname, created_at
            FROM messages
            WHERE group_id = ? AND created_at >= ?
            ORDER BY created_at ASC, id ASC
            """,
            (gid, cutoff),
        ).fetchall()
        for uid_raw, nick, ts in msg_rows:
            uid = int(uid_raw)
            if uid in excluded:
                continue
            entry = users.get(uid)
            if entry is None:
                users[uid] = {
                    "user_id": uid,
                    "nickname": nick or str(uid),
                    "msg_count": 1,
                    "last_active_at": int(ts),
                }
            else:
                entry["msg_count"] += 1
                if nick:
                    entry["nickname"] = nick
                if int(ts) > entry["last_active_at"]:
                    entry["last_active_at"] = int(ts)

        act_rows = conn.execute(
            """
            SELECT user_id, nickname, last_active_at
            FROM user_activity
            WHERE group_id = ? AND last_active_at >= ?
            """,
            (gid, cutoff),
        ).fetchall()
        for uid_raw, nick, ts in act_rows:
            uid = int(uid_raw)
            if uid in excluded:
                continue
            act_ts = int(ts)
            entry = users.get(uid)
            if entry is None:
                users[uid] = {
                    "user_id": uid,
                    "nickname": nick or str(uid),
                    "msg_count": 1,
                    "last_active_at": act_ts,
                }
            else:
                if act_ts >= entry["last_active_at"]:
                    entry["last_active_at"] = act_ts
                    if nick:
                        entry["nickname"] = nick
                elif not entry["nickname"] and nick:
                    entry["nickname"] = nick

    filtered = [u for u in users.values() if u["msg_count"] >= int(min_messages)]
    filtered.sort(key=lambda u: (u["msg_count"], u["last_active_at"]), reverse=True)
    return filtered[: max(int(limit), 0)]


def get_user_recent_messages(
    group_id: int,
    user_id: int,
    hours: int = 168,
    limit: int = 40,
    min_len: int = 2,
    max_len: int = 40,
    db_path: Optional[Path] = None,
) -> List[str]:
    cutoff = int(time.time()) - max(int(hours), 0) * 3600
    max_items = max(int(limit), 0)
    if max_items == 0:
        return []

    with closing(_connect(db_path)) as conn:
        rows = conn.execute(
            """
            SELECT content
            FROM messages
            WHERE group_id = ? AND user_id = ? AND created_at >= ?
            ORDER BY created_at DESC, id DESC
            """,
            (int(group_id), int(user_id), cutoff),
        ).fetchall()

    seen = set()
    result: List[str] = []
    for (raw_content,) in rows:
        cleaned = " ".join(_URL_RE.sub("", raw_content or "").split()).strip()
        if not cleaned or len(cleaned) < min_len or len(cleaned) > max_len:
            continue
        if cleaned in seen:
            continue
        seen.add(cleaned)
        result.append(cleaned)
        if len(result) >= max_items:
            break
    return result


def get_user_recent_memes(
    group_id: int,
    user_id: int,
    hours: int = 168,
    limit: int = 15,
    db_path: Optional[Path] = None,
) -> List[str]:
    cutoff = int(time.time()) - max(int(hours), 0) * 3600
    max_items = max(int(limit), 0)
    if max_items == 0:
        return []

    with closing(_connect(db_path)) as conn:
        rows = conn.execute(
            """
            SELECT url
            FROM recent_memes
            WHERE group_id = ? AND user_id = ? AND created_at >= ?
            ORDER BY created_at DESC, id DESC
            """,
            (int(group_id), int(user_id), cutoff),
        ).fetchall()

    seen = set()
    result: List[str] = []
    for (url,) in rows:
        if not url or url in seen:
            continue
        seen.add(url)
        result.append(url)
        if len(result) >= max_items:
            break
    return result


def is_group_hot(
    group_id: int,
    minutes: int = 15,
    min_messages: int = 3,
    db_path: Optional[Path] = None,
) -> bool:
    cutoff = int(time.time()) - max(int(minutes), 0) * 60
    gid = int(group_id)
    with closing(_connect(db_path)) as conn:
        msg_cnt = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE group_id = ? AND created_at >= ?",
            (gid, cutoff),
        ).fetchone()[0]
        if msg_cnt >= min_messages:
            return True
        meme_cnt = conn.execute(
            "SELECT COUNT(*) FROM recent_memes WHERE group_id = ? AND created_at >= ?",
            (gid, cutoff),
        ).fetchone()[0]
        if msg_cnt + meme_cnt >= min_messages:
            return True
        act_cnt = conn.execute(
            "SELECT COUNT(*) FROM user_activity WHERE group_id = ? AND last_active_at >= ?",
            (gid, cutoff),
        ).fetchone()[0]
        return act_cnt >= min_messages


def get_user_activity_summary(
    group_id: int,
    user_id: int,
    days: int = 7,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    cutoff = int(time.time()) - max(int(days), 0) * 86400
    gid = int(group_id)
    uid = int(user_id)
    hourly = [0] * 24
    last_active_at = 0

    with closing(_connect(db_path)) as conn:
        msg_rows = conn.execute(
            """
            SELECT created_at
            FROM messages
            WHERE group_id = ? AND user_id = ? AND created_at >= ?
            """,
            (gid, uid, cutoff),
        ).fetchall()
        for (ts_raw,) in msg_rows:
            ts = int(ts_raw)
            if ts > last_active_at:
                last_active_at = ts
            hour = datetime.fromtimestamp(ts, tz=CN_TZ).hour
            hourly[hour] += 1

        act_row = conn.execute(
            "SELECT last_active_at FROM user_activity WHERE group_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()
        if act_row and int(act_row[0]) > last_active_at:
            last_active_at = int(act_row[0])

    msg_count = len(msg_rows)
    peak_hour: Optional[int] = (
        max(range(24), key=lambda h: hourly[h]) if msg_count > 0 else None
    )
    return {
        "msg_count": msg_count,
        "last_active_at": last_active_at,
        "peak_hour": peak_hour,
    }


def prune_old_messages(
    retention_days: int = DEFAULT_RETENTION_DAYS,
    db_path: Optional[Path] = None,
) -> int:
    now = int(time.time())
    msg_cutoff = now - int(retention_days) * 86400
    meme_cutoff = now - MEME_RETENTION_DAYS * 86400
    with closing(_connect(db_path)) as conn:
        with conn:
            cur = conn.execute("DELETE FROM messages WHERE created_at < ?", (msg_cutoff,))
            deleted = cur.rowcount
            conn.execute("DELETE FROM recent_memes WHERE created_at < ?", (meme_cutoff,))
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
    return deleted


def strip_urls_for_wordcloud(text: str) -> str:
    return _URL_RE.sub("", text)
