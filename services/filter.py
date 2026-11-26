"""Normalization, legal access verification, format prioritization, and deduplication."""

from __future__ import annotations

import hashlib
import re
import unicodedata
from typing import Iterable
from urllib.parse import urlparse

from config import MAX_BOOK_LIMIT, MAX_FILENAME_LENGTH
from services.models import BookRecord

_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    "COM1",
    "COM2",
    "COM3",
    "COM4",
    "COM5",
    "COM6",
    "COM7",
    "COM8",
    "COM9",
    "LPT1",
    "LPT2",
    "LPT3",
    "LPT4",
    "LPT5",
    "LPT6",
    "LPT7",
    "LPT8",
    "LPT9",
}

_DISALLOWED_LICENSE_KEYWORDS = (
    "all rights reserved",
    "in copyright - non-commercial use permitted only with permission",
    "borrowable",
    "lending",
    "printdisabled",
    "drm",
    "paywall",
    "restricted",
    "subscription only",
)

_ALLOWED_LICENSE_KEYWORDS = (
    "open access",
    "public domain",
    "creativecommons.org",
    "cc by",
    "cc-by",
    "cc0",
    "cc-0",
    "gpl",
    "gnu",
    "mit",
    "apache",
    "no copyright",
    "gutenberg",
    "oapen",
    "doab",
    "pd",
)


def clean_whitespace(text: str) -> str:
    """Collapse consecutive whitespace and strip surrounding spaces."""
    if not text:
        return ""
    return re.sub(r"\s+", " ", str(text)).strip()


def normalize_text_key(text: str) -> str:
    """Normalize text for case/accent/punctuation-insensitive matching."""
    text = clean_whitespace(text).lower()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"[^a-z0-9\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def normalize_topic_key(topic: str) -> str:
    """Create a canonical lookup key for a user topic."""
    key = normalize_text_key(topic)
    return key or clean_whitespace(topic).lower()


def sanitize_filename(name: str, max_length: int = MAX_FILENAME_LENGTH) -> str:
    """Sanitize a book title or topic into a safe Windows/cross-platform filename."""
    cleaned = clean_whitespace(name)
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned).strip(" ._-")
    if not cleaned:
        cleaned = "untitled"

    if cleaned.upper() in _WINDOWS_RESERVED:
        cleaned = f"_{cleaned}"

    if len(cleaned) > max_length:
        cleaned = cleaned[:max_length].rstrip(" ._-")

    return cleaned or "untitled"


def clean_isbn(raw_isbn: str) -> str:
    """Normalize an ISBN-10 or ISBN-13 string."""
    if not raw_isbn:
        return ""
    digits = re.sub(r"[^0-9Xx]", "", str(raw_isbn)).upper()
    if len(digits) in (10, 13):
        return digits
    match = re.search(r"\b(97[89]\d{10}|\d{9}[\dX])\b", digits)
    return match.group(1) if match else ""


def extract_year(raw_year: object) -> str:
    """Extract a 4-digit publication year if present."""
    if raw_year is None:
        return ""
    match = re.search(r"\b(1[4-9]\d{2}|20\d{2})\b", str(raw_year))
    return match.group(1) if match else ""


def is_valid_http_url(url: str) -> bool:
    """Verify URL uses http/https and has a valid host."""
    if not url:
        return False
    try:
        parsed = urlparse(url.strip())
        return parsed.scheme in ("http", "https") and bool(parsed.netloc)
    except ValueError:
        return False


def is_legal_open_access(book: BookRecord) -> bool:
    """Check whether the book has a legal open-access/public-domain license and URL."""
    if not is_valid_http_url(book.download_url):
        return False

    license_lower = clean_whitespace(book.license_info).lower()
    url_lower = book.download_url.lower()

    # Reject explicit lending/DRM/restricted markers
    for bad in _DISALLOWED_LICENSE_KEYWORDS:
        if bad in license_lower:
            return False
    if any(token in url_lower for token in ("/borrow", "acs.acsm", ".acsm", "login", "paywall")):
        return False

    if not license_lower:
        return False

    return any(good in license_lower for good in _ALLOWED_LICENSE_KEYWORDS)


def compute_dedupe_key(book: BookRecord) -> str:
    """Compute a stable deduplication key based on ISBN or normalized title + author."""
    isbn = clean_isbn(book.isbn)
    if isbn:
        return f"isbn:{isbn}"

    norm_title = normalize_text_key(book.title)
    primary_author = book.author.split(",")[0].split(";")[0] if book.author else ""
    norm_author = normalize_text_key(primary_author)

    if norm_title:
        return f"ta:{norm_title}|{norm_author}"

    digest = hashlib.sha1(book.download_url.encode("utf-8", errors="ignore")).hexdigest()[:16]
    return f"url:{digest}"


