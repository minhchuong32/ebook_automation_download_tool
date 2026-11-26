"""SQLite persistence layer for topics, books, and resumable download state."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from config import (
    DATABASE_DIR,
    DATABASE_PATH,
    STATUS_COMPLETED,
    STATUS_DOWNLOADING,
    STATUS_FAILED,
    STATUS_PAUSED,
    STATUS_PENDING,
    STATUS_SKIPPED,
)
from services.models import BookRecord

_DB_LOCK = threading.RLock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


class BookDatabase:
    """Thread-safe SQLite store for book search sessions and download state."""

    def __init__(self, db_path: Path = DATABASE_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with _DB_LOCK:
            with self._connect() as conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS topics (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        query TEXT NOT NULL,
                        normalized_query TEXT NOT NULL UNIQUE,
                        folder_path TEXT NOT NULL,
                        preferred_format TEXT NOT NULL DEFAULT 'PDF',
                        max_results INTEGER NOT NULL DEFAULT 200,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS books (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        topic_id INTEGER NOT NULL,
                        dedupe_key TEXT NOT NULL,
                        title TEXT NOT NULL,
                        author TEXT NOT NULL,
                        isbn TEXT NOT NULL DEFAULT '',
                        publication_year TEXT NOT NULL DEFAULT '',
                        book_format TEXT NOT NULL,
                        file_size INTEGER,
                        source TEXT NOT NULL,
                        license_info TEXT NOT NULL,
                        download_url TEXT NOT NULL,
                        alternate_url TEXT NOT NULL DEFAULT '',
                        alternate_format TEXT NOT NULL DEFAULT '',
                        local_file_path TEXT NOT NULL DEFAULT '',
                        status TEXT NOT NULL DEFAULT 'pending',
                        error_message TEXT NOT NULL DEFAULT '',
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL,
                        FOREIGN KEY (topic_id) REFERENCES topics(id) ON DELETE CASCADE,
                        UNIQUE (topic_id, dedupe_key)
                    );

                    CREATE INDEX IF NOT EXISTS idx_books_topic_status
                        ON books(topic_id, status);
                    CREATE INDEX IF NOT EXISTS idx_books_url
                        ON books(download_url);
                    """
                )

    def recover_interrupted_downloads(self) -> int:
        """Reset any in-flight downloads from a previous crash/restart back to pending."""
        now = _utc_now()
        with _DB_LOCK:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    UPDATE books
                    SET status = ?, updated_at = ?
                    WHERE status IN (?, ?)
                    """,
                    (STATUS_PENDING, now, STATUS_DOWNLOADING, STATUS_PAUSED),
                )
                return cur.rowcount

    def upsert_topic(
        self,
        query: str,
        normalized_query: str,
        folder_path: str,
        preferred_format: str,
        max_results: int,
    ) -> int:
        now = _utc_now()
        with _DB_LOCK:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT id FROM topics WHERE normalized_query = ?",
                    (normalized_query,),
                ).fetchone()
                if row:
                    topic_id = int(row["id"])
                    conn.execute(
                        """
                        UPDATE topics
                        SET query = ?, folder_path = ?, preferred_format = ?,
                            max_results = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (query, folder_path, preferred_format, max_results, now, topic_id),
                    )
                    return topic_id

                cur = conn.execute(
                    """
                    INSERT INTO topics (
                        query, normalized_query, folder_path, preferred_format,
                        max_results, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        query,
                        normalized_query,
                        folder_path,
                        preferred_format,
                        max_results,
                        now,
                        now,
                    ),
                )
                return int(cur.lastrowid)

    def save_books(self, topic_id: int, books: list[BookRecord]) -> int:
        """Insert newly discovered books while preserving already-downloaded records."""
        now = _utc_now()
        inserted = 0
        with _DB_LOCK:
            with self._connect() as conn:
                for book in books:
                    existing = conn.execute(
                        """
                        SELECT id, status, local_file_path
                        FROM books
                        WHERE topic_id = ? AND dedupe_key = ?
                        """,
                        (topic_id, book.dedupe_key),
                    ).fetchone()

                    if existing:
                        # Keep completed files intact; refresh URL/format for failed/pending entries
                        if existing["status"] == STATUS_COMPLETED and existing["local_file_path"]:
                            if Path(existing["local_file_path"]).is_file():
                                continue
                        conn.execute(
                            """
                            UPDATE books
                            SET title = ?, author = ?, isbn = ?, publication_year = ?,
                                book_format = ?, file_size = COALESCE(?, file_size),
                                source = ?, license_info = ?, download_url = ?,
                                alternate_url = ?, alternate_format = ?,
                                status = CASE WHEN status = 'failed' THEN 'pending' ELSE status END,
                                error_message = CASE WHEN status = 'failed' THEN '' ELSE error_message END,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (
                                book.title,
                                book.author,
                                book.isbn,
                                book.publication_year,
                                book.book_format,
                                book.file_size,
                                book.source,
                                book.license_info,
                                book.download_url,
                                book.alternate_url,
                                book.alternate_format,
                                now,
                                existing["id"],
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            INSERT INTO books (
                                topic_id, dedupe_key, title, author, isbn,
                                publication_year, book_format, file_size, source,
                                license_info, download_url, alternate_url,
                                alternate_format, local_file_path, status,
                                error_message, created_at, updated_at
                            )
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                topic_id,
                                book.dedupe_key,
                                book.title,
                                book.author,
                                book.isbn,
                                book.publication_year,
                                book.book_format,
                                book.file_size,
                                book.source,
                                book.license_info,
                                book.download_url,
                                book.alternate_url,
                                book.alternate_format,
                                book.local_file_path,
                                STATUS_PENDING,
                                "",
                                now,
                                now,
                            ),
                        )
                        inserted += 1
        return inserted

    def get_topics(self) -> list[dict[str, Any]]:
        with _DB_LOCK:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT t.*,
                           COUNT(b.id) AS total_books,
                           SUM(CASE WHEN b.status = 'completed' THEN 1 ELSE 0 END) AS completed_books,
                           SUM(CASE WHEN b.status = 'failed' THEN 1 ELSE 0 END) AS failed_books,
                           SUM(CASE WHEN b.status IN ('pending', 'downloading', 'paused') THEN 1 ELSE 0 END) AS pending_books
                    FROM topics t
                    LEFT JOIN books b ON b.topic_id = t.id
                    GROUP BY t.id
                    ORDER BY t.updated_at DESC
                    """
                ).fetchall()
                return [dict(r) for r in rows]

    def get_topic(self, topic_id: int) -> Optional[dict[str, Any]]:
        with _DB_LOCK:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM topics WHERE id = ?",
                    (topic_id,),
                ).fetchone()
                return dict(row) if row else None

    def get_books_for_topic(self, topic_id: int) -> list[BookRecord]:
        with _DB_LOCK:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT * FROM books
                    WHERE topic_id = ?
                    ORDER BY id ASC
                    """,
                    (topic_id,),
                ).fetchall()
                return [self._row_to_book(r) for r in rows]

    def get_pending_books(self, topic_id: int, include_failed: bool = False) -> list[BookRecord]:
        statuses = (STATUS_PENDING, STATUS_PAUSED, STATUS_FAILED) if include_failed else (STATUS_PENDING, STATUS_PAUSED)
        placeholders = ",".join("?" for _ in statuses)
        with _DB_LOCK:
            with self._connect() as conn:
                rows = conn.execute(
                    f"""
                    SELECT * FROM books
                    WHERE topic_id = ? AND status IN ({placeholders})
                    ORDER BY id ASC
                    """,
                    (topic_id, *statuses),
                ).fetchall()
                return [self._row_to_book(r) for r in rows]

    def reset_failed_to_pending(self, topic_id: int) -> int:
        now = _utc_now()
        with _DB_LOCK:
            with self._connect() as conn:
                cur = conn.execute(
                    """
                    UPDATE books
                    SET status = ?, error_message = '', updated_at = ?
                    WHERE topic_id = ? AND status = ?
                    """,
                    (STATUS_PENDING, now, topic_id, STATUS_FAILED),
                )
                return cur.rowcount

    def update_book_status(
        self,
        book_id: int,
        status: str,
        *,
        local_file_path: Optional[str] = None,
        file_size: Optional[int] = None,
        book_format: Optional[str] = None,
        download_url: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> None:
        now = _utc_now()
        fields = ["status = ?", "updated_at = ?"]
        params: list[Any] = [status, now]

        if local_file_path is not None:
            fields.append("local_file_path = ?")
            params.append(local_file_path)
        if file_size is not None:
            fields.append("file_size = ?")
            params.append(file_size)
        if book_format is not None:
            fields.append("book_format = ?")
            params.append(book_format)
        if download_url is not None:
            fields.append("download_url = ?")
            params.append(download_url)
        if error_message is not None:
            fields.append("error_message = ?")
            params.append(error_message)

        params.append(book_id)
        with _DB_LOCK:
            with self._connect() as conn:
                conn.execute(
                    f"UPDATE books SET {', '.join(fields)} WHERE id = ?",
                    params,
                )

    def get_topic_stats(self, topic_id: int) -> dict[str, int]:
        with _DB_LOCK:
            with self._connect() as conn:
                row = conn.execute(
                    """
                    SELECT
                        COUNT(*) AS total,
                        SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) AS completed,
                        SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) AS failed,
                        SUM(CASE WHEN status = 'downloading' THEN 1 ELSE 0 END) AS downloading,
                        SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending,
                        SUM(CASE WHEN status = 'paused' THEN 1 ELSE 0 END) AS paused,
                        SUM(CASE WHEN status = 'skipped' THEN 1 ELSE 0 END) AS skipped
                    FROM books
                    WHERE topic_id = ?
                    """,
                    (topic_id,),
                ).fetchone()
                if not row:
                    return {
                        "total": 0,
                        "completed": 0,
                        "failed": 0,
                        "downloading": 0,
                        "pending": 0,
                        "paused": 0,
                        "skipped": 0,
                    }
                return {k: int(row[k] or 0) for k in row.keys()}

    def delete_topic(self, topic_id: int) -> None:
        with _DB_LOCK:
            with self._connect() as conn:
                conn.execute("DELETE FROM topics WHERE id = ?", (topic_id,))

    @staticmethod
    def _row_to_book(row: sqlite3.Row) -> BookRecord:
        return BookRecord(
            book_id=int(row["id"]),
            topic_id=int(row["topic_id"]),
            dedupe_key=row["dedupe_key"],
            title=row["title"],
            author=row["author"],
            isbn=row["isbn"],
            publication_year=row["publication_year"],
            book_format=row["book_format"],
            file_size=row["file_size"],
            source=row["source"],
            license_info=row["license_info"],
            download_url=row["download_url"],
            alternate_url=row["alternate_url"],
            alternate_format=row["alternate_format"],
            local_file_path=row["local_file_path"],
            status=row["status"],
            error_message=row["error_message"],
        )


def get_database() -> BookDatabase:
    DATABASE_DIR.mkdir(parents=True, exist_ok=True)
    return BookDatabase(DATABASE_PATH)

