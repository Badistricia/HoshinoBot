"""SQLite WAL store for HoshinoBot group quotes (入典语录库)."""
from __future__ import annotations

import json
import logging
import random
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

logger = logging.getLogger("quotes.store")

DATA_DIR = Path(__file__).resolve().parent / "data"
DB_PATH = DATA_DIR / "quotes.db"
_IMAGE_SEARCH_KEYWORDS = {"图片", "[图片]", "图"}


def _connect(db_path: Optional[Path] = None) -> sqlite3.Connection:
    target = db_path or DB_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target), timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def _parse_images_json(raw: Any) -> List[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    return [item.strip() for item in parsed if isinstance(item, str) and item.strip()]


def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    data = dict(row)
    data["images"] = _parse_images_json(data.get("images_json"))
    return data


def init_db(db_path: Optional[Path] = None) -> None:
    """Create the quotes table and index if they do not exist, and run idempotent migrations."""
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
                saver_name TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                images_json TEXT NOT NULL DEFAULT '[]',
                essence_msg_id INTEGER DEFAULT NULL,
                weight INTEGER NOT NULL DEFAULT 100
            )
            """
        )
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(quotes)").fetchall()
        }
        if "images_json" not in columns:
            conn.execute(
                "ALTER TABLE quotes ADD COLUMN images_json TEXT NOT NULL DEFAULT '[]'"
            )
        if "saver_name" not in columns:
            conn.execute(
                "ALTER TABLE quotes ADD COLUMN saver_name TEXT NOT NULL DEFAULT ''"
            )
        if "essence_msg_id" not in columns:
            conn.execute(
                "ALTER TABLE quotes ADD COLUMN essence_msg_id INTEGER DEFAULT NULL"
            )
        if "weight" not in columns:
            conn.execute(
                "ALTER TABLE quotes ADD COLUMN weight INTEGER NOT NULL DEFAULT 100"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_quotes_group_author ON quotes(group_id, author_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_quotes_group_essence ON quotes(group_id, essence_msg_id)"
        )


def has_essence_quote(
    group_id: int,
    essence_msg_id: int,
    db_path: Optional[Path] = None,
) -> bool:
    """Check whether a quote imported from the given essence message already exists in the group."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT 1 FROM quotes WHERE group_id = ? AND essence_msg_id = ? LIMIT 1",
            (int(group_id), int(essence_msg_id)),
        ).fetchone()
    return row is not None


def add_quote(
    group_id: int,
    author_id: int,
    author_name: str,
    content: str,
    saver_id: int,
    created_at: Optional[int] = None,
    db_path: Optional[Path] = None,
    images: Optional[List[str]] = None,
    saver_name: str = "",
    essence_msg_id: Optional[int] = None,
) -> Optional[int]:
    """Insert a new quote and return its auto-incremented ID, or None if duplicate essence_msg_id."""
    ts = int(created_at if created_at is not None else time.time())
    clean_name = (author_name or str(author_id)).strip()[:64]
    clean_content = (content or "").strip()
    clean_saver_name = (saver_name or "").strip()[:64]
    clean_essence_id = int(essence_msg_id) if essence_msg_id is not None else None
    clean_images = [
        item.strip()
        for item in (images or [])
        if isinstance(item, str) and item.strip()
    ]
    images_json = json.dumps(clean_images, ensure_ascii=False)
    with _connect(db_path) as conn:
        if clean_essence_id is not None:
            exists = conn.execute(
                "SELECT 1 FROM quotes WHERE group_id = ? AND essence_msg_id = ? LIMIT 1",
                (int(group_id), clean_essence_id),
            ).fetchone()
            if exists is not None:
                return None
        cur = conn.execute(
            """
            INSERT INTO quotes (
                group_id, author_id, author_name, content, saver_id, saver_name,
                created_at, images_json, essence_msg_id
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(group_id),
                int(author_id),
                clean_name,
                clean_content,
                int(saver_id),
                clean_saver_name,
                ts,
                images_json,
                clean_essence_id,
            ),
        )
        return int(cur.lastrowid)


def get_random_quote(
    group_id: int,
    author_id: Optional[int] = None,
    exclude_ids: Optional[Iterable[int]] = None,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Return a weighted random quote (weight > 0) for the group, avoiding recently drawn IDs."""
    excluded = {int(x) for x in (exclude_ids or ())}
    with _connect(db_path) as conn:
        if author_id is not None:
            pool = conn.execute(
                "SELECT id, weight FROM quotes WHERE group_id = ? AND author_id = ? AND weight > 0",
                (int(group_id), int(author_id)),
            ).fetchall()
        else:
            pool = conn.execute(
                "SELECT id, weight FROM quotes WHERE group_id = ? AND weight > 0",
                (int(group_id),),
            ).fetchall()

        if not pool:
            return None

        candidates = [r for r in pool if int(r["id"]) not in excluded] if excluded else list(pool)
        if not candidates:
            candidates = list(pool)

        ids = [int(r["id"]) for r in candidates]
        weights = [max(1, int(r["weight"])) for r in candidates]
        picked_id = random.choices(ids, weights=weights, k=1)[0]

        row = conn.execute(
            """
            SELECT id, group_id, author_id, author_name, content, saver_id, saver_name, created_at, images_json, essence_msg_id, weight
            FROM quotes
            WHERE group_id = ? AND id = ?
            """,
            (int(group_id), picked_id),
        ).fetchone()
    return _row_to_dict(row) if row is not None else None


def set_quote_weight(
    group_id: int,
    qid: int,
    weight: int,
    db_path: Optional[Path] = None,
) -> bool:
    """Update a quote's draw weight (0=disabled, 20=low, 100=normal) within its group."""
    w = max(0, min(100, int(weight)))
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE quotes SET weight = ? WHERE group_id = ? AND id = ?",
            (w, int(group_id), int(qid)),
        )
        return cur.rowcount > 0


