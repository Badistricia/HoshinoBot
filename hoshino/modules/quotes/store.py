"""SQLite WAL store for HoshinoBot group quotes (入典语录库)."""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

DB_PATH = Path(__file__).resolve().parent / "data" / "quotes.db"


def _connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    target = db_path or DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def init_db(db_path: Optional[Path] = None) -> None:
    """Create the quotes table and index if they do not exist."""
    with _connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS quotes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_id INTEGER NOT NULL,
                author_id INTEGER NOT NULL,
                author_name TEXT NOT NULL,
                content TEXT NOT NULL,
                saver_id INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_quotes_group_author ON quotes(group_id, author_id)"
        )


def add_quote(
    group_id: int,
    author_id: int,
    author_name: str,
    content: str,
    saver_id: int,
    created_at: Optional[int] = None,
    db_path: Optional[Path] = None,
) -> int:
    """Insert a new quote and return its auto-incremented ID."""
    ts = int(created_at if created_at is not None else time.time())
    clean_name = (author_name or str(author_id)).strip()[:64]
    clean_content = content.strip()
    with _connect(db_path) as conn:
        cur = conn.execute(
            """
            INSERT INTO quotes (group_id, author_id, author_name, content, saver_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (int(group_id), int(author_id), clean_name, clean_content, int(saver_id), ts),
        )
        return int(cur.lastrowid)


def get_random_quote(
    group_id: int,
    author_id: Optional[int] = None,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Return a random quote for the group, optionally filtered by author_id."""
    with _connect(db_path) as conn:
        if author_id is not None:
            row = conn.execute(
                """
                SELECT id, group_id, author_id, author_name, content, saver_id, created_at
                FROM quotes
                WHERE group_id = ? AND author_id = ?
                ORDER BY RANDOM()
                LIMIT 1
                """,
                (int(group_id), int(author_id)),
            ).fetchone()
        else:
            row = conn.execute(
                """
                SELECT id, group_id, author_id, author_name, content, saver_id, created_at
                FROM quotes
                WHERE group_id = ?
                ORDER BY RANDOM()
                LIMIT 1
                """,
                (int(group_id),),
            ).fetchone()
    return dict(row) if row is not None else None


def get_quote_by_id(
    group_id: int,
    qid: int,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Fetch a single quote by group_id and quote ID."""
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT id, group_id, author_id, author_name, content, saver_id, created_at
            FROM quotes
            WHERE group_id = ? AND id = ?
            """,
            (int(group_id), int(qid)),
        ).fetchone()
    return dict(row) if row is not None else None


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_quotes(
    group_id: int,
    keyword: str,
    limit: int = 10,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Search quotes in a group by content or author_name."""
    kw = (keyword or "").strip()
    if not kw:
        return []
    pattern = f"%{_escape_like(kw)}%"
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT id, group_id, author_id, author_name, content, saver_id, created_at
            FROM quotes
            WHERE group_id = ?
              AND (content LIKE ? ESCAPE '\\' OR author_name LIKE ? ESCAPE '\\')
            ORDER BY id DESC
            LIMIT ?
            """,
            (int(group_id), pattern, pattern, int(limit)),
        ).fetchall()
    return [dict(r) for r in rows]


def delete_quote(
    group_id: int,
    qid: int,
    db_path: Optional[Path] = None,
) -> bool:
    """Delete a quote by group_id and ID; return True if a row was deleted."""
    with _connect(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM quotes WHERE group_id = ? AND id = ?",
            (int(group_id), int(qid)),
        )
        return cur.rowcount > 0
