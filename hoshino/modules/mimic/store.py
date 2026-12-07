import json
import os
import random
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional, Set

DATA_DIR = os.path.join(os.path.dirname(__file__), "data")
DEFAULT_DB_PATH = os.path.join(DATA_DIR, "mimic.db")

_lock = threading.RLock()


def _resolve_path(db_path: Optional[str] = None) -> str:
    path = db_path or DEFAULT_DB_PATH
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    return path


def _connect(db_path: Optional[str] = None) -> sqlite3.Connection:
    path = _resolve_path(db_path)
    conn = sqlite3.connect(path, timeout=15.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    return conn


def init_db(db_path: Optional[str] = None) -> None:
    with _lock:
        conn = _connect(db_path)
        try:
            with conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS active_state (
                        id INTEGER PRIMARY KEY CHECK (id = 1),
                        is_active INTEGER NOT NULL DEFAULT 0,
                        group_id INTEGER NOT NULL DEFAULT 0,
                        target_user_id INTEGER NOT NULL DEFAULT 0,
                        target_name TEXT NOT NULL DEFAULT '',
                        original_card TEXT NOT NULL DEFAULT '',
                        started_at INTEGER NOT NULL DEFAULT 0,
                        expires_at INTEGER NOT NULL DEFAULT 0,
                        mimic_replies_used INTEGER NOT NULL DEFAULT 0,
                        last_mimic_reply_at INTEGER NOT NULL DEFAULT 0,
                        last_taunt_at INTEGER NOT NULL DEFAULT 0,
                        caught_count INTEGER NOT NULL DEFAULT 0,
                        next_roam_at INTEGER NOT NULL DEFAULT 0,
                        roam_used INTEGER NOT NULL DEFAULT 0,
                        used_roam_texts_json TEXT NOT NULL DEFAULT '[]'
                    );

                    INSERT OR IGNORE INTO active_state (id, is_active) VALUES (1, 0);

                    CREATE TABLE IF NOT EXISTS daily_stats (
                        date_str TEXT PRIMARY KEY,
                        auto_count INTEGER NOT NULL DEFAULT 0,
                        last_auto_at INTEGER NOT NULL DEFAULT 0
                    );

                    CREATE TABLE IF NOT EXISTS activity (
                        group_id INTEGER NOT NULL,
                        user_id INTEGER NOT NULL,
                        user_name TEXT NOT NULL DEFAULT '',
                        last_active_at INTEGER NOT NULL DEFAULT 0,
                        msg_count INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY (group_id, user_id)
                    );

                    CREATE TABLE IF NOT EXISTS history (
                        group_id INTEGER NOT NULL,
                        user_id INTEGER NOT NULL,
                        last_mimicked_at INTEGER NOT NULL DEFAULT 0,
                        mimic_count INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY (group_id, user_id)
                    );

                    CREATE TABLE IF NOT EXISTS shield (
                        group_id INTEGER NOT NULL,
                        user_id INTEGER NOT NULL,
                        created_at INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY (group_id, user_id)
                    );

                    CREATE TABLE IF NOT EXISTS group_init (
                        group_id INTEGER PRIMARY KEY,
                        first_enabled_at INTEGER NOT NULL DEFAULT 0,
                        initial_triggered INTEGER NOT NULL DEFAULT 0
                    );
                    """
                )
                existing_cols = {
                    row["name"]
                    for row in conn.execute("PRAGMA table_info(active_state)").fetchall()
                }
                migrations = [
                    ("caught_count", "INTEGER NOT NULL DEFAULT 0"),
                    ("next_roam_at", "INTEGER NOT NULL DEFAULT 0"),
                    ("roam_used", "INTEGER NOT NULL DEFAULT 0"),
                    ("used_roam_texts_json", "TEXT NOT NULL DEFAULT '[]'"),
                ]
                for col_name, col_def in migrations:
                    if col_name not in existing_cols:
                        conn.execute(
                            f"ALTER TABLE active_state ADD COLUMN {col_name} {col_def}"
                        )
        finally:
            conn.close()


def get_active_state(db_path: Optional[str] = None) -> Dict[str, Any]:
    with _lock:
        conn = _connect(db_path)
        try:
            row = conn.execute("SELECT * FROM active_state WHERE id = 1").fetchone()
            if row is None:
                return {
                    "id": 1,
                    "is_active": 0,
                    "group_id": 0,
                    "target_user_id": 0,
                    "target_name": "",
                    "original_card": "",
                    "started_at": 0,
                    "expires_at": 0,
                    "mimic_replies_used": 0,
                    "last_mimic_reply_at": 0,
                    "last_taunt_at": 0,
                    "caught_count": 0,
                    "next_roam_at": 0,
                    "roam_used": 0,
                    "used_roam_texts_json": "[]",
                }
            return dict(row)
        finally:
            conn.close()


def set_active_state(
    group_id: int,
    target_user_id: int,
    target_name: str,
    original_card: str,
    started_at: int,
    expires_at: int,
    next_roam_at: Optional[int] = None,
    db_path: Optional[str] = None,
) -> None:
    roam_ts = (
        int(next_roam_at)
        if next_roam_at is not None
        else int(started_at) + random.randint(300, 600)
    )
    with _lock:
        conn = _connect(db_path)
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO active_state (
                        id, is_active, group_id, target_user_id, target_name,
                        original_card, started_at, expires_at,
                        mimic_replies_used, last_mimic_reply_at, last_taunt_at,
                        caught_count, next_roam_at, roam_used, used_roam_texts_json
                    ) VALUES (1, 1, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0, ?, 0, '[]')
                    ON CONFLICT(id) DO UPDATE SET
                        is_active = 1,
                        group_id = excluded.group_id,
                        target_user_id = excluded.target_user_id,
                        target_name = excluded.target_name,
                        original_card = excluded.original_card,
                        started_at = excluded.started_at,
                        expires_at = excluded.expires_at,
                        mimic_replies_used = 0,
                        last_mimic_reply_at = 0,
                        last_taunt_at = 0,
                        caught_count = 0,
                        next_roam_at = excluded.next_roam_at,
                        roam_used = 0,
                        used_roam_texts_json = '[]'
                    """,
                    (
                        int(group_id),
                        int(target_user_id),
                        str(target_name),
                        str(original_card),
                        int(started_at),
                        int(expires_at),
                        roam_ts,
                    ),
                )
        finally:
            conn.close()


