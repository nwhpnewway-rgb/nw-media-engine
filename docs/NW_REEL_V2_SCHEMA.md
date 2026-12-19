# NW_REEL_V2_SCHEMA — Định dạng kịch bản `reel.json` cho GitHub nw-reel-v2

Newway viết **1 file JSON** theo đúng định dạng dưới. GitHub đọc file này để: đọc giọng Nhất Phong từng câu → dựng
slide HTML (nền ảnh logistics Ken Burns, chữ karaoke) → MP4 1080x1920. File chỉ là DỮ LIỆU; mọi trường lạ bị bỏ.
Mẫu đầy đủ đã chạy thật: `NW_REEL_V2_EXAMPLE.json` (bản tin Giá phân bón 12/11/2026, 8 slide, 94,9 giây).

## Khung chung
```json
{
  "schema": "nw-reel-v2",
  "reel_id": "<TASK_ID>",
  "title": "Tiêu đề video (≤90 ký tự)",
  "voice": "vi_male_nhat_phong",
  "source_note": "Dòng nguồn chạy cuối màn hình (≤110 ký tự) · Giá tham khảo",
  "sources": [ { "name": "Tên nguồn", "url": "https://..." } ],
  "slides": [ { "type": "...", "bg": "...", "...": "...", "parts": [ {"display": "...", "tts": "..."} ] } ]
}
```

## Luật cứng (sai là GitHub từ chối, task FAIL)
1. `schema` = `nw-reel-v2`; `reel_id` = đúng TASK_ID (chỉ A-Z a-z 0-9 _ -).
2. **4–10 slide** (khuyên 7–8). Slide đầu `hero`, slide cuối `cta`.
3. Mỗi slide **1–3 câu** trong `parts` (khuyên 2). Mỗi câu ≤260 ký tự, 1 dòng.
4. **Tổng ký tự `tts` 700–2600** (≈19 ký tự/giây → 60–130 giây). Video ngắn TikTok/Shorts: nhắm 1100–1400 ký tự (≈65–80 giây).
5. **OPSEC (fail-closed qua `scripts/opsec_guard.py` — làm rõ của Anh Hoàng ngày `2026-12-19 09:03`):**
   - **Được phép:** trích dẫn tên và tên miền công khai của các hãng vận tải biển thương mại (ví dụ: Maersk, MSC, CMA CGM, COSCO, Hapag-Lloyd, ONE…) trong bản tin thị trường (`TPL_03`) hoặc hướng dẫn kỹ thuật (`TPL_04`). Với tài liệu kỹ thuật trung lập `TPL_04` / Container lạnh vẫn khuyến khích dùng nguồn chuẩn khi phù hợp:
     - **VI:** `Nguồn: ISO 668 · ISO 1496-2 · Sổ tay Container Lạnh`
     - **EN:** `Source: ISO 668 · ISO 1496-2 · Refrigerated Container Handbook`
     - Container thường / đóng hàng: nguồn trung lập `ISO 668 · CTU Code`.
   - **Cấm tuyệt đối (`0%` rò rỉ lô hàng & vận hành nội bộ New Way Logistics):**
     - Tên tàu nội bộ / tàu cụ thể (`M/V…`, `M.V.…`, `MV …`, `S/S …`, `Vessel: …`, `Tàu: <tên riêng>`, vẫn giữ nguyên thuật ngữ chung như `"tàu container"`, `"tàu biển"`, `"tàu chở hàng"`, `"chuyến tàu"`, `"tàu container lạnh"`).
     - Số hiệu tàu `IMO` (7 chữ số) và `MMSI` (9 chữ số).
     - Mã nhận diện lô hàng thật: số vận đơn (`B/L`, `BL No`, `HBL`, `MBL`, `Vận đơn số`), số booking (`Booking No`, `BKG#`, `Số booking`), và số sê-ri container thật theo ISO 6346 (4 chữ + 7 số; không chặn thông số chung `40'HC`, `20ft`, `ISO 668`, `ISO 1496-2`).
     - Thông tin khách hàng / hợp đồng / chi phí nội bộ NWL (`Hợp đồng số`, `Contract No`, `Khách hàng: <tên>`, `Customer: <tên>`, `Giá vốn nội bộ`, `Chi phí nội bộ`, `Lô hàng NWL`, `Invoice No` / `PO#` + mã số).
     - PII cá nhân (email, số điện thoại cá nhân trong trường hiển thị) và secrets/tokens (`xoxb-`, `ghp_`, `PRIVATE KEY`, v.v.).
6. Mọi con số phải có trong `sources` (≥3 nguồn có URL). Giá ghi rõ ngày + "giá tham khảo".

