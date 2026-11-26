"""Streaming multi-threaded book downloader with validation, retry, pause/resume, and persistence."""

from __future__ import annotations

import hashlib
import threading
import time
import zipfile
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Optional

import requests

from config import (
    DOWNLOAD_CHUNK_SIZE,
    DOWNLOAD_CONNECT_TIMEOUT,
    DOWNLOAD_READ_TIMEOUT,
    MAX_CONCURRENT_DOWNLOADS,
    MAX_RETRIES,
    MIN_VALID_FILE_BYTES,
    RETRY_BACKOFF_BASE,
    STATUS_COMPLETED,
    STATUS_DOWNLOADING,
    STATUS_FAILED,
    STATUS_PAUSED,
    STATUS_PENDING,
    USER_AGENT,
)
from database.db import BookDatabase
from services.filter import sanitize_filename
from services.metadata import export_metadata_csv
from services.models import BookRecord

_PERMANENT_HTTP_ERRORS = {400, 401, 403, 404, 410, 451}
_HTML_SIGNATURES = (b"<!doctype html", b"<html", b"<head", b"<body", b"<!--")


class PermanentDownloadError(Exception):
    """Non-retryable download failure (404, 403, paywall/HTML, invalid file)."""


def validate_downloaded_file(file_path: Path, expected_format: str) -> tuple[bool, str]:
    """Verify file integrity and reject HTML pages masquerading as PDF/EPUB."""
    if not file_path.is_file():
        return False, "File tải xuống không tồn tại."

    size = file_path.stat().st_size
    if size < MIN_VALID_FILE_BYTES:
        return False, f"File quá nhỏ ({size} bytes), có thể bị lỗi hoặc rỗng."

    try:
        with file_path.open("rb") as fh:
            head = fh.read(2048)
    except OSError as exc:
        return False, f"Không thể đọc file để kiểm tra: {exc}"

    head_stripped = head.lstrip().lower()
    if any(head_stripped.startswith(sig) for sig in _HTML_SIGNATURES):
        return False, "Server trả về trang HTML thay vì file sách (có thể bị chặn hoặc cần đăng nhập)."

    fmt = expected_format.upper()
    if fmt == "PDF":
        if b"%PDF-" not in head[:1024]:
            return False, "File không đúng định dạng PDF hợp lệ (thiếu header %PDF-)."
        return True, ""

    if fmt == "EPUB":
        if not head.startswith(b"PK\x03\x04"):
            return False, "File không đúng định dạng EPUB hợp lệ (thiếu header ZIP)."
        if not zipfile.is_zipfile(file_path):
            return False, "File EPUB bị hỏng cấu trúc ZIP."
        return True, ""

    return False, f"Định dạng không được hỗ trợ: {expected_format}"


def _build_target_path(folder: Path, book: BookRecord, fmt: str) -> Path:
    ext = ".pdf" if fmt.upper() == "PDF" else ".epub"
    safe_title = sanitize_filename(book.title)
    short_hash = hashlib.sha1(book.dedupe_key.encode("utf-8", errors="ignore")).hexdigest()[:6]
    candidate = folder / f"{safe_title}{ext}"
    if candidate.exists():
        # Include short hash so distinct books with identical titles never overwrite each other
        candidate = folder / f"{safe_title}_{short_hash}{ext}"
    return candidate