def clear_active_state(db_path: Optional[str] = None) -> None:
    with _lock:
        conn = _connect(db_path)
        try:
            with conn:
                conn.execute(
                    """
                    UPDATE active_state
                    SET is_active = 0,
                        group_id = 0,
                        target_user_id = 0,
                        target_name = '',
                        original_card = '',
                        started_at = 0,
                        expires_at = 0,
                        mimic_replies_used = 0,
                        last_mimic_reply_at = 0,
                        last_taunt_at = 0,
                        caught_count = 0,
                        next_roam_at = 0,
                        roam_used = 0,
                        used_roam_texts_json = '[]'
                    WHERE id = 1
                    """
                )
        finally:
            conn.close()


def increment_mimic_reply(now_ts: int, db_path: Optional[str] = None) -> None:
    with _lock:
        conn = _connect(db_path)
        try:
            with conn:
                conn.execute(
                    """
                    UPDATE active_state
                    SET mimic_replies_used = mimic_replies_used + 1,
                        last_mimic_reply_at = ?
                    WHERE id = 1
                    """,
                    (int(now_ts),),
                )
        finally:
            conn.close()


def touch_taunt(now_ts: int, db_path: Optional[str] = None) -> None:
    with _lock:
        conn = _connect(db_path)
        try:
            with conn:
                conn.execute(
                    "UPDATE active_state SET last_taunt_at = ? WHERE id = 1",
                    (int(now_ts),),
                )
        finally:
            conn.close()


