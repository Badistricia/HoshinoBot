"""SQLite WAL store for dailywife (group-isolated, UTC+8 daily key)."""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

CN_TZ = timezone(timedelta(hours=8))
DEFAULT_DB_PATH = Path(__file__).resolve().parent / "data" / "dailywife.db"


def today_date_key(now: Optional[datetime] = None) -> str:
    """Return current date string 'YYYY-MM-DD' in UTC+8."""
    dt = now.astimezone(CN_TZ) if now is not None else datetime.now(CN_TZ)
    return dt.strftime("%Y-%m-%d")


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
                CREATE TABLE IF NOT EXISTS daily_wives (
                    group_id INTEGER NOT NULL,
                    date_key TEXT NOT NULL,
                    user_id INTEGER NOT NULL,
                    wife_id INTEGER NOT NULL,
                    wife_name TEXT NOT NULL DEFAULT '',
                    swap_used INTEGER NOT NULL DEFAULT 0,
                    steal_used INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (group_id, date_key, user_id)
                )
                """
            )
            conn.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_daily_wives_group_date_wife
                ON daily_wives(group_id, date_key, wife_id)
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS opt_out (
                    group_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    created_at INTEGER NOT NULL,
                    PRIMARY KEY (group_id, user_id)
                )
                """
            )


def _row_to_record(row: tuple) -> Dict[str, Any]:
    return {
        "group_id": int(row[0]),
        "date_key": str(row[1]),
        "user_id": int(row[2]),
        "wife_id": int(row[3]),
        "wife_name": str(row[4]),
        "swap_used": int(row[5]),
        "steal_used": int(row[6]),
        "updated_at": int(row[7]),
    }