def _stream_download_once(
    url: str,
    temp_path: Path,
    expected_format: str,
    pause_event: threading.Event,
    stop_event: threading.Event,
) -> int:
    """Download a single URL via streaming and validate content type and magic bytes."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/pdf, application/epub+zip, application/octet-stream, */*;q=0.8",
    }

    with requests.get(
        url,
        headers=headers,
        stream=True,
        allow_redirects=True,
        timeout=(DOWNLOAD_CONNECT_TIMEOUT, DOWNLOAD_READ_TIMEOUT),
    ) as resp:
        status_code = resp.status_code
        if status_code in _PERMANENT_HTTP_ERRORS:
            raise PermanentDownloadError(f"HTTP {status_code}: Không có quyền truy cập hoặc liên kết không tồn tại.")
        if status_code >= 500 or status_code == 429:
            raise requests.HTTPError(f"HTTP {status_code}: Máy chủ tạm thời quá tải hoặc lỗi.")
        if status_code != 200:
            raise PermanentDownloadError(f"HTTP {status_code}: Phản hồi không hợp lệ.")

        content_type = (resp.headers.get("Content-Type") or "").lower()
        if "text/html" in content_type or "application/xhtml" in content_type:
            raise PermanentDownloadError(
                "Liên kết trả về trang web HTML thay vì file sách (từ chối tải trang đăng nhập/CAPTCHA/paywall)."
            )

        total_written = 0
        with temp_path.open("wb") as out:
            for chunk in resp.iter_content(chunk_size=DOWNLOAD_CHUNK_SIZE):
                if stop_event.is_set():
                    raise InterruptedError("Tác vụ tải đã bị dừng.")
                while not pause_event.is_set():
                    if stop_event.is_set():
                        raise InterruptedError("Tác vụ tải đã bị dừng.")
                    time.sleep(0.25)
                if not chunk:
                    continue
                out.write(chunk)
                total_written += len(chunk)

    valid, reason = validate_downloaded_file(temp_path, expected_format)
    if not valid:
        raise PermanentDownloadError(reason)

    return total_written


def _download_with_retries(
    url: str,
    target_path: Path,
    expected_format: str,
    pause_event: threading.Event,
    stop_event: threading.Event,
) -> tuple[bool, int, str]:
    """Download with up to MAX_RETRIES attempts for transient network errors."""
    temp_path = target_path.with_suffix(target_path.suffix + ".part")
    last_error = "Không rõ lỗi tải xuống."

    for attempt in range(1, MAX_RETRIES + 1):
        if stop_event.is_set():
            return False, 0, "Đã dừng tải."
        while not pause_event.is_set():
            if stop_event.is_set():
                return False, 0, "Đã dừng tải."
            time.sleep(0.25)

        try:
            if temp_path.exists():
                temp_path.unlink(missing_ok=True)
            size_bytes = _stream_download_once(
                url=url,
                temp_path=temp_path,
                expected_format=expected_format,
                pause_event=pause_event,
                stop_event=stop_event,
            )
            temp_path.replace(target_path)
            return True, size_bytes, ""
        except InterruptedError as exc:
            temp_path.unlink(missing_ok=True)
            return False, 0, str(exc)
        except PermanentDownloadError as exc:
            temp_path.unlink(missing_ok=True)
            return False, 0, str(exc)
        except (requests.Timeout, requests.ConnectionError, requests.HTTPError, OSError) as exc:
            temp_path.unlink(missing_ok=True)
            last_error = f"Lần thử {attempt}/{MAX_RETRIES}: {exc}"
            if attempt < MAX_RETRIES:
                sleep_seconds = RETRY_BACKOFF_BASE ** attempt
                for _ in range(int(sleep_seconds * 4)):
                    if stop_event.is_set():
                        return False, 0, "Đã dừng tải."
                    time.sleep(0.25)

    return False, 0, last_error


class DownloadManager:
    """Background download orchestrator shared across Streamlit reruns."""

    def __init__(self, db: BookDatabase, max_workers: int = MAX_CONCURRENT_DOWNLOADS) -> None:
        self.db = db
        self.max_workers = max(3, min(5, int(max_workers)))
        self._lock = threading.Lock()
        self._pause_event = threading.Event()
        self._pause_event.set()
        self._stop_event = threading.Event()
        self._worker_thread: Optional[threading.Thread] = None
        self._active_topic_id: Optional[int] = None
        self._is_running = False
        self._is_paused = False
        self._last_finished_topic_id: Optional[int] = None

    @property
    def active_topic_id(self) -> Optional[int]:
        with self._lock:
            return self._active_topic_id

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._is_running

    @property
    def is_paused(self) -> bool:
        with self._lock:
            return self._is_paused

    @property
    def last_finished_topic_id(self) -> Optional[int]:
        with self._lock:
            return self._last_finished_topic_id

    def start_topic_download(self, topic_id: int, include_failed: bool = False) -> bool:
        """Start or resume downloading books for a topic in a background thread."""
        with self._lock:
            if self._is_running:
                if self._active_topic_id == topic_id and self._is_paused:
                    self._is_paused = False
                    self._pause_event.set()
                    return True
                # Stop existing job before switching topic
                self._stop_event.set()
                self._pause_event.set()

        # Wait briefly if a previous coordinator thread is shutting down
        if self._worker_thread and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=5)

        if include_failed:
            self.db.reset_failed_to_pending(topic_id)

        with self._lock:
            self._stop_event.clear()
            self._pause_event.set()
            self._active_topic_id = topic_id
            self._is_running = True
            self._is_paused = False
            self._worker_thread = threading.Thread(
                target=self._run_topic_loop,
                args=(topic_id,),
                daemon=True,
                name=f"book-downloader-topic-{topic_id}",
            )
            self._worker_thread.start()
        return True

    def pause(self) -> None:
        with self._lock:
            if self._is_running and not self._is_paused:
                self._is_paused = True
                self._pause_event.clear()

    def resume(self) -> None:
        with self._lock:
            if self._is_running and self._is_paused:
                self._is_paused = False
                self._pause_event.set()

    def stop(self) -> None:
        with self._lock:
            self._stop_event.set()
            self._pause_event.set()
            self._is_paused = False

    def _download_single_book(self, book: BookRecord, folder: Path) -> None:
        assert book.book_id is not None

        # Skip already downloaded valid files to prevent duplicates
        if book.local_file_path:
            existing = Path(book.local_file_path)
            if existing.is_file() and existing.stat().st_size >= MIN_VALID_FILE_BYTES:
                self.db.update_book_status(
                    book.book_id,
                    STATUS_COMPLETED,
                    local_file_path=str(existing),
                    file_size=existing.stat().st_size,
                    error_message="",
                )
                return

        self.db.update_book_status(book.book_id, STATUS_DOWNLOADING, error_message="")

        # Try primary URL first
        primary_target = _build_target_path(folder, book, book.book_format)
        if primary_target.is_file():
            valid, _ = validate_downloaded_file(primary_target, book.book_format)
            if valid:
                self.db.update_book_status(
                    book.book_id,
                    STATUS_COMPLETED,
                    local_file_path=str(primary_target),
                    file_size=primary_target.stat().st_size,
                    error_message="",
                )
                return

        ok, size_bytes, err = _download_with_retries(
            url=book.download_url,
            target_path=primary_target,
            expected_format=book.book_format,
            pause_event=self._pause_event,
            stop_event=self._stop_event,
        )

        if ok:
            self.db.update_book_status(
                book.book_id,
                STATUS_COMPLETED,
                local_file_path=str(primary_target),
                file_size=size_bytes,
                error_message="",
            )
            return

        if self._stop_event.is_set():
            self.db.update_book_status(book.book_id, STATUS_PAUSED, error_message="")
            return

        # Fallback to alternate legal format (e.g. EPUB if PDF link was unavailable)
        if book.alternate_url and book.alternate_format:
            alt_target = _build_target_path(folder, book, book.alternate_format)
            ok_alt, size_alt, err_alt = _download_with_retries(
                url=book.alternate_url,
                target_path=alt_target,
                expected_format=book.alternate_format,
                pause_event=self._pause_event,
                stop_event=self._stop_event,
            )
            if ok_alt:
                self.db.update_book_status(
                    book.book_id,
                    STATUS_COMPLETED,
                    local_file_path=str(alt_target),
                    file_size=size_alt,
                    book_format=book.alternate_format,
                    download_url=book.alternate_url,
                    error_message="",
                )
                return
            err = f"{book.book_format}: {err} | Dự phòng {book.alternate_format}: {err_alt}"

        if self._stop_event.is_set():
            self.db.update_book_status(book.book_id, STATUS_PAUSED, error_message="")
        else:
            self.db.update_book_status(book.book_id, STATUS_FAILED, error_message=err)

    def _run_topic_loop(self, topic_id: int) -> None:
        topic = self.db.get_topic(topic_id)
        if not topic:
            with self._lock:
                self._is_running = False
                self._is_paused = False
            return

        folder = Path(topic["folder_path"])
        folder.mkdir(parents=True, exist_ok=True)
        pending_books = self.db.get_pending_books(topic_id, include_failed=False)

        try:
            if pending_books:
                queue = list(pending_books)
                in_flight: set[Future] = set()
                completed_since_csv = 0

                with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
                    while (queue or in_flight) and not self._stop_event.is_set():
                        # Hold new submissions while paused
                        if not self._pause_event.is_set():
                            time.sleep(0.25)
                            continue

                        while queue and len(in_flight) < self.max_workers and self._pause_event.is_set():
                            if self._stop_event.is_set():
                                break
                            book = queue.pop(0)
                            in_flight.add(pool.submit(self._download_single_book, book, folder))

                        if in_flight:
                            done, in_flight = wait(in_flight, timeout=0.4, return_when=FIRST_COMPLETED)
                            for fut in done:
                                try:
                                    fut.result()
                                except Exception:
                                    pass
                                completed_since_csv += 1

                            if completed_since_csv >= 5:
                                export_metadata_csv(folder, self.db.get_books_for_topic(topic_id))
                                completed_since_csv = 0

                    # If stopped early, wait briefly for active workers to unwind
                    if in_flight:
                        wait(in_flight, timeout=5)

            # Always write fresh metadata.csv at end of batch
            export_metadata_csv(folder, self.db.get_books_for_topic(topic_id))
        finally:
            with self._lock:
                self._is_running = False
                self._is_paused = False
                if not self._stop_event.is_set():
                    self._last_finished_topic_id = topic_id

