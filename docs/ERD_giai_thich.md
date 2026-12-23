# Giải thích ERD — CampusFlow (bản v3.2, 20/12/2026)

Hệ thống quản lý xe ra vào nhiều cổng của VinUni.

## Tổng quan

ERD có **17 thực thể** và **37 quan hệ**, chia làm 6 nhóm:

| Nhóm | Thực thể |
|---|---|
| 1. Người và tài khoản | PERSON_TYPE, PERSON, APP_USER |
| 2. Xe và giấy tờ ra vào | VEHICLE_TYPE, VEHICLE, PERMIT, CARD, ACCESS_CODE |
| 3. Cổng và luật | GATE, GATE_LANE, ACCESS_POLICY |
| 4. Khách và hạn chế | GUEST_PASS, BLACKLIST |
| 5. Hoạt động ở cổng | PARKING_SESSION, GATE_EVENT |
| 6. Giám sát | ALERT, AUDIT_LOG |

**Cách đọc**

- Thuộc tính **in đậm** là khóa chính, dùng để phân biệt từng dòng.
- Đây là ERD mức logic: chỉ liệt kê thông tin của chính thực thể. Các cột khóa ngoại (ví dụ `vehicle_id` trong PERMIT) không ghi ở đây vì chúng được thể hiện bằng đường quan hệ trên sơ đồ.
- Biển số, mã thẻ, mã QR và số điện thoại **không bao giờ được lưu dạng gốc**:
  - `*_hmac`: dạng băm có khóa, dùng để tra cứu
  - `*_enc`: dạng mã hóa
  - `*_masked`: dạng che bớt để hiển thị (ví dụ 30A-\*\*\*45)

---

## Phần 1. Các thực thể và thuộc tính

### Nhóm 1. Người và tài khoản

#### PERSON_TYPE — Loại người

Danh mục cố định: STUDENT (sinh viên), TRAINEE (học viên AI Thực Chiến), FACULTY_STAFF (giảng viên/cán bộ), VISITOR (khách), DELIVERY (giao hàng).

| Thuộc tính | Ý nghĩa |
|---|---|
| **person_type_id** | Khóa |
| name | Tên loại |

#### PERSON — Người đã đăng ký với trường

Sinh viên, học viên, giảng viên, cán bộ. Khách và shipper **không** nằm ở đây (thông tin của họ nằm trong GUEST_PASS).

| Thuộc tính | Ý nghĩa |
|---|---|
| **person_id** | Khóa |
| full_name | Họ tên |
| email | Email (không trùng) |
| phone_enc | Số điện thoại đã mã hóa |
| status | ACTIVE / INACTIVE (không bao giờ xóa người, chỉ chuyển INACTIVE; khi đó xe của họ không vào được bằng thẻ, mã QR hay bảo vệ mở cổng, nhưng xe đang trong trường vẫn ra được) |

#### APP_USER — Tài khoản đăng nhập web

Một người có thể có nhiều tài khoản, nhưng mỗi vai trò chỉ một tài khoản. Ví dụ: bảo vệ có xe riêng sẽ có 1 tài khoản GUARD và 1 tài khoản OWNER.

| Thuộc tính | Ý nghĩa |
|---|---|
| **user_id** | Khóa |
| username | Tên đăng nhập (không trùng) |
| password_hash | Mật khẩu đã băm bằng bcrypt |
| role | GUARD (bảo vệ) / OWNER (chủ xe) / ADMIN / ANALYST (xem báo cáo) |
| is_active | Tài khoản còn dùng được không |

### Nhóm 2. Xe và giấy tờ ra vào

#### VEHICLE_TYPE — Loại xe

Hai giá trị: MOTORCYCLE (xe máy), CAR (ô tô).

| Thuộc tính | Ý nghĩa |
|---|---|
| **vehicle_type_id** | Khóa |
| name | Tên loại |

#### VEHICLE — Xe

Gồm cả xe đã đăng ký (có chủ) và xe khách (không có chủ).

