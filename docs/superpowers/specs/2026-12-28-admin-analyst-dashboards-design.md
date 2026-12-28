# CampusFlow — Thiết kế nâng cấp Dashboard Admin & Analyst

- **Ngày:** 2026-12-28
- **Phạm vi:** Chỉ nâng cấp 2 trang `/admin` và `/analyst` (không sửa schema, `roles.sql`, `views.sql`, Guard, Owner, Login hay các trang quản trị CRUD khác).
- **Stack:** Flask + Jinja2 + Bootstrap 5.3.3 + Chart.js 4.4.1 (không thêm build step hay dependency mới).

---

## 1. Mục tiêu & lý do

Hiện tại trang **Admin** (`/admin`) chỉ có 3 biểu đồ Chart.js mặc định (không KPI, không legend/tooltip rõ, không empty state), còn trang **Analyst** (`/analyst`) mới có 2 bảng HTML thuần. Trong khi đó, 3 view ẩn danh `v_an_sessions`, `v_an_events`, `v_an_alerts` đã có sẵn đầy đủ dữ liệu và quyền cho cả `r_admin` lẫn `r_analyst` (đáp ứng FR12, FR14, FR15).

**Mục tiêu:**
- Tách rõ trọng tâm **Admin** (giám sát vận hành hiện tại) và **Analyst** (phân tích xu hướng & hiệu quả cổng).
- Nâng tầm UI/UX theo nguyên tắc `ui-ux-pro-max` nhưng giữ code gọn nhẹ, dễ kiểm thử, phù hợp dự án ngắn ngày.
- Không đụng chạm các phần khác của ứng dụng.

**Không nằm trong phạm vi (Non-goals):**
- Không sửa database schema, triggers, views, hay permissions.
- Không thêm API JSON/AJAX riêng (dùng server-rendered + GET query params cho bộ lọc).
- Không thêm build tool (npm/Vite/Tailwind) hay framework frontend mới.
- Không chỉnh sửa giao diện của Guard, Owner, Login, People, Vehicles, Permits, Blacklist.

**Ràng buộc bắt buộc (Anti-goals / Constraints):**
- Mọi route mới (nếu có, ví dụ `/analyst/export.csv`) phải bắt đầu bằng `/analyst/` hoặc `/admin/` để vượt qua test bảo mật tự động `W1`, `W2` trong `app/test_web.py`.
- Không lộ thông tin định danh cá nhân/biển số: chỉ truy vấn `v_an_sessions`, `v_an_events`, `v_an_alerts`.
- Giữ `Cache-Control: no-store` và CSRF protection hiện có của `app/web.py`.
- Bắt buộc có `tabular-nums`, màu sắc thân thiện người mù màu, độ tương phản ≥ 4.5:1 cho chữ, ≥ 3:1 cho biểu đồ, và không phụ thuộc hoàn toàn vào màu để truyền thông tin.

---

## 2. Các hướng đã cân nhắc

| Hướng | Mô tả | Đánh đổi | Quyết định |
|---|---|---|---|
| **A. Server-rendered + `app/analytics.py` & static helper** | Tách query vào `app/analytics.py`; thêm `app/static/dashboard.css` và `app/static/charts.js` dùng chung; bộ lọc GET tải lại trang. | Rất gọn, sạch, dễ test, nâng cấp UX rõ rệt. Không có hiệu ứng chuyển dữ liệu AJAX mượt mà. | **Đã chọn** |
| B. Sửa inline trong 2 template | Giữ SQL trong `web.py`, viết Chart.js thẳng trong HTML. | Nhanh hơn chút nhưng lặp code và khó đồng bộ style. | Loại |
| C. Tách JSON API + AJAX | Tạo thêm các route `/admin/api/*`, `/analyst/api/*`. | Mượt khi lọc nhưng phát sinh nhiều route, loading/error state, quá nặng cho phạm vi ngắn ngày. | Loại |

---

## 3. Thiết kế chi tiết

### 3.1. Hệ thống giao diện (`app/static/dashboard.css`)
Tạo style tối giản, chuyên nghiệp trên nền Bootstrap 5.3 hiện có (không phá vỡ CSS của các trang khác):
- **Design tokens (CSS variables):** nền mặt thẻ `--cf-surface: #ffffff`, viền mảnh `--cf-border: #e2e8f0`, chữ chính `--cf-ink: #0f172a`, chữ phụ `--cf-muted: #475569`, lưới biểu đồ `--cf-grid: #e2e8f0`.
- **Bảng màu biểu đồ (colorblind-safe, dựa trên Okabe-Ito / Slate):**
  - Primary (Entries / Series 1): `#0f4c81` (Deep Blue)
  - Secondary (Exits / Series 2): `#0d9488` (Teal)
  - Accent (7-day MA / Highlight): `#d97706` (Amber)
  - Danger (Rejected / Overstayed): `#dc2626` (Crimson)
  - Neutral series palette: `#0f4c81`, `#0d9488`, `#d97706`, `#64748b`, `#7c3aed`.
