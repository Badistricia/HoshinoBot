# -*- coding: utf-8 -*-
"""SQLite player profile and 6-choose-3 talent roll session store for remake v2."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set

DATA_DIR = Path(__file__).resolve().parent / "data"
DB_PATH = DATA_DIR / "player_state.db"
SESSION_TTL_SECONDS = 7 * 86400


def _connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    target = Path(db_path) if db_path is not None else DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def init_db(db_path: Optional[Path] = None) -> None:
    """Create tables and indexes if they do not exist, and run idempotent migrations."""
    with _connect(db_path) as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS players (
                group_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                talent_ids_json TEXT NOT NULL,
                daily_roll_date TEXT NOT NULL DEFAULT '',
                daily_roll_count INTEGER NOT NULL DEFAULT 0,
                tms INTEGER NOT NULL DEFAULT 0,
                best_score INTEGER NOT NULL DEFAULT 0,
                best_age INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL,
                player_name TEXT NOT NULL DEFAULT '',
                unlocked_achievements_json TEXT NOT NULL DEFAULT '[]',
                PRIMARY KEY (group_id, user_id)
            );

            CREATE TABLE IF NOT EXISTS roll_sessions (
                message_id INTEGER PRIMARY KEY,
                group_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                pool_talent_ids_json TEXT NOT NULL,
                created_at INTEGER NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_roll_sessions_created ON roll_sessions(created_at);
            """
        )
        existing_cols = {
            str(r["name"])
            for r in conn.execute("PRAGMA table_info(players)").fetchall()
        }
        if "player_name" not in existing_cols:
            conn.execute("ALTER TABLE players ADD COLUMN player_name TEXT NOT NULL DEFAULT ''")
        if "unlocked_achievements_json" not in existing_cols:
            conn.execute(
                "ALTER TABLE players ADD COLUMN unlocked_achievements_json TEXT NOT NULL DEFAULT '[]'"
            )


def _parse_int_list(raw_json: Any) -> List[int]:
    try:
        parsed = json.loads(raw_json)
        if not isinstance(parsed, list):
            return []
        result: List[int] = []
        seen: Set[int] = set()
        for item in parsed:
            try:
                val = int(item)
            except (TypeError, ValueError):
                continue
            if val not in seen:
                seen.add(val)
                result.append(val)
        return result
    except Exception:
        return []


def _row_to_player(row: sqlite3.Row) -> Dict[str, Any]:
    keys = set(row.keys())
    talent_ids = _parse_int_list(row["talent_ids_json"])
    unlocked_achievements = (
        _parse_int_list(row["unlocked_achievements_json"])
        if "unlocked_achievements_json" in keys
        else []
    )
    player_name = str(row["player_name"] or "") if "player_name" in keys else ""
    return {
        "group_id": int(row["group_id"]),
        "user_id": int(row["user_id"]),
        "player_name": player_name,
        "talent_ids": talent_ids,
        "daily_roll_date": str(row["daily_roll_date"] or ""),
        "daily_roll_count": int(row["daily_roll_count"]),
        "tms": int(row["tms"]),
        "best_score": int(row["best_score"]),
        "best_age": int(row["best_age"]),
        "unlocked_achievements": unlocked_achievements,
        "total_achievements": len(unlocked_achievements),
        "updated_at": int(row["updated_at"]),
    }