| Thuộc tính | Ý nghĩa |
|---|---|
| **vehicle_id** | Khóa |
| plate_hmac | Biển số dạng băm, dùng để tra cứu |
| plate_enc | Biển số mã hóa |
| plate_masked | Biển số che bớt để hiển thị |
| status | ACTIVE (đang dùng) / RETIRED (đã ngừng dùng) |
| active_plate | Cột tự tính, bằng `plate_hmac` khi xe ACTIVE, nhờ đó mỗi biển số chỉ có 1 dòng ACTIVE |

> **Luật quan trọng:** một dòng xe không bao giờ đổi chủ (database tự chặn bằng trigger; chỉ cho phép gán chủ cho xe khách chưa có chủ). Khi bán xe, dòng cũ chuyển RETIRED (giữ lịch sử của chủ cũ), rồi tạo dòng mới cho chủ mới. Nhờ luật này, người giữ permit và người tạo mã luôn suy ra được từ chủ xe.

#### PERMIT — Giấy phép gửi xe

Quyền gửi xe trong trường của một xe. Người giữ permit **luôn là chủ xe**, nên bảng không lưu thêm cột người: muốn biết ai giữ thì xem chủ của xe đó. Xe không có chủ (xe khách) thì không được cấp permit. Một xe **không được có 2 permit chưa thu hồi trùng thời gian** (kể cả permit đang tạm khóa), nên mỗi thời điểm chỉ có tối đa 1 permit dùng được; gia hạn bằng cách tạo permit mới bắt đầu đúng ngày permit cũ hết hạn.

| Thuộc tính | Ý nghĩa |
|---|---|
| **permit_id** | Khóa |
| valid_from | Hiệu lực từ |
| valid_until | Hiệu lực đến (để trống = không thời hạn) |
| status | ACTIVE / SUSPENDED (tạm khóa) / REVOKED (thu hồi) |

#### CARD — Thẻ vật lý

Thẻ của một người, dùng lâu dài để quẹt ở cổng.

| Thuộc tính | Ý nghĩa |
|---|---|
| **card_id** | Khóa |
| card_uid_hmac | Mã thẻ dạng băm |
| status | ACTIVE / SUSPENDED / REVOKED |
| issued_at | Ngày cấp |

#### ACCESS_CODE — Mã QR cho người khác lái xe

Chủ xe tạo trên web để người khác lái xe vào hoặc ra; chủ xe cũng hủy được mã bất cứ lúc nào. Người tạo mã **luôn là chủ xe**, nên bảng không lưu cột người tạo. Mã gắn với **xe**, không gắn với người lái. Mỗi mã chỉ dùng 1 lần, hết hạn sau 1 giờ, quét sai 5 lần thì bị khóa. Mỗi xe có tối đa 1 mã còn hiệu lực.

| Thuộc tính | Ý nghĩa |
|---|---|
| **code_id** | Khóa |
| code_type | ENTRY (để vào) / EXIT (để ra) |
| code_hmac | Mã dạng băm |
| created_at | Lúc tạo |
| expires_at | Lúc hết hạn |
| failed_attempts | Số lần quét sai (0–5) |
| used_at | Lúc đã dùng |
| revoked_at | Lúc bị thu hồi |
| valid_flag | Cột tự tính, bằng 1 khi mã chưa dùng và chưa bị thu hồi |

### Nhóm 3. Cổng và luật

#### GATE — Cổng

Cổng vật lý của trường (hiện có 2, có thể thêm mà không cần sửa database).

| Thuộc tính | Ý nghĩa |
|---|---|
| **gate_id** | Khóa |
| gate_name | Tên cổng |
| status | ACTIVE / INACTIVE (tạm ngừng) |

#### GATE_LANE — Làn xe trong cổng

Mỗi làn có 1 camera, chỉ đi một chiều.

| Thuộc tính | Ý nghĩa |
|---|---|
| **lane_id** | Khóa |
| lane_name | Tên làn |
| direction | IN (vào) / OUT (ra) |
| status | ACTIVE / INACTIVE |

