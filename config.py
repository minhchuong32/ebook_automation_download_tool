"""Application configuration for Book Downloader Automation."""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATABASE_DIR = BASE_DIR / "database"
DATABASE_PATH = DATABASE_DIR / "books.db"
DOWNLOADS_DIR = BASE_DIR / "downloads"

# Search settings
DEFAULT_BOOK_LIMIT = 200
MAX_BOOK_LIMIT = 200
SEARCH_TIMEOUT_SECONDS = 20
IA_METADATA_TIMEOUT_SECONDS = 10
IA_METADATA_WORKERS = 16

# Download settings
MAX_CONCURRENT_DOWNLOADS = 4  # Keep between 3 and 5
DOWNLOAD_CONNECT_TIMEOUT = 15
DOWNLOAD_READ_TIMEOUT = 45
MAX_RETRIES = 3
RETRY_BACKOFF_BASE = 1.5
DOWNLOAD_CHUNK_SIZE = 65536  # 64 KB streaming chunks
MIN_VALID_FILE_BYTES = 1024  # Avoid tiny broken files or error snippets
MAX_FILENAME_LENGTH = 110

# HTTP headers
USER_AGENT = (
    "BookDownloaderAutomation/1.0 "
    "(Legal Open Access Book Aggregator; Python/requests)"
)

# Supported formats
SUPPORTED_FORMATS = ("PDF", "EPUB")

# Status constants
STATUS_PENDING = "pending"
STATUS_DOWNLOADING = "downloading"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_PAUSED = "paused"
STATUS_SKIPPED = "skipped"