## `display` và `tts`
- `display`: câu hiện chữ karaoke trên màn hình (viết chuẩn: Urê, DAP, 12/11, 620–640K).
- **Quy chuẩn USD quốc tế (`$` đứng trước số):** mọi giá trị USD hiển thị trong `display`, `rate`, `price`, `value`, `badge.value`, `rows`, `bars`, `stats` dùng dấu `$` đứng trước và dấu phẩy ngăn hàng nghìn, ví dụ `"$2,480"`, `"$2,150"`, `"$420"`, `"$2,480.50"` (KHÔNG viết `"2.480 USD"` hoặc xuống dòng `"2.480\nUSD"`). Engine tự động chuẩn hóa qua `format_usd_display()`, vẫn giữ nguyên các số không phải USD (`"2,4 triệu"`, `"+2,7%"`, `"2,3 ngày"`) và nhãn đơn vị (`"Cước tham chiếu (USD / 40ft)"`, `"USD / container"`).
- `tts`: cùng câu nhưng **viết theo cách đọc** cho giọng Việt: `New Way Logistics`, `U rê`, `Đê A Pê`, `Ka li`,
  `Nờ Pê Ka`, `mười hai tháng mười một`, `sáu trăm hai mươi đến sáu trăm bốn mươi nghìn đồng`, `đô la Mỹ một tấn`,
  `phần trăm`. Không viết tắt, không ký hiệu (/, %, –, K, USD, $) trong `tts`. Engine tuyệt đối KHÔNG biến đổi `tts`.

## Các kiểu slide & quy chuẩn hiển thị 1 dòng (giới hạn ký tự trong ngoặc)
| type | Trường riêng |
|---|---|
| `hero` | `kicker`(48) `headline`(60) `highlight`(48) `sub`(110) `chips`[≤4]: `name`(16) `trend` `label`(24) |
| `bullets` | `kicker` `headline` `highlight` · `badge`: `label`(40) `value`(22) · `bullets`[≤4]: `icon`(1 ký tự) `text`(90) `note`(70) |
| `price_table` | `kicker` `headline` `highlight` `table_title`(40) `unit`(30) · `rows`[1–6]: `name`(32) `note`(40) `price`(16) `trend` `label`(20) `part`(0/1/2: dòng sáng lên theo câu nào) |
| `freight_chart` / `bar_ranking` | `kicker` `headline` `highlight` `chart_title`(48) `unit`(28) · `bars`[≤4]: `route`(40) `note`(44) `rate`(20) `pct`(15–100) `trend` `label`(20) |
| `stats` | `kicker` `headline` `highlight` · `stats`[≤3]: `label`(28) `note`(40) `value`(10) `unit`(14) `delta`(10) `dir` |
| `steps` | `kicker` `headline` `highlight` · `steps`[≤4]: `title`(70) `note`(70) |
| `cta` | `tagline`(110) `note`(90) — logo + handle `newwaylogisticsjsc` + nút Follow tự có |

- `trend` / `dir`: `up` | `down` | `flat`. `headline` ngắn (2–5 từ), `highlight` là cụm nhấn màu cam.
- **Tách dòng rõ ràng (0% rớt chữ mồ côi):**
  - `headline` và `highlight` luôn tách 2 dòng riêng biệt vừa khít 1 dòng (tự co chữ nếu dài), ví dụ: `"Ba yếu tố"` / `"dẫn dắt giá cước"`, `"So sánh cước"` / `"các tuyến chủ lực"`, `"Điểm nhấn"` / `"sản lượng cảng biển"`.
  - Trong `freight_chart` và `price_table`, `route`/`name` (dòng 1) và `note` (dòng 2) xếp chồng theo chiều dọc trên từng dòng riêng biệt (không ghép chung 1 dòng), ví dụ `"TP. HCM → Trung Quốc"` (dòng 1) / `"Xuyên Thái Bình Dương"` (dòng 2). Trong nhãn bảng/biểu đồ (KHÔNG trong `tts`), `"TP. Hồ Chí Minh"` / `"Thành phố Hồ Chí Minh"` được rút gọn thành `"TP. HCM"`.
  - Giá USD (`"$2,480"`) và nhãn xu hướng (`"Đi ngang"`, `"+2,7%"`) luôn khóa `nowrap` trên 1 dòng.
- Thêm `"align": "top"` nếu slide nhiều nội dung.

## Thư viện nền `bg` (chọn mỗi slide 1 ảnh, không lặp liền nhau)
`port_aerial` cảng nhìn từ trên · `fertilizer_granules` hạt phân bón · `bulk_deck_bags` bao hàng trên boong ·
`ship_unloading_crane` cẩu dỡ hàng · `container_terminal` bãi container · `barge_tug` sà lan + tàu kéo ·
`trucks_highway` xe tải trên cao tốc · `port_cranes_sunset` cẩu cảng hoàng hôn · `barges_river` sà lan trên sông ·
`barge_bridge` sà lan qua cầu. (Tên khác → GitHub tự thay ảnh trong thư viện.)

## Gợi ý cấu trúc 8 slide (bản tin 65–95 giây)
1 `hero` móc câu + chủ đề · 2 `bullets` diễn biến chính · 3–4 `price_table` bảng giá theo nhóm ·
5 `stats` số liệu thế giới/so sánh · 6 `bullets` rủi ro / yếu tố tác động · 7 `steps` khuyến nghị cho đại lý/nhà nông ·
8 `cta` NEWWAY Logistics + mời theo dõi.