def increment_caught_count(db_path: Optional[str] = None) -> int:
    with _lock:
        conn = _connect(db_path)
        try:
            with conn:
                conn.execute(
                    "UPDATE active_state SET caught_count = caught_count + 1 WHERE id = 1"
                )
                row = conn.execute(
                    "SELECT caught_count FROM active_state WHERE id = 1"
                ).fetchone()
                return int(row["caught_count"]) if row is not None else 0
        finally:
            conn.close()


def record_roam_sent(
    next_roam_at: int,
    used_text: Optional[str] = None,
    db_path: Optional[str] = None,
    increment_count: bool = True,
) -> None:
    with _lock:
        conn = _connect(db_path)
        try:
            with conn:
                row = conn.execute(
                    "SELECT used_roam_texts_json FROM active_state WHERE id = 1"
                ).fetchone()
                used_list: List[str] = []
                if row is not None:
                    try:
                        parsed = json.loads(row["used_roam_texts_json"] or "[]")
                        if isinstance(parsed, list):
                            used_list = [str(x) for x in parsed]
                    except Exception:
                        used_list = []

                if used_text is not None:
                    cleaned = str(used_text).strip()
                    if cleaned and cleaned not in used_list:
                        used_list.append(cleaned)

                inc = 1 if increment_count else 0
                conn.execute(
                    """
                    UPDATE active_state
                    SET roam_used = roam_used + ?,
                        next_roam_at = ?,
                        used_roam_texts_json = ?
                    WHERE id = 1
                    """,
                    (
                        inc,
                        int(next_roam_at),
                        json.dumps(used_list, ensure_ascii=False),
                    ),
                )
        finally:
            conn.close()


def get_daily_stats(date_str: str, db_path: Optional[str] = None) -> Dict[str, Any]:
    with _lock:
        conn = _connect(db_path)
        try:
            row = conn.execute(
                "SELECT date_str, auto_count, last_auto_at FROM daily_stats WHERE date_str = ?",
                (date_str,),
            ).fetchone()
            if row is None:
                return {"date_str": date_str, "auto_count": 0, "last_auto_at": 0}
            return dict(row)
        finally:
            conn.close()


def record_auto_trigger(
    date_str: str, now_ts: int, db_path: Optional[str] = None
) -> None:
    with _lock:
        conn = _connect(db_path)
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO daily_stats (date_str, auto_count, last_auto_at)
                    VALUES (?, 1, ?)
                    ON CONFLICT(date_str) DO UPDATE SET
                        auto_count = auto_count + 1,
                        last_auto_at = excluded.last_auto_at
                    """,
                    (date_str, int(now_ts)),
                )
        finally:
            conn.close()


def touch_activity(
    group_id: int,
    user_id: int,
    user_name: str,
    now_ts: int,
    db_path: Optional[str] = None,
) -> None:
    with _lock:
        conn = _connect(db_path)
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO activity (group_id, user_id, user_name, last_active_at, msg_count)
                    VALUES (?, ?, ?, ?, 1)
                    ON CONFLICT(group_id, user_id) DO UPDATE SET
                        user_name = CASE WHEN excluded.user_name != '' THEN excluded.user_name ELSE activity.user_name END,
                        last_active_at = excluded.last_active_at,
                        msg_count = msg_count + 1
                    """,
                    (int(group_id), int(user_id), str(user_name or ""), int(now_ts)),
                )
        finally:
            conn.close()