#### ACCESS_POLICY — Luật vào cổng

Một luật = loại người × loại xe × cổng × khung giờ → cho phép hoặc chặn. Để trống loại người, loại xe hoặc cổng nghĩa là áp dụng cho tất cả. Khung giờ có thể qua nửa đêm (ví dụ 22:00–06:00). Chỉ kiểm tra lúc xe **vào**.

| Thuộc tính | Ý nghĩa |
|---|---|
| **policy_id** | Khóa |
| time_from, time_to | Khung giờ (cùng để trống = cả ngày) |
| action | ALLOW (cho vào) / DENY (chặn) |
| priority | Độ ưu tiên (xem cách chọn luật bên dưới) |
| max_dwell_minutes | Thời gian đỗ tối đa (chỉ dùng với ALLOW) |
| status | ACTIVE (đang áp dụng) / INACTIVE (ngừng áp dụng) |

**Cách chọn luật khi nhiều luật cùng khớp:** ưu tiên cao hơn thắng → bằng nhau thì DENY thắng → vẫn bằng thì luật cụ thể hơn thắng (chỉ định nhiều thứ hơn trong loại người, loại xe, cổng) → cuối cùng là luật có mã nhỏ hơn. Không luật nào khớp thì cho vào, không giới hạn thời gian đỗ.

**Luật đã được dùng thì không sửa được** (database tự chặn): muốn đổi thì chuyển luật cũ sang INACTIVE và tạo luật mới, để lịch sử luôn đúng.

Ví dụ đang có: cổng phụ đóng 22:00–06:00; khách không được vào 22:00–06:00; xe giao hàng được vào cả ngày nhưng tối đa 30 phút.

### Nhóm 4. Khách và hạn chế

#### GUEST_PASS — Vé khách tạm thời

Bảo vệ cấp cho khách, shipper, xe chưa đăng ký. Vé nhận diện **theo biển số**: camera đọc biển rồi tìm vé còn hạn của xe đó, khách không cần trình gì. Chỉ cấp cho xe **không có chủ**. Mỗi vé dùng cho đúng 1 lượt vào và lượt ra tương ứng.

| Thuộc tính | Ý nghĩa |
|---|---|
| **guest_pass_id** | Khóa |
| visitor_name | Tên khách |
| visitor_phone_enc | Số điện thoại khách đã mã hóa |
| issued_at | Lúc cấp |
| valid_until | Hạn dùng |
| status | ACTIVE / REVOKED |

#### BLACKLIST — Xe bị cấm

| Thuộc tính | Ý nghĩa |
|---|---|
| **blacklist_id** | Khóa |
| reason | Lý do |
| valid_from | Cấm từ ngày |
| valid_until | Cấm đến ngày (để trống = cấm vĩnh viễn) |

### Nhóm 5. Hoạt động ở cổng (quan trọng nhất)

#### PARKING_SESSION — Một lượt gửi xe

Xe vào thì mở lượt, xe ra thì đóng lượt.

| Thuộc tính | Ý nghĩa |
|---|---|
| **session_id** | Khóa |
| entry_time | Giờ vào |
| exit_time | Giờ ra (trống = xe đang trong trường) |
| applied_max_dwell_minutes | Giới hạn thời gian đỗ, chép từ luật lúc xe vào (admin sửa luật sau đó cũng không ảnh hưởng lượt cũ) |
| open_flag | Cột tự tính, bằng 1 khi lượt đang mở |

> **Luật quan trọng:**
> - Mỗi xe chỉ có tối đa 1 lượt đang mở.
> - Mỗi lượt được cho phép bởi **đúng một** trong hai: permit **hoặc** vé khách.
> - Vào cổng nào cũng được ra ở bất kỳ cổng nào.

#### GATE_EVENT — Nhật ký cổng

Ghi **mọi** yêu cầu hợp lệ từ cổng, kể cả bị từ chối (làn không tồn tại thì báo lỗi, không ghi). Chỉ được thêm, không được sửa hay xóa.

