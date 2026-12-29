# Ghi chú tham khảo: Luka-Loop vs. SmartPDF

- **Ngày ghi chú:** 2026-11-29
- **Repo tham khảo:** [kiencang/Luka-Loop](https://github.com/kiencang/Luka-Loop) (MIT License cho mã nguồn tự viết trong `tools/src/`, PyMuPDF theo AGPL-3.0)
- **Repo liên quan (bản mạnh hơn cho PDF scan):** [kiencang/Max-Luka-Loop](https://github.com/kiencang/Max-Luka-Loop)
- **Mục tiêu:** Lưu lại các điểm hay từ `Luka-Loop` để nghiên cứu và nâng cấp cho `SmartPDF` (`services/smart-pdf/backend/book_translator.py`) sau này.

---

## 1. Tóm tắt kiến trúc của Luka-Loop

`Luka-Loop` không phải web app hay backend dịch thuật, mà là bộ **Agent Skill + CLI portable cho Windows** (`extract_assets.exe` build bằng PyInstaller + wrapper PowerShell, ~30MB), chạy dựa trên AI Agent trong IDE/Desktop (Antigravity, Claude Code, Cursor, Goose).

- **Chế độ mặc định (`pdf-to-html-vi`):** Tách ảnh/biểu đồ bằng PyMuPDF → Agent dịch sang HTML đọc mượt (reflowable) kèm `tools/reader_shell.html` + MathJax → nhúng ảnh Base64 → Auto-QA → xuất PDF bằng Headless Edge/Chrome (`tools/src/pdf_export.py`).
- **Chế độ giữ thiết kế (`pdf-to-html-vi-layout`):** Tách 2 pha để tiết kiệm token:
  1. Tách ảnh + Agent dịch nội dung sang Markdown trung gian.
  2. Agent tự viết lại HTML/CSS cô lập từng trang mô phỏng bố cục bản gốc (nhiều cột, bảng, lề, màu sắc), bỏ qua `reader_shell.html`, rồi nhúng ảnh Base64 + Auto-QA + in PDF qua Headless Edge/Chrome.
- **Giới hạn thực tế:** Tối ưu cho tài liệu ngắn (<50 trang, trần cứng 300 trang / 1.000 hình), chỉ hỗ trợ Windows, không có OCR chuyên sâu hay glossary tự động toàn sách.

---

## 2. So sánh nhanh với SmartPDF hiện tại

| Tiêu chí | SmartPDF (`book_translator.py`) | Luka-Loop |
|---|---|---|
| **Cơ chế giữ layout** | In-place redaction & re-typesetting trực tiếp trên PDF gốc (`add_redact_annot` + `insert_textbox`). | Tách ảnh → tái tạo lại bằng HTML/CSS → Headless Chrome/Edge in ra PDF. |
| **Độ trung thực vector/TOC** | 100% nguyên bản vector, nền, hình vẽ và TOC bookmarks. | Tái tạo bằng CSS, ảnh cắt nhúng Base64. |
| **Chống tràn chữ tiếng Việt** | Phải tự co cỡ chữ (min 65%) nếu bản dịch dài hơn bounding box gốc. | Tự giãn dòng mượt bằng HTML/CSS, có bản HTML đọc trên web/mobile rất tốt. |
| **Quy mô & Tự động hóa** | Sách dày 500+ trang, Web/API/MCP, 9router async batch, Glossary chuyên ngành + chế độ song ngữ (`bilingual_dual`). | Tài liệu ngắn <50 trang, chạy thủ công qua khung chat desktop Agent. |

---

## 3. Các ý tưởng cần nghiên cứu & làm sau cho SmartPDF

### A. Nâng cấp tách hình/biểu đồ (`figure_detector`)
- [ ] Đọc mã nguồn thư mục `tools/src/figure_detector/` của `Luka-Loop` (thuần PyMuPDF + heuristics, giấy phép MIT):
  - `vector.py` & `raster.py`: phát hiện hình vẽ vector phức tạp và ảnh raster.
  - `captions.py` & `caption_match.py`: ghép caption với hình/bảng.
  - `running_heads.py`: nhận diện header/footer lặp lại để tránh dịch nhầm hoặc cắt nhầm.
  - `merge.py` & `geometry.py`: gộp các vùng đồ họa gần nhau thành 1 figure hoàn chỉnh.
- [ ] Đánh giá khả năng tích hợp vào `pdf_analyzer.py` / `book_translator.py` của SmartPDF để tránh redact đè lên nhãn bên trong biểu đồ vector.

### B. Thêm chế độ xuất HTML đọc mượt (Reflowable HTML + Reader Shell)
- [ ] Bổ sung output mode mới cho SmartPDF (bên cạnh `inplace` và `bilingual_dual`): **`html_reflow`** (xuất file `.html` tự chứa Base64 + MathJax + giao diện đọc sạch kiểu `reader_shell.html`).
- [ ] Phù hợp cho nhu cầu đọc tài liệu/sách dịch trên **điện thoại, iPad, trình duyệt** mà không bị chữ nhỏ do bó hẹp trong bounding box PDF gốc.
- [ ] Tham khảo thêm `tools/src/html_qa.py` (kiểm tra link ảnh gãy, thẻ lỗi, bảo mật) và `tools/src/mathjax_guard.py` (bảo vệ công thức LaTeX không bị hỏng khi render HTML).

### C. Xuất PDF từ HTML (tùy chọn cho chế độ đọc mượt)
- [ ] Nếu triển khai chế độ `html_reflow`, cân nhắc thêm bước xuất PDF sạch từ HTML bằng Headless Chromium (Playwright / Chrome headless trong container Linux của SmartPDF) để người dùng có thêm lựa chọn PDF dàn trang thoáng thay vì chỉ in-place.