def get_user_record(
    group_id: int,
    user_id: int,
    date_key: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    dkey = date_key or today_date_key()
    with closing(_connect(db_path)) as conn:
        row = conn.execute(
            """
            SELECT group_id, date_key, user_id, wife_id, wife_name, swap_used, steal_used, updated_at
            FROM daily_wives
            WHERE group_id = ? AND date_key = ? AND user_id = ?
            """,
            (int(group_id), dkey, int(user_id)),
        ).fetchone()
    return _row_to_record(row) if row is not None else None


def get_user_wife(
    group_id: int,
    user_id: int,
    date_key: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    rec = get_user_record(group_id, user_id, date_key=date_key, db_path=db_path)
    if rec is None or rec["wife_id"] <= 0:
        return None
    return rec


def set_user_wife(
    group_id: int,
    user_id: int,
    wife_id: int,
    wife_name: str,
    date_key: Optional[str] = None,
    swap_used: Optional[int] = None,
    steal_used: Optional[int] = None,
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    gid = int(group_id)
    uid = int(user_id)
    wid = int(wife_id)
    wname = (wife_name or str(wid))[:64]
    dkey = date_key or today_date_key()
    now_ts = int(time.time())

    with closing(_connect(db_path)) as conn:
        with conn:
            existing = conn.execute(
                """
                SELECT swap_used, steal_used
                FROM daily_wives
                WHERE group_id = ? AND date_key = ? AND user_id = ?
                """,
                (gid, dkey, uid),
            ).fetchone()
            cur_swap = int(existing[0]) if existing else 0
            cur_steal = int(existing[1]) if existing else 0
            final_swap = cur_swap if swap_used is None else int(swap_used)
            final_steal = cur_steal if steal_used is None else int(steal_used)

            if existing is None:
                conn.execute(
                    """
                    INSERT INTO daily_wives
                        (group_id, date_key, user_id, wife_id, wife_name, swap_used, steal_used, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (gid, dkey, uid, wid, wname, final_swap, final_steal, now_ts),
                )
            else:
                conn.execute(
                    """
                    UPDATE daily_wives
                    SET wife_id = ?, wife_name = ?, swap_used = ?, steal_used = ?, updated_at = ?
                    WHERE group_id = ? AND date_key = ? AND user_id = ?
                    """,
                    (wid, wname, final_swap, final_steal, now_ts, gid, dkey, uid),
                )

    return {
        "group_id": gid,
        "date_key": dkey,
        "user_id": uid,
        "wife_id": wid,
        "wife_name": wname,
        "swap_used": final_swap,
        "steal_used": final_steal,
        "updated_at": now_ts,
    }


def mark_steal_used(
    group_id: int,
    user_id: int,
    date_key: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> None:
    gid = int(group_id)
    uid = int(user_id)
    dkey = date_key or today_date_key()
    now_ts = int(time.time())

    with closing(_connect(db_path)) as conn:
        with conn:
            existing = conn.execute(
                """
                SELECT swap_used
                FROM daily_wives
                WHERE group_id = ? AND date_key = ? AND user_id = ?
                """,
                (gid, dkey, uid),
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO daily_wives
                        (group_id, date_key, user_id, wife_id, wife_name, swap_used, steal_used, updated_at)
                    VALUES (?, ?, ?, 0, '', 0, 1, ?)
                    """,
                    (gid, dkey, uid, now_ts),
                )
            else:
                conn.execute(
                    """
                    UPDATE daily_wives
                    SET steal_used = 1, updated_at = ?
                    WHERE group_id = ? AND date_key = ? AND user_id = ?
                    """,
                    (now_ts, gid, dkey, uid),
                )


def steal_wife(
    group_id: int,
    thief_id: int,
    target_id: int,
    date_key: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Atomically transfer target's current wife to thief and mark thief's steal_used = 1."""
    gid = int(group_id)
    tid = int(thief_id)
    vid = int(target_id)
    dkey = date_key or today_date_key()
    now_ts = int(time.time())

    with closing(_connect(db_path)) as conn:
        with conn:
            target_row = conn.execute(
                """
                SELECT wife_id, wife_name
                FROM daily_wives
                WHERE group_id = ? AND date_key = ? AND user_id = ?
                """,
                (gid, dkey, vid),
            ).fetchone()
            if target_row is None or int(target_row[0]) <= 0:
                return None

            stolen_id = int(target_row[0])
            stolen_name = str(target_row[1])

            thief_row = conn.execute(
                """
                SELECT swap_used
                FROM daily_wives
                WHERE group_id = ? AND date_key = ? AND user_id = ?
                """,
                (gid, dkey, tid),
            ).fetchone()
            thief_swap = int(thief_row[0]) if thief_row else 0

            if thief_row is None:
                conn.execute(
                    """
                    INSERT INTO daily_wives
                        (group_id, date_key, user_id, wife_id, wife_name, swap_used, steal_used, updated_at)
                    VALUES (?, ?, ?, ?, ?, 0, 1, ?)
                    """,
                    (gid, dkey, tid, stolen_id, stolen_name, now_ts),
                )
            else:
                conn.execute(
                    """
                    UPDATE daily_wives
                    SET wife_id = ?, wife_name = ?, steal_used = 1, updated_at = ?
                    WHERE group_id = ? AND date_key = ? AND user_id = ?
                    """,
                    (stolen_id, stolen_name, now_ts, gid, dkey, tid),
                )

            conn.execute(
                """
                UPDATE daily_wives
                SET wife_id = 0, wife_name = '', updated_at = ?
                WHERE group_id = ? AND date_key = ? AND user_id = ?
                """,
                (now_ts, gid, dkey, vid),
            )

    return {
        "group_id": gid,
        "date_key": dkey,
        "user_id": tid,
        "wife_id": stolen_id,
        "wife_name": stolen_name,
        "swap_used": thief_swap,
        "steal_used": 1,
        "updated_at": now_ts,
    }


def get_taken_wives(
    group_id: int,
    date_key: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> Set[int]:
    dkey = date_key or today_date_key()
    with closing(_connect(db_path)) as conn:
        rows = conn.execute(
            """
            SELECT wife_id
            FROM daily_wives
            WHERE group_id = ? AND date_key = ? AND wife_id > 0
            """,
            (int(group_id), dkey),
        ).fetchall()
    return {int(r[0]) for r in rows}


def get_claimers_of_wife(
    group_id: int,
    wife_id: int,
    date_key: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> List[int]:
    dkey = date_key or today_date_key()
    with closing(_connect(db_path)) as conn:
        rows = conn.execute(
            """
            SELECT user_id
            FROM daily_wives
            WHERE group_id = ? AND date_key = ? AND wife_id = ?
            ORDER BY updated_at ASC
            """,
            (int(group_id), dkey, int(wife_id)),
        ).fetchall()
    return [int(r[0]) for r in rows]


def set_opt_out(
    group_id: int,
    user_id: int,
    db_path: Optional[Path] = None,
) -> bool:
    gid = int(group_id)
    uid = int(user_id)
    now_ts = int(time.time())
    with closing(_connect(db_path)) as conn:
        with conn:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO opt_out (group_id, user_id, created_at)
                VALUES (?, ?, ?)
                """,
                (gid, uid, now_ts),
            )
            return cur.rowcount > 0


def clear_opt_out(
    group_id: int,
    user_id: int,
    db_path: Optional[Path] = None,
) -> bool:
    gid = int(group_id)
    uid = int(user_id)
    with closing(_connect(db_path)) as conn:
        with conn:
            cur = conn.execute(
                """
                DELETE FROM opt_out
                WHERE group_id = ? AND user_id = ?
                """,
                (gid, uid),
            )
            return cur.rowcount > 0


def get_opt_out_users(
    group_id: int,
    db_path: Optional[Path] = None,
) -> Set[int]:
    with closing(_connect(db_path)) as conn:
        rows = conn.execute(
            """
            SELECT user_id
            FROM opt_out
            WHERE group_id = ?
            """,
            (int(group_id),),
        ).fetchall()
    return {int(r[0]) for r in rows}


def is_opted_out(
    group_id: int,
    user_id: int,
    db_path: Optional[Path] = None,
) -> bool:
    with closing(_connect(db_path)) as conn:
        row = conn.execute(
            """
            SELECT 1
            FROM opt_out
            WHERE group_id = ? AND user_id = ?
            """,
            (int(group_id), int(user_id)),
        ).fetchone()
    return row is not None