| Thuộc tính | Ý nghĩa |
|---|---|
| **event_id** | Khóa |
| request_id | Mã yêu cầu từ cổng (không trùng: cổng gửi lại cùng yêu cầu thì không bị xử lý 2 lần) |
| direction | Chiều yêu cầu: IN / OUT |
| result | ACCEPTED (chấp nhận) / REJECTED (từ chối) |
| reject_reason | Lý do từ chối, theo danh sách mã cố định (ví dụ BLACKLISTED, WRONG_DIRECTION, UNKNOWN_CARD = quẹt thẻ lạ, NO_CREDENTIAL = không trình gì, OWNER_INACTIVE = chủ xe đã bị ngừng hoạt động) |
| override_reason | Lý do khi bảo vệ mở cổng thủ công |
| event_time | Thời điểm |
| accepted_session_id | Cột tự tính, bằng lượt gửi xe khi sự kiện được chấp nhận; nhờ đó mỗi lượt có tối đa 1 lần vào và 1 lần ra được chấp nhận |

### Nhóm 6. Giám sát

#### ALERT — Cảnh báo cần người xử lý

| Loại cảnh báo | Khi nào |
|---|---|
| DUPLICATE_ENTRY | Xe đang trong trường lại vào lần nữa |
| EXIT_WITHOUT_SESSION | Xe ra mà không có lượt vào |
| OVERSTAY | Xe đỗ quá giờ cho phép |
| EXPIRED_PASS | Vé khách hết hạn khi xe còn trong trường |
| CODE_LOCKED | Mã QR bị khóa do quét sai 5 lần |
| BLACKLIST_HIT | Xe bị cấm cố vào |
| MANUAL_OVERRIDE | Bảo vệ mở cổng thủ công |

| Thuộc tính | Ý nghĩa |
|---|---|
| **alert_id** | Khóa |
| alert_type | Loại cảnh báo |
| created_at | Lúc tạo |
| resolved_at | Lúc xử lý xong |
| dedupe_session_id | Cột tự tính để mỗi lượt gửi xe có tối đa 1 cảnh báo mỗi loại (riêng MANUAL_OVERRIDE và CODE_LOCKED được nhiều lần: mỗi mã bị khoá sinh 1 cảnh báo, một lượt gửi xe có thể có 2 mã EXIT bị khoá) |

#### AUDIT_LOG — Lịch sử admin sửa dữ liệu

Chỉ được thêm, không được sửa hay xóa.

| Thuộc tính | Ý nghĩa |
|---|---|
| **audit_id** | Khóa |
| table_name | Bảng bị sửa |
| record_id | Dòng bị sửa |
| action | INSERT / UPDATE / DELETE |
| old_value, new_value | Giá trị cũ và mới |
| changed_at | Thời điểm |

---

## Phần 2. Các quan hệ (37 quan hệ)

"Bắt buộc" là phải có; "có thể" là có hoặc không.

### Người và tài khoản

| # | Quan hệ | Ý nghĩa |
|---|---|---|
| 1 | PERSON_TYPE — PERSON (phân loại) | Mỗi người thuộc đúng 1 loại. Một loại có thể có nhiều người. |
| 2 | PERSON — APP_USER (có tài khoản) | Mỗi tài khoản thuộc đúng 1 người. Một người có 0 hoặc nhiều tài khoản (mỗi vai trò tối đa 1). |

### Xe và giấy tờ

| # | Quan hệ | Ý nghĩa |
|---|---|---|
| 3 | VEHICLE_TYPE — VEHICLE (phân loại) | Mỗi xe thuộc đúng 1 loại. Một loại có nhiều xe. |
| 4 | PERSON — VEHICLE (sở hữu) | Mỗi xe có 0 hoặc 1 chủ (xe khách không có chủ). Một người có thể có nhiều xe. |
| 5 | VEHICLE — PERMIT (được cấp permit) | Mỗi permit cho đúng 1 xe. Một xe có thể có nhiều permit theo thời gian. |
| 6 | PERSON — CARD (sở hữu thẻ) | Mỗi thẻ thuộc đúng 1 người. Một người có thể có nhiều thẻ. |
| 7 | VEHICLE — ACCESS_CODE (mã cho xe) | Mỗi mã dành cho đúng 1 xe. Một xe có nhiều mã theo thời gian, nhưng tối đa 1 mã còn hiệu lực. |