def get_quote_by_id(
    group_id: int,
    qid: int,
    db_path: Optional[Path] = None,
) -> Optional[Dict[str, Any]]:
    """Fetch a single quote by group_id and quote ID."""
    with _connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT id, group_id, author_id, author_name, content, saver_id, saver_name, created_at, images_json, essence_msg_id, weight
            FROM quotes
            WHERE group_id = ? AND id = ?
            """,
            (int(group_id), int(qid)),
        ).fetchone()
    return _row_to_dict(row) if row is not None else None


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def search_quotes(
    group_id: int,
    keyword: str,
    limit: int = 10,
    db_path: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Search quotes in a group by content, author_name, or image keywords."""
    kw = (keyword or "").strip()
    if not kw:
        return []
    pattern = f"%{_escape_like(kw)}%"
    match_images = kw in _IMAGE_SEARCH_KEYWORDS
    with _connect(db_path) as conn:
        if match_images:
            rows = conn.execute(
                """
                SELECT id, group_id, author_id, author_name, content, saver_id, saver_name, created_at, images_json, essence_msg_id, weight
                FROM quotes
                WHERE group_id = ? AND weight > 0
                  AND (
                      content LIKE ? ESCAPE '\\'
                      OR author_name LIKE ? ESCAPE '\\'
                      OR images_json != '[]'
                  )
                ORDER BY id DESC
                LIMIT ?
                """,
                (int(group_id), pattern, pattern, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, group_id, author_id, author_name, content, saver_id, saver_name, created_at, images_json, essence_msg_id, weight
                FROM quotes
                WHERE group_id = ? AND weight > 0
                  AND (content LIKE ? ESCAPE '\\' OR author_name LIKE ? ESCAPE '\\')
                ORDER BY id DESC
                LIMIT ?
                """,
                (int(group_id), pattern, pattern, int(limit)),
            ).fetchall()
    return [_row_to_dict(r) for r in rows]


def _cleanup_image_files(images: List[str], data_dir: Optional[Path] = None) -> None:
    if not images:
        return
    base_data_dir = (data_dir or DATA_DIR).resolve()
    images_root = (base_data_dir / "images").resolve()
    for rel_path in images:
        if not isinstance(rel_path, str) or not rel_path.strip():
            continue
        rel = Path(rel_path.strip())
        if rel.is_absolute():
            logger.warning("Refusing to delete absolute image path: %s", rel_path)
            continue
        try:
            candidate = (base_data_dir / rel).resolve()
            if not candidate.is_relative_to(images_root) or candidate == images_root:
                logger.warning("Refusing to delete path outside data/images/: %s", rel_path)
                continue
            if candidate.is_file():
                candidate.unlink(missing_ok=True)
        except Exception as exc:
            logger.warning("Failed to remove quote image %s: %s", rel_path, exc)


def update_saver_name(
    group_id: int,
    qid: int,
    saver_name: str,
    db_path: Optional[Path] = None,
) -> None:
    """Persist a lazily resolved saver_name back to SQLite for legacy quote rows."""
    clean = (saver_name or "").strip()[:64]
    if not clean:
        return
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE quotes SET saver_name = ? WHERE group_id = ? AND id = ? AND saver_name = ''",
            (clean, int(group_id), int(qid)),
        )


def delete_quote(
    group_id: int,
    qid: int,
    db_path: Optional[Path] = None,
    data_dir: Optional[Path] = None,
) -> bool:
    """Delete a quote by group_id and ID, and clean up its local image files."""
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT images_json FROM quotes WHERE group_id = ? AND id = ?",
            (int(group_id), int(qid)),
        ).fetchone()
        if row is None:
            return False
        images = _parse_images_json(row["images_json"])
        cur = conn.execute(
            "DELETE FROM quotes WHERE group_id = ? AND id = ?",
            (int(group_id), int(qid)),
        )
        deleted = cur.rowcount > 0

    if deleted and images:
        _cleanup_image_files(images, data_dir=data_dir)
    return deleted