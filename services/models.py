"""Data models for Book Downloader Automation."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from config import STATUS_PENDING


@dataclass
class BookRecord:
    """Normalized representation of a legally downloadable open-access book."""

    title: str
    author: str
    isbn: str = ""
    publication_year: str = ""
    book_format: str = "PDF"
    file_size: Optional[int] = None
    source: str = ""
    license_info: str = "Open Access"
    download_url: str = ""
    alternate_url: str = ""
    alternate_format: str = ""
    dedupe_key: str = ""
    local_file_path: str = ""
    status: str = STATUS_PENDING
    error_message: str = ""
    book_id: Optional[int] = None
    topic_id: Optional[int] = None


@dataclass
class SourceSearchResult:
    """Result container from a single upstream book source."""

    source_name: str
    books: list[BookRecord] = field(default_factory=list)
    error: Optional[str] = None

