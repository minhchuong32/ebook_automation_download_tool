"""Book Downloader Automation — Streamlit single-screen web application."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

from config import (
    DEFAULT_BOOK_LIMIT,
    DOWNLOADS_DIR,
    MAX_BOOK_LIMIT,
    STATUS_COMPLETED,
    STATUS_DOWNLOADING,
    STATUS_FAILED,
    STATUS_PAUSED,
    STATUS_PENDING,
    STATUS_SKIPPED,
    SUPPORTED_FORMATS,
)
from database.db import BookDatabase, get_database
from services.downloader import DownloadManager
from services.filter import format_file_size, normalize_topic_key, sanitize_filename
from services.metadata import export_metadata_csv
from services.search import search_books

st.set_page_config(
    page_title="Book Downloader Automation",
    page_icon="📚",
    layout="wide",
    initial_sidebar_state="collapsed",
)

CUSTOM_CSS = """
<style>
    .block-container {
        max-width: 1280px;
        padding-top: 1.5rem;
        padding-bottom: 2.5rem;
    }
    .app-header {
        margin-bottom: 1.2rem;
    }
    .app-title {
        font-size: 1.9rem;
        font-weight: 700;
        margin: 0;
        letter-spacing: -0.02em;
    }
    .app-subtitle {
        color: #64748b;
        font-size: 0.95rem;
        margin-top: 0.25rem;
    }
    div[data-testid="stMetric"] {
        background: #f8fafc;
        border: 1px solid #e2e8f0;
        border-radius: 10px;
        padding: 0.75rem 1rem;
    }
    @media (prefers-color-scheme: dark) {
        div[data-testid="stMetric"] {
            background: #1e293b;
            border-color: #334155;
        }
        .app-subtitle {
            color: #94a3b8;
        }
    }