def get_or_create_player(
    group_id: int,
    user_id: int,
    default_talent_ids_fn: Callable[[], List[int]],
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Fetch player record or initialize one with 3 default talents."""
    gid = int(group_id)
    uid = int(user_id)
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM players WHERE group_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()
        if row is not None:
            player = _row_to_player(row)
            if len(player["talent_ids"]) == 3:
                return player
            # Repair invalid stored talent_ids
            repaired = [int(x) for x in default_talent_ids_fn()]
            now = int(time.time())
            conn.execute(
                "UPDATE players SET talent_ids_json = ?, updated_at = ? WHERE group_id = ? AND user_id = ?",
                (json.dumps(repaired), now, gid, uid),
            )
            player["talent_ids"] = repaired
            player["updated_at"] = now
            return player

        initial_ids = [int(x) for x in default_talent_ids_fn()]
        now = int(time.time())
        conn.execute(
            """
            INSERT OR IGNORE INTO players (
                group_id, user_id, talent_ids_json,
                daily_roll_date, daily_roll_count,
                tms, best_score, best_age, updated_at
            ) VALUES (?, ?, ?, '', 0, 0, 0, 0, ?)
            """,
            (gid, uid, json.dumps(initial_ids), now),
        )
        row = conn.execute(
            "SELECT * FROM players WHERE group_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()
        return _row_to_player(row)


def record_remake_run(
    group_id: int,
    user_id: int,
    today_str: str,
    sum_score: int,
    final_age: int,
    consume_roll: bool,
    daily_limit: int = 5,
    player_name: str = "",
    unlocked_ach_ids: Sequence[int] = (),
    db_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Atomically increment tms, update best records/achievements, and optionally consume 1 daily roll."""
    gid = int(group_id)
    uid = int(user_id)
    now = int(time.time())
    clean_name = str(player_name or "").strip()
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT daily_roll_date, daily_roll_count, tms, best_score, best_age, "
            "player_name, unlocked_achievements_json "
            "FROM players WHERE group_id = ? AND user_id = ?",
            (gid, uid),
        ).fetchone()
        if row is None:
            raise KeyError(f"Player ({gid}, {uid}) not found")

        prev_date = str(row["daily_roll_date"] or "")
        roll_count = int(row["daily_roll_count"]) if prev_date == today_str else 0
        consumed = False
        if consume_roll and roll_count < daily_limit:
            roll_count += 1
            consumed = True

        new_tms = int(row["tms"]) + 1
        new_best_score = max(int(row["best_score"]), int(sum_score))
        new_best_age = max(int(row["best_age"]), int(final_age))
        final_name = clean_name if clean_name else str(row["player_name"] or "")

        merged_ach = _parse_int_list(row["unlocked_achievements_json"])
        existing_set = set(merged_ach)
        newly_unlocked_ids: List[int] = []
        for raw_aid in unlocked_ach_ids or ():
            try:
                aid = int(raw_aid)
            except (TypeError, ValueError):
                continue
            if aid not in existing_set:
                existing_set.add(aid)
                merged_ach.append(aid)
                newly_unlocked_ids.append(aid)

        conn.execute(
            """
            UPDATE players
            SET daily_roll_date = ?,
                daily_roll_count = ?,
                tms = ?,
                best_score = ?,
                best_age = ?,
                player_name = ?,
                unlocked_achievements_json = ?,
                updated_at = ?
            WHERE group_id = ? AND user_id = ?
            """,
            (
                today_str,
                roll_count,
                new_tms,
                new_best_score,
                new_best_age,
                final_name,
                json.dumps(merged_ach),
                now,
                gid,
                uid,
            ),
        )
        conn.commit()
        return {
            "daily_roll_date": today_str,
            "daily_roll_count": roll_count,
            "tms": new_tms,
            "best_score": new_best_score,
            "best_age": new_best_age,
            "consumed": consumed,
            "player_name": final_name,
            "newly_unlocked_ids": newly_unlocked_ids,
            "unlocked_achievements": merged_ach,
            "total_achievements": len(merged_ach),
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_player_profile(
    group_id: int,
    user_id: int,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Fetch a player's persisted profile including unlocked achievements."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM players WHERE group_id = ? AND user_id = ?",
            (int(group_id), int(user_id)),
        ).fetchone()
        if row is None:
            return None
        player = _row_to_player(row)
        return {
            "group_id": player["group_id"],
            "user_id": player["user_id"],
            "player_name": player["player_name"],
            "tms": player["tms"],
            "best_score": player["best_score"],
            "best_age": player["best_age"],
            "talent_ids": player["talent_ids"],
            "unlocked_achievements": player["unlocked_achievements"],
            "total_achievements": player["total_achievements"],
        }


def get_group_leaderboard(
    group_id: int,
    sort_by: str = "score",
    limit: int = 10,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Return top players in a group sorted by best_score or unlocked achievement count."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM players WHERE group_id = ? AND tms > 0",
            (int(group_id),),
        ).fetchall()
    players = [_row_to_player(r) for r in rows]
    if sort_by == "achievements":
        players.sort(
            key=lambda p: (p["total_achievements"], p["best_score"], p["best_age"]),
            reverse=True,
        )
    else:
        players.sort(
            key=lambda p: (p["best_score"], p["total_achievements"], p["best_age"]),
            reverse=True,
        )
    return players[: max(1, int(limit))]


def save_roll_session(
    message_id: int,
    group_id: int,
    user_id: int,
    pool_talent_ids: List[int],
    db_path: Optional[Path] = None,
) -> None:
    """Persist a 6-talent roll session keyed by sent message_id and prune 7-day-old rows."""
    now = int(time.time())
    cutoff = now - SESSION_TTL_SECONDS
    ids = [int(x) for x in pool_talent_ids]
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO roll_sessions (
                message_id, group_id, user_id, pool_talent_ids_json, created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (int(message_id), int(group_id), int(user_id), json.dumps(ids), now),
        )
        conn.execute("DELETE FROM roll_sessions WHERE created_at < ?", (cutoff,))


def get_roll_session(
    message_id: int,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Retrieve a saved roll session by message_id."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM roll_sessions WHERE message_id = ?",
            (int(message_id),),
        ).fetchone()
        if row is None:
            return None
        try:
            raw_ids = json.loads(row["pool_talent_ids_json"])
            pool_ids = [int(x) for x in raw_ids] if isinstance(raw_ids, list) else []
        except Exception:
            pool_ids = []
        return {
            "message_id": int(row["message_id"]),
            "group_id": int(row["group_id"]),
            "user_id": int(row["user_id"]),
            "pool_talent_ids": pool_ids,
            "created_at": int(row["created_at"]),
        }


def update_player_talents(
    group_id: int,
    user_id: int,
    talent_ids: List[int],
    db_path: Optional[Path] = None,
) -> None:
    """Update a player's permanent 3 talents."""
    ids = [int(x) for x in talent_ids]
    now = int(time.time())
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE players SET talent_ids_json = ?, updated_at = ? WHERE group_id = ? AND user_id = ?",
            (json.dumps(ids), now, int(group_id), int(user_id)),
        )
