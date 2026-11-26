"""Export topic book catalog and download status to metadata.csv."""

from __future__ import annotations

import csv
import threading
from pathlib import Path

from services.models import BookRecord

_CSV_LOCK = threading.Lock()

CSV_HEADERS = [
    "Title",
    "Author",
    "ISBN",
    "Publication Year",
    "Format",
    "Source",
    "License",
    "Download URL",
    "Local File Path",
    "Download Status",
]


def export_metadata_csv(folder_path: str | Path, books: list[BookRecord]) -> Path:
    """Write metadata.csv (UTF-8 with BOM for Excel Vietnamese support) atomically."""
    folder = Path(folder_path)
    folder.mkdir(parents=True, exist_ok=True)
    csv_path = folder / "metadata.csv"
    temp_path = folder / "metadata.csv.tmp"

    with _CSV_LOCK:
        with temp_path.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(CSV_HEADERS)
            for book in books:
                writer.writerow(
                    [
                        book.title,
                        book.author,
                        book.isbn,
                        book.publication_year,
                        book.book_format,
                        book.source,
                        book.license_info,
                        book.download_url,
                        book.local_file_path,
                        book.status,
                    ]
                )
        temp_path.replace(csv_path)

    return csv_path