- **KPI Card:** nền trắng, viền mảnh bo góc `10px`, label nhỏ viết hoa nhẹ (`0.75rem`, tracking nhẹ), số lớn (`1.75rem`, weight `600`, `font-variant-numeric: tabular-nums`), dòng phụ ngữ cảnh (ví dụ `"so với 14 ngày qua"`, `"chưa xử lý"`). Không dùng emoji làm icon (chỉ dùng SVG inline mảnh nếu cần).
- **Chart Card:** padding chuẩn `16px–20px`, tiêu đề + phụ đề giải thích đơn vị/mốc thời gian, chiều cao vùng vẽ cố định (`height: 260px` hoặc `280px`) để tránh giật layout (CLS).
- **Empty State:** khung căn giữa dịu mắt với thông điệp rõ ràng (`"Chưa có dữ liệu trong khoảng thời gian này"`) thay vì vẽ trục trống.
- **Responsive:** Desktop 4 KPI / hàng, tablet 2 KPI / hàng, mobile 1–2 KPI / hàng; biểu đồ tự co giãn qua `maintainAspectRatio: false`.

### 3.2. Helper Chart.js (`app/static/charts.js`)
Đóng gói toàn bộ cấu hình dùng chung để 2 template ngắn và nhất quán:
- Tôn trọng `window.matchMedia('(prefers-reduced-motion: reduce)').matches` (tắt animation khi người dùng bật giảm chuyển động).
- Helper:
  - `renderEmpty(canvasId, message)` — ẩn `<canvas>` và hiển thị empty state khi dữ liệu rỗng hoặc toàn 0.
  - `cfBar(canvasId, labels, datasets, opts)` — cột đứng / xếp chồng / cột ngang (`indexAxis: 'y'`), lưới mờ, tooltip hiển thị giá trị chính xác.
  - `cfLine(canvasId, labels, datasets, opts)` — đường mượt vừa phải (`tension: 0.25`), không tô gradient rối mắt, hỗ trợ trục phụ/đường trung bình.
  - `cfComboDaily(canvasId, data)` — vẽ Entries (bar/line), Exits (line), và Moving Average 7 ngày (dashed amber line).
- Format số kiểu `Intl.NumberFormat('vi-VN')` hoặc gọn nhất quán với ngôn ngữ trang (`en-US` vì toàn bộ UI CampusFlow hiện dùng tiếng Anh).

> **Lưu ý ngôn ngữ UI:** Toàn bộ template hiện tại (`base.html`, `admin/*`, `analyst/*`, `guard/*`, `owner/*`) đang dùng **tiếng Anh**. Giữ nguyên **tiếng Anh** trên 2 dashboard để đồng nhất 100% với phần còn lại của app.

### 3.3. Module truy vấn (`app/analytics.py`)
Chỉ truy vấn trên 3 view `v_an_sessions`, `v_an_events`, `v_an_alerts` bằng tham số hóa (`%s`). Mọi `Decimal` / `date` đều được chuyển sang `int` / `float` / `str` trước khi gửi vào template.

**Hàm cho Admin (`get_admin_dashboard(conn)`):**
1. **KPIs:**
   - `on_campus`: số phiên `exit_time IS NULL`
   - `open_alerts`: số cảnh báo `resolved_at IS NULL`
   - `overstaying`: số phiên `exit_time IS NULL AND overstayed = 1`
   - `rejected_today`: số sự kiện `result = 'REJECTED' AND DATE(event_time) = CURDATE()`
2. **Charts:**
   - `campus`: xe đang trong trường, group by `vehicle_type, person_type` (stacked bar).
   - `daily_14`: lượt vào (entries) và lượt ra (exits) 14 ngày gần nhất (lấp đầy đủ các ngày có giá trị 0 bằng Python để đường line liên tục, không bị nhảy ngày).
   - `alerts`: cảnh báo theo `alert_type` tách 2 series `Open` và `Resolved` (horizontal stacked bar).

