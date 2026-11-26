"""Multi-source real API search across legal Open Access & Public Domain book libraries.

Verified legal sources (zero API keys required):
1. OpenAlex Open Access Books (aggregates DOAB, OAPEN, SpringerOpen, university OA presses, arXiv monographs)
2. Open Library (strictly public_scan + ebook_access=public books via Internet Archive)
3. Internet Archive Open Access Books (strictly non-restricted public PDF/EPUB books)
4. Project Gutenberg via Gutendex API (Public Domain EPUB/PDF)
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Optional
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter

from config import (
    IA_METADATA_TIMEOUT_SECONDS,
    IA_METADATA_WORKERS,
    MAX_BOOK_LIMIT,
    SEARCH_TIMEOUT_SECONDS,
    USER_AGENT,
)
from services.filter import (
    clean_isbn,
    clean_whitespace,
    extract_year,
    filter_and_prioritize_books,
    is_valid_http_url,
)
from services.models import BookRecord, SourceSearchResult

_OPENALEX_ALLOWED_LICENSES = (
    "cc-by|cc-by-nc|cc-by-sa|cc-by-nc-sa|cc-by-nd|cc-by-nc-nd|cc0|public-domain"
)
_SKIP_URL_SUBSTRINGS = (
    "/bookpreview-pdf/",
    "/aop-cambridge-core/content/view/",
    "nowpublishers.com/article/downloadebook",
)


def _build_session(pool_size: int = 20) -> requests.Session:
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=pool_size, pool_maxsize=pool_size)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        }
    )
    return session


def _format_openalex_license(raw_license: Optional[str]) -> str:
    if not raw_license:
        return "Open Access"
    lic = raw_license.strip().lower()
    mapping = {
        "cc-by": "CC BY (Open Access)",
        "cc-by-nc": "CC BY-NC (Open Access)",
        "cc-by-sa": "CC BY-SA (Open Access)",
        "cc-by-nc-sa": "CC BY-NC-SA (Open Access)",
        "cc-by-nd": "CC BY-ND (Open Access)",
        "cc-by-nc-nd": "CC BY-NC-ND (Open Access)",
        "cc0": "CC0 Public Domain",
        "public-domain": "Public Domain",
    }
    return mapping.get(lic, f"Open Access ({raw_license.upper()})")


def search_openalex_oa_books(
    query: str,
    preferred_format: str,
    target_count: int,
) -> SourceSearchResult:
    """Search OpenAlex for Open Access books (including DOAB/OAPEN/OA publishers) with direct PDF URLs."""
    source_name = "OpenAlex / DOAB OA"
    books: list[BookRecord] = []
    session = _build_session()
    per_page = min(200, max(50, target_count * 2))

    try:
        url = "https://api.openalex.org/works"
        params = {
            "search": query,
            "filter": (
                f"type:book,open_access.is_oa:true,"
                f"best_oa_location.license:{_OPENALEX_ALLOWED_LICENSES}"
            ),
            "per-page": per_page,
            "select": "id,title,authorships,publication_year,open_access,best_oa_location,locations",
        }
        resp = session.get(url, params=params, timeout=SEARCH_TIMEOUT_SECONDS)
        if resp.status_code != 200:
            return SourceSearchResult(
                source_name=source_name,
                error=f"HTTP {resp.status_code} từ OpenAlex OA Books",
            )

        results = resp.json().get("results") or []
        for work in results:
            title = clean_whitespace(work.get("title") or "")
            if not title:
                continue

            best_loc = work.get("best_oa_location") or {}
            candidate_locs = [best_loc] + [
                loc for loc in (work.get("locations") or []) if isinstance(loc, dict) and loc.get("is_oa")
            ]

            pdf_url = ""
            chosen_license = best_loc.get("license")
            chosen_source = ""

            for loc in candidate_locs:
                u = clean_whitespace(loc.get("pdf_url") or "")
                if not u or not is_valid_http_url(u):
                    continue
                u_lower = u.lower()
                if any(bad in u_lower for bad in _SKIP_URL_SUBSTRINGS):
                    continue
                pdf_url = u
                chosen_license = loc.get("license") or chosen_license
                src_obj = loc.get("source") or {}
                chosen_source = clean_whitespace(src_obj.get("display_name") or "")
                break

            if not pdf_url:
                continue

            authorships = work.get("authorships") or []
            author_names = [
                clean_whitespace((a.get("author") or {}).get("display_name") or "")
                for a in authorships[:5]
                if isinstance(a, dict)
            ]
            author = "; ".join(n for n in author_names if n) or "Unknown Author"
            year = extract_year(work.get("publication_year"))

            # Identify DOAB/OAPEN specifically when present in URL or source
            pdf_lower = pdf_url.lower()
            if "oapen.org" in pdf_lower or "doabooks.org" in pdf_lower:
                display_source = "DOAB / OAPEN"
            elif "arxiv.org" in pdf_lower:
                display_source = "OpenAlex (arXiv)"
            elif chosen_source:
                display_source = f"OpenAlex ({chosen_source[:24]})"
            else:
                display_source = source_name

            books.append(
                BookRecord(
                    title=title,
                    author=author,
                    isbn="",
                    publication_year=year,
                    book_format="PDF",
                    file_size=None,
                    source=display_source,
                    license_info=_format_openalex_license(chosen_license),
                    download_url=pdf_url,
                )
            )
            if len(books) >= target_count:
                break

        return SourceSearchResult(source_name=source_name, books=books)
    except requests.RequestException as exc:
        return SourceSearchResult(
            source_name=source_name,
            books=books,
            error=f"Lỗi kết nối OpenAlex OA Books: {exc.__class__.__name__}",
        )
    except ValueError as exc:
        return SourceSearchResult(
            source_name=source_name,
            books=books,
            error=f"Dữ liệu không hợp lệ từ OpenAlex: {exc}",
        )


def search_gutenberg(
    query: str,
    preferred_format: str,
    target_count: int,
) -> SourceSearchResult:
    """Search Project Gutenberg public domain books via Gutendex API."""
    source_name = "Project Gutenberg"
    books: list[BookRecord] = []
    session = _build_session()
    next_url: Optional[str] = f"https://gutendex.com/books/?search={quote(query)}"
    pages_fetched = 0
    max_pages = 4 if target_count > 60 else 2

    try:
        while next_url and pages_fetched < max_pages and len(books) < target_count:
            resp = session.get(next_url, timeout=10)
            if resp.status_code != 200:
                if pages_fetched == 0:
                    return SourceSearchResult(
                        source_name=source_name,
                        error=f"HTTP {resp.status_code} từ Project Gutenberg (Gutendex)",
                    )
                break

            payload = resp.json()
            results = payload.get("results") or []
            pages_fetched += 1

            for item in results:
                if item.get("copyright") is True:
                    continue
                title = clean_whitespace(item.get("title", ""))
                if not title:
                    continue

                authors_list = item.get("authors") or []
                author_names = [clean_whitespace(a.get("name", "")) for a in authors_list if a.get("name")]
                author = "; ".join(author_names) or "Unknown Author"

                formats: dict[str, str] = item.get("formats") or {}
                pdf_url = ""
                epub_url = ""
                for mime, link in formats.items():
                    if not isinstance(link, str) or not is_valid_http_url(link):
                        continue
                    mime_lower = mime.lower()
                    if "application/pdf" in mime_lower and not pdf_url:
                        pdf_url = link
                    elif "application/epub+zip" in mime_lower and not epub_url:
                        epub_url = link

                if not pdf_url and not epub_url:
                    continue

                if preferred_format.upper() == "PDF" and pdf_url:
                    primary_fmt, primary_url = "PDF", pdf_url
                    alt_fmt, alt_url = ("EPUB", epub_url) if epub_url else ("", "")
                elif epub_url:
                    primary_fmt, primary_url = "EPUB", epub_url
                    alt_fmt, alt_url = ("PDF", pdf_url) if pdf_url else ("", "")
                else:
                    primary_fmt, primary_url = "PDF", pdf_url
                    alt_fmt, alt_url = "", ""

                books.append(
                    BookRecord(
                        title=title,
                        author=author,
                        isbn="",
                        publication_year="",
                        book_format=primary_fmt,
                        file_size=None,
                        source=source_name,
                        license_info="Public Domain (Project Gutenberg)",
                        download_url=primary_url,
                        alternate_url=alt_url,
                        alternate_format=alt_fmt,
                    )
                )

            next_url = payload.get("next")

        return SourceSearchResult(source_name=source_name, books=books)
    except requests.RequestException as exc:
        return SourceSearchResult(
            source_name=source_name,
            books=books,
            error=f"Project Gutenberg phản hồi chậm ({exc.__class__.__name__}), đã bỏ qua để không làm chậm tìm kiếm.",
        )
    except ValueError as exc:
        return SourceSearchResult(
            source_name=source_name,
            books=books,
            error=f"Dữ liệu không hợp lệ từ Project Gutenberg: {exc}",
        )


def _resolve_ia_public_files(
    ia_id: str,
    title_hint: str,
    author_hint: str,
    year_hint: str,
    isbn_hint: str,
    source_name: str,
    preferred_format: str,
    session: Optional[requests.Session] = None,
) -> Optional[BookRecord]:
    """Verify public, non-restricted PDF/EPUB files for an Internet Archive item."""
    meta_url = f"https://archive.org/metadata/{quote(ia_id)}"
    client = session or requests
    try:
        resp = client.get(
            meta_url,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            timeout=IA_METADATA_TIMEOUT_SECONDS,
        )
        if resp.status_code != 200:
            return None
        payload = resp.json()
    except (requests.RequestException, ValueError):
        return None

    metadata = payload.get("metadata") or {}
    if str(metadata.get("access-restricted-item", "")).lower() == "true":
        return None
    collections = metadata.get("collection") or []
    if isinstance(collections, str):
        collections = [collections]
    col_lower = {c.lower() for c in collections}
    if col_lower & {"inlibrary", "printdisabled", "lending", "borrowable"}:
        return None

    files = payload.get("files") or []
    pdf_file: Optional[tuple[str, Optional[int]]] = None
    epub_file: Optional[tuple[str, Optional[int]]] = None

    for f in files:
        if not isinstance(f, dict):
            continue
        if str(f.get("private", "")).lower() == "true":
            continue
        name = str(f.get("name") or "")
        if not name or name.startswith("__") or "_encrypted" in name.lower():
            continue

        name_lower = name.lower()
        fmt_desc = str(f.get("format") or "").lower()
        try:
            size_int = int(f.get("size")) if f.get("size") is not None else None
        except (TypeError, ValueError):
            size_int = None

        if name_lower.endswith(".pdf") and "encrypted" not in fmt_desc:
            if pdf_file is None or ("text pdf" in fmt_desc and not name_lower.endswith("_bw.pdf")):
                pdf_file = (name, size_int)
        elif name_lower.endswith(".epub") and "encrypted" not in fmt_desc:
            if epub_file is None:
                epub_file = (name, size_int)

    if not pdf_file and not epub_file:
        return None

    def make_ia_url(filename: str) -> str:
        return f"https://archive.org/download/{quote(ia_id)}/{quote(filename)}"

    pdf_url = make_ia_url(pdf_file[0]) if pdf_file else ""
    pdf_size = pdf_file[1] if pdf_file else None
    epub_url = make_ia_url(epub_file[0]) if epub_file else ""
    epub_size = epub_file[1] if epub_file else None

    if preferred_format.upper() == "EPUB" and epub_url:
        primary_fmt, primary_url, primary_size = "EPUB", epub_url, epub_size
        alt_fmt, alt_url = ("PDF", pdf_url) if pdf_url else ("", "")
    elif pdf_url:
        primary_fmt, primary_url, primary_size = "PDF", pdf_url, pdf_size
        alt_fmt, alt_url = ("EPUB", epub_url) if epub_url else ("", "")
    else:
        primary_fmt, primary_url, primary_size = "EPUB", epub_url, epub_size
        alt_fmt, alt_url = "", ""

    raw_title = title_hint or metadata.get("title") or ""
    if isinstance(raw_title, list):
        raw_title = raw_title[0] if raw_title else ""
    title = clean_whitespace(str(raw_title))
    if not title:
        return None

    raw_author = author_hint or metadata.get("creator") or ""
    if isinstance(raw_author, list):
        raw_author = "; ".join(clean_whitespace(str(a)) for a in raw_author[:5] if a)
    author = clean_whitespace(str(raw_author)) or "Unknown Author"

    isbn = clean_isbn(isbn_hint)
    if not isbn:
        meta_isbn = metadata.get("isbn") or []
        if isinstance(meta_isbn, str):
            meta_isbn = [meta_isbn]
        for cand in meta_isbn:
            parsed = clean_isbn(str(cand))
            if parsed:
                isbn = parsed
                break

    year = extract_year(year_hint or metadata.get("date") or metadata.get("year"))
    license_url = clean_whitespace(str(metadata.get("licenseurl", "")))
    possible_copyright = clean_whitespace(str(metadata.get("possible-copyright-status", "")))

    if license_url and ("creativecommons.org" in license_url.lower() or "publicdomain" in license_url.lower()):
        license_info = license_url
    elif "not in copyright" in possible_copyright.lower() or "public domain" in possible_copyright.lower():
        license_info = f"Public Domain ({source_name})"
    else:
        license_info = f"Open Access / Public Domain ({source_name})"

    return BookRecord(
        title=title,
        author=author,
        isbn=isbn,
        publication_year=year,
        book_format=primary_fmt,
        file_size=primary_size,
        source=source_name,
        license_info=license_info,
        download_url=primary_url,
        alternate_url=alt_url,
        alternate_format=alt_fmt,
    )


def search_open_library(
    query: str,
    preferred_format: str,
    target_count: int,
) -> SourceSearchResult:
    """Search Open Library for strictly public-domain / open-access fulltext books."""
    source_name = "Open Library"
    session = _build_session()
    candidates: list[tuple[str, str, str, str, str]] = []
    seen_ia: set[str] = set()
    max_ia_checks = min(max(target_count, 20), 60)

    try:
        url = "https://openlibrary.org/search.json"
        params = {
            "q": query,
            "has_fulltext": "true",
            "limit": min(100, max_ia_checks * 2),
            "fields": "key,title,author_name,first_publish_year,isbn,ia,public_scan_b,ebook_access",
        }
        resp = session.get(url, params=params, timeout=SEARCH_TIMEOUT_SECONDS)
        if resp.status_code != 200:
            return SourceSearchResult(
                source_name=source_name,
                error=f"HTTP {resp.status_code} từ Open Library",
            )

        docs = resp.json().get("docs") or []
        for doc in docs:
            if doc.get("ebook_access") != "public" or doc.get("public_scan_b") is not True:
                continue
            ia_list = doc.get("ia") or []
            if not ia_list:
                continue
            ia_id = str(ia_list[0]).strip()
            if not ia_id or ia_id in seen_ia:
                continue
            seen_ia.add(ia_id)

            authors = doc.get("author_name") or []
            author_str = "; ".join(clean_whitespace(a) for a in authors[:5] if clean_whitespace(a))
            isbn_list = doc.get("isbn") or []
            isbn_str = str(isbn_list[0]) if isbn_list else ""
            year_str = str(doc.get("first_publish_year") or "")
            candidates.append((ia_id, str(doc.get("title") or ""), author_str, year_str, isbn_str))
            if len(candidates) >= max_ia_checks:
                break

        if not candidates:
            return SourceSearchResult(source_name=source_name, books=[])

        books: list[BookRecord] = []
        with ThreadPoolExecutor(max_workers=IA_METADATA_WORKERS) as pool:
            futures = [
                pool.submit(
                    _resolve_ia_public_files,
                    ia_id,
                    title_h,
                    author_h,
                    year_h,
                    isbn_h,
                    source_name,
                    preferred_format,
                    session,
                )
                for ia_id, title_h, author_h, year_h, isbn_h in candidates
            ]
            for fut in as_completed(futures):
                try:
                    record = fut.result()
                    if record:
                        books.append(record)
                except Exception:
                    continue

        return SourceSearchResult(source_name=source_name, books=books)
    except requests.RequestException as exc:
        return SourceSearchResult(
            source_name=source_name,
            error=f"Lỗi kết nối Open Library: {exc.__class__.__name__}",
        )
    except ValueError as exc:
        return SourceSearchResult(
            source_name=source_name,
            error=f"Dữ liệu không hợp lệ từ Open Library: {exc}",
        )


def search_internet_archive(
    query: str,
    preferred_format: str,
    target_count: int,
) -> SourceSearchResult:
    """Search Internet Archive directly for non-restricted public PDF/EPUB books."""
    source_name = "Internet Archive"
    session = _build_session()
    max_checks = min(max(target_count, 25), 90)
    safe_query = query.replace('"', "").replace("(", "").replace(")", "").strip()
    if not safe_query:
        return SourceSearchResult(source_name=source_name, books=[])

    ia_query = (
        f'({safe_query}) AND mediatype:texts '
        f'AND NOT access-restricted-item:true '
        f'AND NOT collection:inlibrary '
        f'AND NOT collection:printdisabled '
        f'AND (format:"Text PDF" OR format:"Additional Text PDF" OR format:"EPUB")'
    )

    try:
        resp = session.get(
            "https://archive.org/advancedsearch.php",
            params={
                "q": ia_query,
                "fl[]": ["identifier", "title", "creator", "year", "licenseurl"],
                "rows": max_checks,
                "page": 1,
                "output": "json",
            },
            timeout=SEARCH_TIMEOUT_SECONDS,
        )
        if resp.status_code != 200:
            return SourceSearchResult(
                source_name=source_name,
                error=f"HTTP {resp.status_code} từ Internet Archive",
            )

        docs = (resp.json().get("response") or {}).get("docs") or []
        candidates: list[tuple[str, str, str, str]] = []
        seen_ids: set[str] = set()
        for doc in docs:
            ia_id = clean_whitespace(str(doc.get("identifier") or ""))
            if not ia_id or ia_id in seen_ids:
                continue
            seen_ids.add(ia_id)
            raw_title = doc.get("title") or ""
            if isinstance(raw_title, list):
                raw_title = raw_title[0] if raw_title else ""
            raw_creator = doc.get("creator") or ""
            if isinstance(raw_creator, list):
                raw_creator = "; ".join(str(c) for c in raw_creator[:5])
            candidates.append((ia_id, str(raw_title), str(raw_creator), str(doc.get("year") or "")))

        if not candidates:
            return SourceSearchResult(source_name=source_name, books=[])

        books: list[BookRecord] = []
        with ThreadPoolExecutor(max_workers=IA_METADATA_WORKERS) as pool:
            futures = [
                pool.submit(
                    _resolve_ia_public_files,
                    ia_id,
                    title_h,
                    author_h,
                    year_h,
                    "",
                    source_name,
                    preferred_format,
                    session,
                )
                for ia_id, title_h, author_h, year_h in candidates
            ]
            for fut in as_completed(futures):
                try:
                    record = fut.result()
                    if record:
                        books.append(record)
                except Exception:
                    continue

        return SourceSearchResult(source_name=source_name, books=books)
    except requests.RequestException as exc:
        return SourceSearchResult(
            source_name=source_name,
            error=f"Lỗi kết nối Internet Archive: {exc.__class__.__name__}",
        )
    except ValueError as exc:
        return SourceSearchResult(
            source_name=source_name,
            error=f"Dữ liệu không hợp lệ từ Internet Archive: {exc}",
        )


def search_books(
    query: str,
    preferred_format: str = "PDF",
    max_results: int = MAX_BOOK_LIMIT,
    progress_callback: Optional[Callable[[str], None]] = None,
) -> tuple[list[BookRecord], dict[str, int], list[str]]:
    """Search all verified legal OA sources concurrently, then normalize, filter, and deduplicate."""
    cleaned_query = clean_whitespace(query)
    if not cleaned_query:
        return [], {}, ["Vui lòng nhập chủ đề tìm kiếm."]

    limit = max(1, min(int(max_results), MAX_BOOK_LIMIT))
    per_source_target = min(max(limit, 30), 120)

    if progress_callback:
        progress_callback(
            "Đang tìm kiếm đồng thời trên OpenAlex (DOAB/OAPEN OA), Open Library, Internet Archive và Project Gutenberg..."
        )

    raw_books: list[BookRecord] = []
    source_counts: dict[str, int] = {}
    warnings: list[str] = []

    tasks = {
        "OpenAlex / DOAB OA": lambda: search_openalex_oa_books(
            cleaned_query,
            preferred_format,
            min(per_source_target, 120),
        ),
        "Open Library": lambda: search_open_library(
            cleaned_query,
            preferred_format,
            min(per_source_target, 55),
        ),
        "Internet Archive": lambda: search_internet_archive(
            cleaned_query,
            preferred_format,
            min(per_source_target, 90),
        ),
        "Project Gutenberg": lambda: search_gutenberg(
            cleaned_query,
            preferred_format,
            min(per_source_target, 80),
        ),
    }

    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        future_map = {pool.submit(fn): name for name, fn in tasks.items()}
        for fut in as_completed(future_map):
            name = future_map[fut]
            try:
                res = fut.result()
                source_counts[res.source_name] = len(res.books)
                raw_books.extend(res.books)
                if res.error:
                    warnings.append(res.error)
                if progress_callback:
                    progress_callback(f"Hoàn tất {res.source_name}: tìm thấy {len(res.books)} sách khả dụng.")
            except Exception as exc:
                source_counts[name] = 0
                warnings.append(f"Lỗi không mong muốn ở nguồn {name}: {exc}")

    if progress_callback:
        progress_callback("Đang lọc quyền truy cập hợp pháp, ưu tiên định dạng và loại bỏ trùng lặp...")

    filtered = filter_and_prioritize_books(
        raw_books,
        preferred_format=preferred_format,
        max_results=limit,
    )
    return filtered, source_counts, warnings