def _quality_score(book: BookRecord, preferred_format: str) -> tuple[int, int, int, int]:
    """Score books so duplicates keep the highest-quality legal record."""
    fmt_match = 1 if book.book_format.upper() == preferred_format.upper() else 0
    # Prefer verified direct OA repositories and IA direct downloads
    direct_source = 1 if (
        book.source in ("Open Library", "Internet Archive", "DOAB / OAPEN", "OAPEN", "DOAB")
        or book.source.startswith("OpenAlex")
    ) else 0
    has_size = 1 if (book.file_size and book.file_size > 0) else 0
    has_isbn = 1 if book.isbn else 0
    return (fmt_match, direct_source, has_size, has_isbn)


def format_file_size(num_bytes: int | None) -> str:
    """Format byte size into human-readable MB/KB string."""
    if not num_bytes or num_bytes <= 0:
        return "—"
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024.0 or unit == "GB":
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024.0
    return "—"


def filter_and_prioritize_books(
    raw_books: Iterable[BookRecord],
    preferred_format: str = "PDF",
    max_results: int = MAX_BOOK_LIMIT,
) -> list[BookRecord]:
    """Normalize, verify legal access, deduplicate, prioritize format, and cap results."""
    preferred = preferred_format.upper()
    if preferred not in ("PDF", "EPUB"):
        preferred = "PDF"
    limit = max(1, min(int(max_results), MAX_BOOK_LIMIT))

    deduped_by_key: dict[str, BookRecord] = {}
    seen_title_author: dict[str, str] = {}
    seen_urls: set[str] = set()

    for item in raw_books:
        title = clean_whitespace(item.title)
        if not title:
            continue

        author = clean_whitespace(item.author) or "Unknown Author"
        isbn = clean_isbn(item.isbn)
        year = extract_year(item.publication_year)
        fmt = clean_whitespace(item.book_format).upper()
        alt_fmt = clean_whitespace(item.alternate_format).upper()
        url = clean_whitespace(item.download_url)
        alt_url = clean_whitespace(item.alternate_url)

        # Swap primary & alternate if alternate matches user's preferred format
        if alt_url and alt_fmt == preferred and fmt != preferred and is_valid_http_url(alt_url):
            url, alt_url = alt_url, url
            fmt, alt_fmt = alt_fmt, fmt

        if fmt not in ("PDF", "EPUB"):
            continue

        normalized = BookRecord(
            title=title,
            author=author,
            isbn=isbn,
            publication_year=year,
            book_format=fmt,
            file_size=item.file_size if (item.file_size and item.file_size > 0) else None,
            source=clean_whitespace(item.source) or "Open Access",
            license_info=clean_whitespace(item.license_info) or "Open Access",
            download_url=url,
            alternate_url=alt_url if is_valid_http_url(alt_url) else "",
            alternate_format=alt_fmt if alt_fmt in ("PDF", "EPUB") else "",
        )

        if not is_legal_open_access(normalized):
            continue

        if normalized.download_url in seen_urls:
            continue

        dedupe_key = compute_dedupe_key(normalized)
        normalized.dedupe_key = dedupe_key

        ta_key = f"{normalize_text_key(normalized.title)}|{normalize_text_key(normalized.author.split(',')[0])}"
        existing_key = dedupe_key if dedupe_key in deduped_by_key else seen_title_author.get(ta_key)

        if existing_key and existing_key in deduped_by_key:
            existing = deduped_by_key[existing_key]
            # Preserve alternate format from duplicate if missing
            if not existing.alternate_url and normalized.book_format != existing.book_format:
                existing.alternate_url = normalized.download_url
                existing.alternate_format = normalized.book_format
            if _quality_score(normalized, preferred) > _quality_score(existing, preferred):
                if not normalized.alternate_url and existing.book_format != normalized.book_format:
                    normalized.alternate_url = existing.download_url
                    normalized.alternate_format = existing.book_format
                normalized.dedupe_key = existing.dedupe_key
                deduped_by_key[existing_key] = normalized
                seen_urls.add(normalized.download_url)
            continue

        deduped_by_key[dedupe_key] = normalized
        if ta_key.strip("|"):
            seen_title_author[ta_key] = dedupe_key
        seen_urls.add(normalized.download_url)

    books = list(deduped_by_key.values())

    # Prioritize preferred format first, then reliable direct OA sources and metadata completeness
    books.sort(
        key=lambda b: (
            0 if b.book_format == preferred else 1,
            0 if (b.source in ("Open Library", "Internet Archive", "DOAB / OAPEN") or b.source.startswith("OpenAlex")) else 1,
            0 if b.file_size else 1,
            -(int(b.publication_year) if b.publication_year.isdigit() else 0),
        )
    )

    return books[:limit]