</style>
"""
st.markdown(CUSTOM_CSS, unsafe_allow_html=True)

STATUS_LABELS = {
    STATUS_PENDING: "⏳ Chờ tải",
    STATUS_DOWNLOADING: "⬇️ Đang tải",
    STATUS_COMPLETED: "✅ Đã tải",
    STATUS_FAILED: "❌ Thất bại",
    STATUS_PAUSED: "⏸️ Tạm dừng",
    STATUS_SKIPPED: "⏭️ Bỏ qua",
}


@st.cache_resource
def init_backend() -> tuple[BookDatabase, DownloadManager]:
    """Initialize shared SQLite DB and background DownloadManager once per server process."""
    db = get_database()
    db.recover_interrupted_downloads()
    DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
    manager = DownloadManager(db)
    return db, manager


def open_folder_in_explorer(folder_path: str | Path) -> tuple[bool, str]:
    """Open the topic download directory in the native OS file explorer."""
    path = Path(folder_path)
    path.mkdir(parents=True, exist_ok=True)
    try:
        if sys.platform.startswith("win"):
            os.startfile(str(path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)])
        else:
            subprocess.Popen(["xdg-open", str(path)])
        return True, ""
    except OSError as exc:
        return False, str(exc)


def handle_search_and_download(
    db: BookDatabase,
    manager: DownloadManager,
    query: str,
    max_results: int,
    preferred_format: str,
) -> None:
    """Execute search, persist books, export metadata.csv, and launch background download."""
    cleaned_query = query.strip()
    if not cleaned_query:
        st.warning("Vui lòng nhập chủ đề tìm kiếm trước khi bắt đầu.")
        return

    status_box = st.status(
        f"Đang tìm sách hợp pháp cho chủ đề: **{cleaned_query}**...",
        expanded=True,
    )
    with status_box:
        def _log_progress(msg: str) -> None:
            st.write(msg)

        books, source_counts, warnings = search_books(
            query=cleaned_query,
            preferred_format=preferred_format,
            max_results=max_results,
            progress_callback=_log_progress,
        )

        st.session_state["last_source_counts"] = source_counts
        st.session_state["last_search_warnings"] = warnings

        if not books:
            status_box.update(
                label="Không tìm thấy sách Open Access/Public Domain phù hợp.",
                state="error",
                expanded=True,
            )
            st.session_state["search_notice"] = (
                "warning",
                f"Không tìm thấy sách hợp pháp có link tải PDF/EPUB cho chủ đề \"{cleaned_query}\". "
                "Hãy thử từ khóa ngắn hơn hoặc dùng tiếng Anh (ví dụ: python, artificial intelligence, economics, biology).",
            )
            return

        folder_name = sanitize_filename(cleaned_query, max_length=80)
        folder_path = DOWNLOADS_DIR / folder_name
        folder_path.mkdir(parents=True, exist_ok=True)

        topic_id = db.upsert_topic(
            query=cleaned_query,
            normalized_query=normalize_topic_key(cleaned_query),
            folder_path=str(folder_path),
            preferred_format=preferred_format,
            max_results=max_results,
        )
        db.save_books(topic_id, books)
        saved_books = db.get_books_for_topic(topic_id)
        export_metadata_csv(folder_path, saved_books)

        st.session_state["selected_topic_id"] = topic_id
        pdf_count = sum(1 for b in saved_books if b.book_format == "PDF")
        epub_count = sum(1 for b in saved_books if b.book_format == "EPUB")

        summary_msg = (
            f"Đã tìm thấy **{len(saved_books)}** cuốn sách hợp pháp "
            f"({pdf_count} PDF, {epub_count} EPUB). Đang tự động tải xuống..."
        )
        if preferred_format == "PDF" and pdf_count == 0 and epub_count > 0:
            summary_msg += " (Chủ đề này chưa có bản PDF hợp pháp, hệ thống tự chuyển sang EPUB.)"

        status_box.update(label="Tìm kiếm hoàn tất — đã bắt đầu tải tự động!", state="complete", expanded=False)
        st.session_state["search_notice"] = ("info", summary_msg)

    manager.start_topic_download(topic_id, include_failed=False)


def render_progress_and_results(db: BookDatabase, manager: DownloadManager, topic_id: int) -> None:
    """Render live download progress, controls, and results table for a topic."""
    topic = db.get_topic(topic_id)
    if not topic:
        st.info("Chưa có dữ liệu chủ đề nào. Nhập chủ đề phía trên và bấm **Search & Download** để bắt đầu.")
        return

    stats = db.get_topic_stats(topic_id)
    total = stats["total"]
    completed = stats["completed"]
    failed = stats["failed"]
    downloading = stats["downloading"]
    pending = stats["pending"] + stats["paused"]
    processed = completed + failed + stats["skipped"]
    progress_ratio = (processed / total) if total > 0 else 0.0
    progress_pct = round(progress_ratio * 100, 1)

    is_active_topic = manager.is_running and manager.active_topic_id == topic_id
    is_paused_topic = is_active_topic and manager.is_paused

    # Section C: Download Progress
    st.subheader(f"Tiến trình tải — {topic['query']}")

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Tổng sách tìm thấy", total)
    m2.metric("Tải thành công", completed)
    m3.metric("Thất bại", failed)
    m4.metric("Đang tải / Chờ", f"{downloading} / {pending}")
    m5.metric("Tiến trình", f"{progress_pct}%")

    if is_paused_topic:
        bar_text = f"Đang tạm dừng ({processed}/{total} cuốn — {progress_pct}%)"
    elif is_active_topic:
        bar_text = f"Đang tải xuống song song ({processed}/{total} cuốn — {progress_pct}%)"
    elif total > 0 and pending == 0 and downloading == 0:
        bar_text = f"Hoàn tất ({completed} thành công, {failed} thất bại)"
    else:
        bar_text = f"Sẵn sàng tiếp tục ({completed}/{total} đã tải — {progress_pct}%)"

    st.progress(min(1.0, max(0.0, progress_ratio)), text=bar_text)

    # Completion / status banner
    if total > 0 and not is_active_topic and pending == 0 and downloading == 0:
        if failed == 0:
            st.success(f"Đã tải xong toàn bộ {completed}/{total} cuốn sách! File metadata.csv đã được cập nhật.")
        else:
            st.warning(
                f"Đã xử lý xong {total} cuốn: {completed} thành công, {failed} thất bại. "
                "Bạn có thể xem chi tiết lỗi bên dưới hoặc bấm **Thử lại sách lỗi**."
            )
    elif not is_active_topic and pending > 0:
        st.info(
            f"Còn {pending} cuốn chưa tải (được lưu trạng thái trong SQLite). "
            "Bấm **Tiếp tục tải** để tiếp tục từ điểm dừng."
        )

    # Control buttons
    c1, c2, c3, c4 = st.columns([1.2, 1.2, 1.4, 1.4])
    with c1:
        if is_active_topic and not is_paused_topic:
            if st.button("⏸️ Tạm dừng (Pause)", use_container_width=True, key=f"pause_{topic_id}"):
                manager.pause()
                st.rerun()
        elif is_paused_topic:
            if st.button("▶️ Tiếp tục (Resume)", type="primary", use_container_width=True, key=f"resume_{topic_id}"):
                manager.resume()
                st.rerun()
        elif pending > 0:
            if st.button("▶️ Tiếp tục tải", type="primary", use_container_width=True, key=f"continue_{topic_id}"):
                manager.start_topic_download(topic_id, include_failed=False)
                st.rerun()
        else:
            st.button("⏸️ Tạm dừng (Pause)", disabled=True, use_container_width=True, key=f"pause_dis_{topic_id}")

    with c2:
        if st.button(
            f"🔄 Thử lại sách lỗi ({failed})",
            disabled=(failed == 0 or is_active_topic),
            use_container_width=True,
            key=f"retry_{topic_id}",
        ):
            manager.start_topic_download(topic_id, include_failed=True)
            st.rerun()

    with c3:
        if st.button("📂 Mở thư mục sách", use_container_width=True, key=f"open_dir_{topic_id}"):
            ok, err = open_folder_in_explorer(topic["folder_path"])
            if not ok:
                st.error(f"Không mở được thư mục: {err}")

    with c4:
        csv_path = Path(topic["folder_path"]) / "metadata.csv"
        if not csv_path.is_file():
            export_metadata_csv(topic["folder_path"], db.get_books_for_topic(topic_id))
        if csv_path.is_file():
            st.download_button(
                "📄 Tải metadata.csv",
                data=csv_path.read_bytes(),
                file_name=f"metadata_{Path(topic['folder_path']).name}.csv",
                mime="text/csv",
                use_container_width=True,
                key=f"dl_csv_{topic_id}",
            )

    st.caption(f"📁 Thư mục lưu trữ: `{topic['folder_path']}`")

    # Section B: Search Results Table
    books = db.get_books_for_topic(topic_id)
    st.subheader(f"Danh sách sách ({len(books)})")

    filter_col1, filter_col2 = st.columns([2, 1])
    with filter_col1:
        status_filter = st.radio(
            "Lọc theo trạng thái",
            options=["Tất cả", "Đã tải", "Đang tải / Chờ", "Thất bại"],
            horizontal=True,
            label_visibility="collapsed",
            key=f"status_filter_{topic_id}",
        )
    with filter_col2:
        format_filter = st.selectbox(
            "Lọc định dạng",
            options=["Tất cả định dạng", "PDF", "EPUB"],
            label_visibility="collapsed",
            key=f"fmt_filter_{topic_id}",
        )

    filtered_books = []
    for b in books:
        if status_filter == "Đã tải" and b.status != STATUS_COMPLETED:
            continue
        if status_filter == "Đang tải / Chờ" and b.status not in (STATUS_DOWNLOADING, STATUS_PENDING, STATUS_PAUSED):
            continue
        if status_filter == "Thất bại" and b.status != STATUS_FAILED:
            continue
        if format_filter != "Tất cả định dạng" and b.book_format != format_filter:
            continue
        filtered_books.append(b)

    if filtered_books:
        rows = [
            {
                "Tên sách": b.title,
                "Tác giả": b.author,
                "Năm XB": b.publication_year or "—",
                "Định dạng": b.book_format,
                "Dung lượng": format_file_size(b.file_size),
                "Nguồn tải": b.source,
                "Giấy phép / Quyền truy cập": b.license_info,
                "Trạng thái": STATUS_LABELS.get(b.status, b.status),
                "Chi tiết lỗi": b.error_message,
            }
            for b in filtered_books
        ]
        df = pd.DataFrame(rows)
        st.dataframe(
            df,
            use_container_width=True,
            hide_index=True,
            height=440,
            column_config={
                "Tên sách": st.column_config.TextColumn(width="large"),
                "Tác giả": st.column_config.TextColumn(width="medium"),
                "Năm XB": st.column_config.TextColumn(width="small"),
                "Định dạng": st.column_config.TextColumn(width="small"),
                "Dung lượng": st.column_config.TextColumn(width="small"),
                "Nguồn tải": st.column_config.TextColumn(width="small"),
                "Giấy phép / Quyền truy cập": st.column_config.TextColumn(width="medium"),
                "Trạng thái": st.column_config.TextColumn(width="small"),
                "Chi tiết lỗi": st.column_config.TextColumn(width="large"),
            },
        )
    else:
        st.info("Không có cuốn sách nào khớp với bộ lọc hiện tại.")

    failed_books = [b for b in books if b.status == STATUS_FAILED]
    if failed_books:
        with st.expander(f"Chi tiết lỗi tải xuống ({len(failed_books)} cuốn)", expanded=False):
            for fb in failed_books:
                st.markdown(f"- **{fb.title}** ({fb.source} · {fb.book_format}): `{fb.error_message}`")


def main() -> None:
    db, manager = init_backend()

    # Header
    st.markdown(
        """
        <div class="app-header">
            <div class="app-title">📚 Book Downloader Automation</div>
            <div class="app-subtitle">
                Tìm kiếm &amp; tải tự động tối đa 200 cuốn sách hợp pháp từ Open Library, Project Gutenberg, DOAB / OpenAlex và Internet Archive Open Access.
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # Section A: Search Section
    with st.container(border=True):
        with st.form("search_form", clear_on_submit=False):
            col_q, col_n, col_fmt, col_btn = st.columns([3.4, 1.1, 1.2, 1.5], vertical_alignment="bottom")
            with col_q:
                query_input = st.text_input(
                    "Chủ đề tìm kiếm",
                    placeholder="Ví dụ: machine learning, python, philosophy, kinh tế...",
                )
            with col_n:
                limit_input = st.number_input(
                    "Số lượng sách",
                    min_value=1,
                    max_value=MAX_BOOK_LIMIT,
                    value=DEFAULT_BOOK_LIMIT,
                    step=10,
                )
            with col_fmt:
                format_input = st.selectbox(
                    "Định dạng ưu tiên",
                    options=list(SUPPORTED_FORMATS),
                    index=0,
                )
            with col_btn:
                submitted = st.form_submit_button(
                    "🚀 Search & Download",
                    type="primary",
                    use_container_width=True,
                )

    if submitted:
        handle_search_and_download(
            db=db,
            manager=manager,
            query=query_input,
            max_results=int(limit_input),
            preferred_format=str(format_input),
        )

    # Show search notices & source warnings cleanly
    notice = st.session_state.get("search_notice")
    if notice:
        level, msg = notice
        if level == "warning":
            st.warning(msg)
        else:
            st.info(msg)

    warnings = st.session_state.get("last_search_warnings") or []
    if warnings:
        with st.expander(f"Lưu ý từ các nguồn API ({len(warnings)})", expanded=False):
            for w in warnings:
                st.write(f"- {w}")

    # Saved topics switcher (enables seamless recovery after app restart)
    topics = db.get_topics()
    if not topics:
        st.info(
            "Nhập một chủ đề bất kỳ ở trên và bấm **Search & Download** — hệ thống sẽ tự động tìm kiếm, "
            "lọc bản quyền hợp pháp, ưu tiên PDF và tải xuống vào thư mục `downloads/`."
        )
        return

    topic_ids = [t["id"] for t in topics]
    if "selected_topic_id" not in st.session_state or st.session_state["selected_topic_id"] not in topic_ids:
        st.session_state["selected_topic_id"] = manager.active_topic_id or topic_ids[0]

    if len(topics) > 1:
        topic_labels = {
            t["id"]: (
                f"{t['query']} — {t['completed_books'] or 0}/{t['total_books'] or 0} đã tải "
                f"(ưu tiên {t['preferred_format']})"
            )
            for t in topics
        }
        selected_id = st.selectbox(
            "Chủ đề đã lưu (tự động khôi phục khi khởi động lại)",
            options=topic_ids,
            index=topic_ids.index(st.session_state["selected_topic_id"]),
            format_func=lambda tid: topic_labels[tid],
        )
        st.session_state["selected_topic_id"] = selected_id

    active_topic_id = int(st.session_state["selected_topic_id"])

    # Use auto-refreshing fragment ONLY while a download is running so UI stays responsive and lightweight
    is_currently_active = manager.is_running and manager.active_topic_id == active_topic_id
    poll_interval = 1.5 if is_currently_active else None
    if is_currently_active:
        st.session_state["was_downloading_topic"] = active_topic_id

    @st.fragment(run_every=poll_interval)
    def live_dashboard() -> None:
        render_progress_and_results(db, manager, active_topic_id)
        if (
            poll_interval is not None
            and st.session_state.get("was_downloading_topic") == active_topic_id
            and not (manager.is_running and manager.active_topic_id == active_topic_id)
        ):
            st.session_state["was_downloading_topic"] = None
            st.rerun()

    live_dashboard()


if __name__ == "__main__":
    main()