**Hàm cho Analyst (`get_analyst_dashboard(conn, days=14, gate=None)`):**
- Tham số hợp lệ: `days` chỉ nhận `{7, 14, 30, 90}` (mặc định `14`); `gate` phải nằm trong danh sách cổng thực tế từ DB (nếu không hợp lệ thì về `None` = tất cả cổng).
1. **KPIs (trong khoảng `days` & cổng đã chọn):**
   - `total_entries`: tổng lượt vào
   - `avg_dwell_min`: thời gian đỗ trung bình của phiên đã ra (`ROUND(AVG(dwell_minutes))`)
   - `overstay_count`: số phiên `overstayed = 1`
   - `reject_rate`: tỷ lệ `REJECTED / tổng sự kiện` (%)
2. **Charts:**
   - `daily`: Entries, Exits theo ngày + đường `7-day avg` (tính từ chuỗi tổng traffic đã fill 0 ngày bằng Python để đơn giản, chính xác, không lệch khi thiếu ngày).
   - `peak_hours`: lượt vào theo giờ `0..23` (bar chart, highlight giờ cao nhất).
   - `campus`: xe đang trong trường hiện tại theo `vehicle_type × person_type` (FR12, stacked bar).
   - `dwell`: thời gian đỗ TB (phút) và số lượt quá giờ theo `person_type` (FR15, grouped/horizontal bar).
   - `rejects`: lý do bị từ chối trong khoảng `days`, sắp xếp giảm dần (FR15, horizontal bar).
3. **Bảng dữ liệu đối chiếu (accessibility + verification):**
   - Bảng `Vehicles on campus now` (`vehicle_type`, `person_type`, `count`).
   - Bảng `Daily traffic summary` (`day`, `entries`, `exits`, `7-day avg`).
   - Bảng `Gate performance & cross-gate exits` (`entry_gate`, `exit_gate`, `exits`) khi có dữ liệu.
4. **Xuất CSV (`/analyst/export.csv`):**
   - Dùng đúng filter `days` và `gate` hiện tại.
   - Xuất bảng thống kê theo ngày (`date, gate, entries, exits, avg_7d`) với `Content-Type: text/csv; charset=utf-8` và `Content-Disposition: attachment; filename="campusflow_traffic_<days>d.csv"`.
   - Khớp quy tắc W1/W2 vì bắt đầu bằng `/analyst/`.

### 3.4. Danh sách file thay đổi (tối thiểu, đúng phạm vi)
| File | Thay đổi |
|---|---|
| `app/analytics.py` *(mới)* | Query helpers cho Admin & Analyst + CSV rows + list gates |
| `app/static/dashboard.css` *(mới)* | CSS tokens, KPI card, chart card, empty state, tabular nums |
| `app/static/charts.js` *(mới)* | Wrapper Chart.js dùng chung (màu, legend, tooltip, empty state, reduced motion) |
| `app/templates/base.html` | **Tùy chọn tối thiểu:** thêm `{% block extra_head %}{% endblock %}` (1 dòng trong `<head>`) — không đổi bất kỳ giao diện/route nào của các trang khác |
| `app/web.py` | Chỉ cập nhật route `admin_home`, `analyst_home` và thêm `analyst_export_csv` (`/analyst/export.csv`) |
| `app/templates/admin/dashboard.html` | Thay layout mới (4 KPI + 3 biểu đồ + quick links) |
| `app/templates/analyst/home.html` | Thay layout mới (filter bar + export CSV + 4 KPI + 5 biểu đồ + bảng đối chiếu) |
| `app/test_web.py` | Thêm kiểm tra cho `/admin`, `/analyst` (filter, invalid params fallback), `/analyst/export.csv` (role isolation đã tự động cover qua W1/W2) |

---

## 4. Xác minh (Verification)

1. Kiểm tra tự động qua `app/test_web.py` (W1, W2 đảm bảo `/analyst/export.csv` bắt buộc login & chặn chéo role 403; test mới cho KPI/filter/CSV).
2. Kiểm tra thủ công với dữ liệu demo (`sql/seed_demo.py`):
   - `/admin` hiển thị đúng 4 KPI, 3 biểu đồ, không tràn/lệch ở desktop & mobile.
   - `/analyst` đổi filter `7/14/30/90`, chọn cổng cụ thể, tải CSV mở được bằng Excel.
   - Khi DB rỗng hoặc chọn filter không có dữ liệu → hiển thị empty state gọn gàng thay vì biểu đồ lỗi/trống.