def get_recent_active_users(
    group_id: int, since_ts: int, db_path: Optional[str] = None
) -> List[Dict[str, Any]]:
    with _lock:
        conn = _connect(db_path)
        try:
            rows = conn.execute(
                """
                SELECT group_id, user_id, user_name, last_active_at, msg_count
                FROM activity
                WHERE group_id = ? AND last_active_at >= ?
                ORDER BY last_active_at DESC
                """,
                (int(group_id), int(since_ts)),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def get_recent_mimicked_users(
    group_id: int, since_ts: int, db_path: Optional[str] = None
) -> Set[int]:
    with _lock:
        conn = _connect(db_path)
        try:
            rows = conn.execute(
                """
                SELECT user_id
                FROM history
                WHERE group_id = ? AND last_mimicked_at >= ?
                """,
                (int(group_id), int(since_ts)),
            ).fetchall()
            return {int(r["user_id"]) for r in rows}
        finally:
            conn.close()


def record_mimic_history(
    group_id: int, user_id: int, now_ts: int, db_path: Optional[str] = None
) -> None:
    with _lock:
        conn = _connect(db_path)
        try:
            with conn:
                conn.execute(
                    """
                    INSERT INTO history (group_id, user_id, last_mimicked_at, mimic_count)
                    VALUES (?, ?, ?, 1)
                    ON CONFLICT(group_id, user_id) DO UPDATE SET
                        last_mimicked_at = excluded.last_mimicked_at,
                        mimic_count = mimic_count + 1
                    """,
                    (int(group_id), int(user_id), int(now_ts)),
                )
        finally:
            conn.close()


def toggle_shield(
    group_id: int,
    user_id: int,
    now_ts: Optional[int] = None,
    db_path: Optional[str] = None,
) -> bool:
    ts = int(now_ts) if now_ts is not None else int(time.time())
    with _lock:
        conn = _connect(db_path)
        try:
            with conn:
                row = conn.execute(
                    "SELECT 1 FROM shield WHERE group_id = ? AND user_id = ?",
                    (int(group_id), int(user_id)),
                ).fetchone()
                if row is not None:
                    conn.execute(
                        "DELETE FROM shield WHERE group_id = ? AND user_id = ?",
                        (int(group_id), int(user_id)),
                    )
                    return False
                conn.execute(
                    "INSERT INTO shield (group_id, user_id, created_at) VALUES (?, ?, ?)",
                    (int(group_id), int(user_id), ts),
                )
                return True
        finally:
            conn.close()


def get_shielded_users(group_id: int, db_path: Optional[str] = None) -> Set[int]:
    with _lock:
        conn = _connect(db_path)
        try:
            rows = conn.execute(
                "SELECT user_id FROM shield WHERE group_id = ?",
                (int(group_id),),
            ).fetchall()
            return {int(r["user_id"]) for r in rows}
        finally:
            conn.close()


def get_group_init(
    group_id: int, db_path: Optional[str] = None
) -> Optional[Dict[str, Any]]:
    with _lock:
        conn = _connect(db_path)
        try:
            row = conn.execute(
                "SELECT group_id, first_enabled_at, initial_triggered FROM group_init WHERE group_id = ?",
                (int(group_id),),
            ).fetchone()
            return dict(row) if row is not None else None
        finally:
            conn.close()


def get_all_group_inits(db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    with _lock:
        conn = _connect(db_path)
        try:
            rows = conn.execute(
                "SELECT group_id, first_enabled_at, initial_triggered FROM group_init"
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def ensure_group_init(
    group_id: int, now_ts: int, db_path: Optional[str] = None
) -> Dict[str, Any]:
    with _lock:
        conn = _connect(db_path)
        try:
            with conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO group_init (group_id, first_enabled_at, initial_triggered)
                    VALUES (?, ?, 0)
                    """,
                    (int(group_id), int(now_ts)),
                )
            row = conn.execute(
                "SELECT group_id, first_enabled_at, initial_triggered FROM group_init WHERE group_id = ?",
                (int(group_id),),
            ).fetchone()
            return dict(row)
        finally:
            conn.close()


def mark_group_initial_triggered(
    group_id: int, db_path: Optional[str] = None
) -> None:
    with _lock:
        conn = _connect(db_path)
        try:
            with conn:
                conn.execute(
                    "UPDATE group_init SET initial_triggered = 1 WHERE group_id = ?",
                    (int(group_id),),
                )
        finally:
            conn.close()


def remove_group_init(group_id: int, db_path: Optional[str] = None) -> None:
    with _lock:
        conn = _connect(db_path)
        try:
            with conn:
                conn.execute(
                    "DELETE FROM group_init WHERE group_id = ?",
                    (int(group_id),),
                )
        finally:
            conn.close()
