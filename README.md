# 📚 Book Downloader Automation

Ứng dụng tìm kiếm và tải tự động tối đa **200 cuốn sách hợp pháp** (Open Access & Public Domain) theo chủ đề bất kỳ, xây dựng bằng **Python + Streamlit + SQLite**.

## Tính năng chính

- **Tìm kiếm đa nguồn hợp pháp (không cần API key):**
  - **OpenAlex Open Access Books (DOAB / OAPEN / SpringerOpen / arXiv / nhà xuất bản OA)** — sách học thuật Open Access có giấy phép Creative Commons & link PDF trực tiếp
  - **Open Library** (chỉ lấy sách `public` & `public_scan`, không lấy sách mượn DRM)
  - **Internet Archive Open Access Books** (sách Public Domain & Open Access PDF/EPUB không hạn chế truy cập)
  - **Project Gutenberg (Gutendex)** (sách Public Domain EPUB/PDF)
- **Lọc thông minh & chuẩn hóa:**
  - Ưu tiên định dạng **PDF** (có thể chọn ưu tiên **EPUB**), tự động dự phòng định dạng còn lại khi một định dạng không khả dụng.
  - Tự động loại bỏ sách trùng theo **ISBN** hoặc **Tiêu đề + Tác giả**.
  - Kiểm tra quyền truy cập/giấy phép hợp pháp; không vượt CAPTCHA, paywall hay DRM.
- **Tải tự động tốc độ cao & an toàn:**
  - Tải song song 4 luồng (`ThreadPoolExecutor`) bằng streaming để tiết kiệm RAM.
  - Tự động tạo thư mục riêng theo chủ đề trong `downloads/`.
  - Kiểm tra chữ ký file (`%PDF-`, cấu trúc ZIP cho EPUB) để loại bỏ trang HTML giả mạo PDF.
  - Timeout và tự động thử lại tối đa 3 lần khi gặp lỗi mạng tạm thời.
  - Hỗ trợ **Tạm dừng / Tiếp tục (Pause / Resume)** và **Thử lại sách lỗi** trực tiếp trên giao diện không bị treo.
  - Lưu trạng thái vào **SQLite (`database/books.db`)** — khởi động lại ứng dụng vẫn khôi phục và tải tiếp mà không tải trùng.
- **Xuất metadata tự động:** Tạo file `metadata.csv` (UTF-8 có BOM, mở tốt trên Excel với tiếng Việt) trong mỗi thư mục chủ đề.

## Cách chạy nhanh (Windows)

Chỉ cần **double-click** vào file `start.bat`:

1. Tự động kiểm tra Python 3.12+.
2. Tự động tạo môi trường ảo `.venv` nếu chưa có.
3. Tự động cài đặt thư viện cần thiết từ `requirements.txt`.
4. Tự động chạy Streamlit và mở giao diện trên trình duyệt tại `http://localhost:8501`.

## Cách chạy thủ công (tùy chọn)

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -m streamlit run app.py
```

## Cấu trúc dự án

```text
auto_download/
├── app.py                  # Giao diện Streamlit tối giản một màn hình
├── config.py               # Cấu hình tìm kiếm, tải file và giới hạn luồng
├── requirements.txt        # Thư viện Python cần thiết
├── start.bat               # Khởi chạy tự động bằng double-click trên Windows
├── README.md               # Tài liệu hướng dẫn sử dụng
├── .streamlit/
│   └── config.toml         # Cấu hình giao diện và trình duyệt Streamlit
├── database/
│   ├── db.py               # Quản lý SQLite và khôi phục trạng thái tải
│   └── books.db            # Cơ sở dữ liệu (tự tạo khi chạy)
├── services/
│   ├── models.py           # Mô hình dữ liệu sách
│   ├── search.py           # Tích hợp API thực tế (OAPEN, DOAB, Open Library, Gutenberg)
│   ├── filter.py           # Chuẩn hóa, lọc bản quyền, ưu tiên định dạng, chống trùng
│   ├── downloader.py       # Tải streaming đa luồng, kiểm tra file, retry, Pause/Resume
│   └── metadata.py         # Xuất metadata.csv theo từng chủ đề
└── downloads/              # Thư mục lưu sách tải xuống theo từng chủ đề
```

## Định dạng `metadata.csv`

Mỗi thư mục chủ đề trong `downloads/<ten_chu_de>/` chứa file `metadata.csv` gồm các cột:

`Title`, `Author`, `ISBN`, `Publication Year`, `Format`, `Source`, `License`, `Download URL`, `Local File Path`, `Download Status`.