### Cổng và luật

| # | Quan hệ | Ý nghĩa |
|---|---|---|
| 8 | GATE — GATE_LANE (có làn) | Mỗi làn thuộc đúng 1 cổng. Một cổng có ít nhất 1 làn. |
| 9 | PERSON_TYPE — ACCESS_POLICY (luật cho loại người) | Một luật có thể chỉ định 0 hoặc 1 loại người (trống = mọi loại). |
| 10 | VEHICLE_TYPE — ACCESS_POLICY (luật cho loại xe) | Một luật có thể chỉ định 0 hoặc 1 loại xe (trống = mọi loại). |
| 11 | GATE — ACCESS_POLICY (luật tại cổng) | Một luật có thể chỉ định 0 hoặc 1 cổng (trống = mọi cổng). |

### Khách và hạn chế

| # | Quan hệ | Ý nghĩa |
|---|---|---|
| 12 | VEHICLE — GUEST_PASS (vé cho xe) | Mỗi vé cho đúng 1 xe. Một xe có thể có nhiều vé theo thời gian. |
| 13 | PERSON_TYPE — GUEST_PASS (loại khách) | Mỗi vé thuộc đúng 1 loại người (VISITOR hoặc DELIVERY). |
| 14 | APP_USER — GUEST_PASS (cấp vé) | Mỗi vé do đúng 1 tài khoản bảo vệ cấp. Một bảo vệ cấp nhiều vé. |
| 15 | VEHICLE — BLACKLIST (bị cấm) | Mỗi lần cấm áp cho đúng 1 xe. Một xe có thể bị cấm nhiều lần. |

### Lượt gửi xe (PARKING_SESSION)

| # | Quan hệ | Ý nghĩa |
|---|---|---|
| 16 | PERSON_TYPE — PARKING_SESSION (loại người lúc vào) | Mỗi lượt ghi đúng 1 loại người tại thời điểm xe vào (cột `applied_person_type_id`) (chủ xe thì lấy loại của chủ xe, vé khách thì lấy loại trên vé). Người đổi loại sau này (sinh viên thành cán bộ) không làm đổi thống kê cũ. |
| 17 | VEHICLE — PARKING_SESSION (gửi xe) | Mỗi lượt là của đúng 1 xe. Một xe có nhiều lượt (tối đa 1 lượt đang mở). |
| 18 | PERMIT — PARKING_SESSION (cho phép) | Một lượt có thể được cho phép bởi 1 permit. Một permit dùng cho nhiều lượt. |
| 19 | GUEST_PASS — PARKING_SESSION (cho phép) | Một lượt có thể được cho phép bởi 1 vé khách. Một vé chỉ dùng cho tối đa 1 lượt. Quan hệ 18 và 19: mỗi lượt có đúng một trong hai. |
| 20 | CARD — PARKING_SESSION (vào bằng thẻ) | Một lượt có thể mở bằng 1 thẻ. Một thẻ mở được nhiều lượt. |
| 21 | ACCESS_CODE — PARKING_SESSION (vào bằng mã) | Một lượt có thể mở bằng 1 mã ENTRY. Một mã chỉ mở tối đa 1 lượt. |
| 22 | ACCESS_CODE — PARKING_SESSION (ra bằng mã) | Một lượt có thể đóng bằng 1 mã EXIT. Một mã chỉ đóng tối đa 1 lượt. |
| 23 | GATE_LANE — PARKING_SESSION (làn vào) | Mỗi lượt vào qua đúng 1 làn. Một làn có nhiều lượt vào. |
| 24 | GATE_LANE — PARKING_SESSION (làn ra) | Mỗi lượt ra qua 0 hoặc 1 làn (0 = xe chưa ra). Làn ra có thể thuộc cổng khác làn vào, đó là "ra khác cổng". |
| 25 | ACCESS_POLICY — PARKING_SESSION (luật áp dụng lúc vào) | Một lượt có thể ghi lại 0 hoặc 1 luật đã áp dụng. |

### Nhật ký cổng (GATE_EVENT)

| # | Quan hệ | Ý nghĩa |
|---|---|---|
| 26 | GATE_LANE — GATE_EVENT (ghi tại làn) | Mỗi sự kiện xảy ra ở đúng 1 làn. Một làn có nhiều sự kiện. |
| 27 | VEHICLE — GATE_EVENT (xe liên quan) | Một sự kiện có thể có 0 hoặc 1 xe (biển số không đọc được thì không có xe). |
| 28 | PARKING_SESSION — GATE_EVENT (lượt liên quan) | Một sự kiện có thể gắn với 0 hoặc 1 lượt gửi xe. |
| 29 | CARD — GATE_EVENT (thẻ đã quẹt) | Một sự kiện có thể có 0 hoặc 1 thẻ. |
| 30 | ACCESS_CODE — GATE_EVENT (mã hợp lệ của xe) | Một sự kiện có thể có 0 hoặc 1 mã thuộc đúng xe đó. |
| 31 | ACCESS_CODE — GATE_EVENT (mã thực tế được quét) | Một sự kiện có thể có 0 hoặc 1 mã được quét, kể cả mã của xe khác. |
| 32 | GUEST_PASS — GATE_EVENT (vé đã trình) | Một sự kiện có thể có 0 hoặc 1 vé khách. |
| 33 | APP_USER — GATE_EVENT (bảo vệ mở cổng thủ công) | Một sự kiện có thể có 0 hoặc 1 bảo vệ thực hiện override. |

Ở các quan hệ 27–33, mỗi thứ có thể xuất hiện trong nhiều sự kiện. Database bắt buộc lượt gửi xe, mã và vé ghi trong một sự kiện phải thuộc đúng xe của sự kiện đó.

### Giám sát

| # | Quan hệ | Ý nghĩa |
|---|---|---|
| 34 | PARKING_SESSION — ALERT (sinh cảnh báo) | Một cảnh báo có thể gắn với 0 hoặc 1 lượt gửi xe. |
| 35 | GATE_EVENT — ALERT (sinh cảnh báo) | Một cảnh báo có thể gắn với 0 hoặc 1 sự kiện. Cảnh báo phải có ít nhất một trong hai (34 hoặc 35); có cả hai thì sự kiện phải thuộc đúng lượt đó. |
| 36 | APP_USER — ALERT (xử lý cảnh báo) | Mỗi cảnh báo được xử lý bởi 0 hoặc 1 tài khoản. |
| 37 | APP_USER — AUDIT_LOG (thay đổi dữ liệu) | Mỗi dòng lịch sử do đúng 1 tài khoản tạo ra. |

---

## Phần 3. Một lượt xe chạy qua hệ thống

1. Camera ở làn IN đọc biển số, tìm dòng ACTIVE trong **VEHICLE**.
2. Kiểm tra **BLACKLIST**, rồi thẻ (**CARD**), mã (**ACCESS_CODE**) hoặc vé (**GUEST_PASS**), **PERMIT** còn hạn, rồi **ACCESS_POLICY** theo giờ và cổng.
3. Hợp lệ thì mở **PARKING_SESSION**. Hợp lệ hay không đều ghi **GATE_EVENT**.
4. Lúc ra, xe dùng làn OUT của cổng **bất kỳ**: đóng **PARKING_SESSION** và ghi **GATE_EVENT**.
5. Có gì bất thường (vào trùng, quá giờ, xe bị cấm…) thì tạo **ALERT**.
6. Admin sửa dữ liệu trên web thì ghi **AUDIT_LOG**.
