# Báo cáo pha 1: nhánh shadow OpenAI Decisions

Ngày 2026-10-21. Theo kế hoạch `D:\Project\Ke_hoach_Decisions_API_shadow.md`, mục 8.1, hàng pha 1: "Trong worktree:
code `decisions_shadow/` + hook + cờ replay. Chạy toàn bộ test (6.1-6.2), dry-run (6.3), benchmark (6.4) với client giả
và mock 127.0.0.1."

Pha 1 chạy hoàn toàn trong máy:
- không có kết nối mạng nào ngoài 127.0.0.1;
- không có API key;
- không có crop nào rời máy;
- thư mục máy chạy `D:\Project\CoffeeSorter_AI` không bị sửa (vẫn nhánh `live`, `9138b53`).

Câu trả lời của client giả chỉ suy ra từ màu trung bình của crop, nên báo cáo này **không có số nào về chất lượng phân
loại** của Decisions.

## 0. Kết luận

**Pha 1 đạt mọi tiêu chí qua pha của mục 8.1.**

| Tiêu chí | Ngưỡng | Kết quả |
|---|---|---|
| Test (6.1-6.2) | Đạt hết | 183 test shadow đạt. 181 test có sẵn của app cho kết quả giống hệt trước khi sửa, từng test (mục 2) |
| ITEM giống hệt (6.3) | Bật shadow = tắt shadow | Giống hệt ở các lượt sau (mục 3, 5): 4 clip thật × 2 chế độ; 3 clip ở `--mode all` qua server giả trễ 1 s; clip tổng hợp ở 3 chế độ; 63 cảnh tracker |
| Thời gian thêm (6.4) | p95 ≤ 1 ms mỗi khung | p95 0,09–0,11 ms, p99 ≤ 0,20 ms (mục 5) |
| Vết hết hạn | 0 request | 0 request cho 10–52 vết hết hạn không ITEM mỗi lượt (mục 3) |
| `no_stable_crop` (6.3, tiêu chí 6) | Báo theo nhóm và làn; chọn `min_frames` | Mặc định vượt 5% ở 2 nhóm khi chạy realtime. Đã chọn `min_frames 2`, `min_detector_conf 0,25`: mọi nhóm ≤ 3,2% (mục 4) |
| Benchmark (6.4) | 0 lần đầy ở 1 s; `--mode all` 0 đầy, 0 stale, 0 bỏ dở; trùng ≤ ITEM thừa | Đạt hết (mục 5) |
| Báo cáo | `reports/decisions-shadow-phase-1-<ngày>.md` | File này |

Thêm hai điều:
- Code đã qua hai lượt soát, mỗi lượt do một agent độc lập làm. Mọi lỗi tìm ra đều đã sửa và có test (mục 6). Phần lớn các lỗi nằm ở
  đường gửi thật của pha 2.
- Chưa có số nào về chất lượng của Decisions, vì pha 1 không gửi crop nào (mục 7).

**Bước tiếp theo:** chủ dự án trả lời Q5 rồi duyệt một upload-manifest, sau đó mới tới lô gửi thật đầu tiên (mục 8).

## 1. Đã làm gì, ở đâu

- **Nơi:** worktree `D:\coffee-sorter-work\app-wt\decisions-shadow`, nhánh `wt-decisions-shadow`, tạo từ `live`
  `9138b53`. **Chưa commit**: mọi thay đổi còn trong cây làm việc của worktree.
- **Package `decisions_shadow/`** (17 module, khoảng 4.000 dòng; thêm khoảng 4.500 dòng test và 630 dòng công cụ):

| Module | Việc |
|---|---|
| `contract.py` | Kiểu dữ liệu chung: trạng thái của một quả (bảng 5.4), `Candidate`, `ShadowJob`, che chuỗi bí mật |
| `config.py`, `schema.py` + `schema/coffee_decisions_v1.json` | Cấu hình kiểm từng khóa; lược đồ 6 câu hỏi, 17 lựa chọn, bảng lớp → mức |
| `crops.py` | Bộ đệm crop theo vết, chọn crop rõ nhất (mục 5.1), pHash |
| `request.py`, `parser.py` | Dựng request đúng hình dạng tài liệu; đọc response, phân loại lỗi HTTP |
| `mapping.py` | Luật mức cố định R0 > R1 > R2 > R3 (mục 4.2) |
| `client.py`, `client_http.py` | Client giả, client "không mạng", client HTTP (chỉ `http.client`, không redirect, không proxy) |
| `gate.py` | Bốn khóa mở mạng, kiểm file duyệt và upload-manifest (mục 7.2, 7.6) |
| `budget.py` | Trần request/tiền theo lượt, theo ngày, theo file duyệt; sổ gửi chống gửi lại giữa các lượt |
| `dedup.py` | Sổ trạng thái mỗi quả; nghi trùng ITEM dự đoán (TTL, làn, pHash) |
| `worker.py`, `observer.py`, `sink.py`, `runtime.py` | Hàng đợi có giới hạn, worker nền, ghi `results.jsonl`, dựng và đóng cả nhánh |

- **Hook trong app:**
  - `pipeline.py` (+46 dòng): `FramePipeline(settings, ai, observer=None)`. Không có observer thì hành vi y như cũ.
    Có observer thì nó nhận crop của mỗi khung qua một view chỉ đọc; mọi dòng của shadow ở đây được bọc để không bao
    giờ ném lỗi vào `process()`.
  - `tools/replay.py` (+228 dòng): các cờ `--decisions-*`, `--allow-network`, `--allow-upload`, `--confirmation`,
    `--dry-run-upload`; từ chối clip `kiem-tra-*` và `--sealed-test`.
- **Công cụ:** `tools/decisions_mock_server.py` (server giả 127.0.0.1), `tools/decisions_eval.py` (chỉ số mục 8.3),
  `tools/decisions_bench.py` (benchmark mục 6.4).
- **Khác:** `README.md` mục 10; `.gitignore` thêm `data/decisions/`, `data/decisions_shadow.json`, `.env`; cấu hình mẫu
  `decisions_shadow/decisions_shadow.example.json`.

Câu hỏi của kế hoạch (mục 9.3) mà pha 1 cần, tôi lấy theo khuyến nghị của kế hoạch:

| Câu | Đã dùng |
|---|---|
| Q1 | Shadow nằm trong app, chạy qua replay trước |
| Q2 | `GateTracker`, không ByteTrack |
| Q3 | Lớp và thuộc tính lỗi chỉ là metadata, vẫn đưa về Mức 3 (an toàn) |
| Q4 | Lược đồ mặc định: đúng 16 lớp + `uncertain`. `is_coffee` = "tươi hoặc khô". Biến thể (`level2_yellow`, `other_appearance`, `black_subtype`) là file lược đồ khác, sha khác |
| Q7 | JSONL cho mỗi lượt chạy |
| Q9 | HTTP bằng thư viện chuẩn, không cài SDK |

Q5 (duyệt gửi crop) và Q6 (nguồn nhãn) chưa cần cho pha 1. Q5 là điều kiện bắt buộc trước pha 2.

## 2. Test

Mọi test đều chạy được mà không cần mạng và không cần key. Lớp test gốc xóa `OPENAI_API_KEY` khỏi môi trường của test.

| File | Số test | Nội dung chính | Kết quả |
|---|---|---|---|
| `test_decisions_units.py` | 36 | Lược đồ, cấu hình, request, parser, mapping, chọn crop, sổ trạng thái, chống trùng, ngân sách, cổng, bí mật | đạt |
| `test_decisions_worker.py` | 20 | Thành công, thử lại đúng một lần, ngắt mạch (cả dùng chung), hàng đợi đầy, put chặn, đóng, ngân sách, quá hạn, mã request từng lần thử, lọc `model`/`usage` | đạt, 3 lần liên tiếp |
| `test_decisions_robustness.py` | 25 | Đúng một bản ghi cho mỗi ITEM khi có lỗi bất ngờ ở mọi tầng; luồng AI không đứng khi hàng đợi đầy; vết `behind`; bộ nhớ chống trùng; thế hòa; trùng khi hàng đợi nghẽn | đạt |
| `test_decisions_gate.py` | 48 | Bốn khóa và lý do của từng khóa; kiểu từng khóa của file duyệt; upload-manifest; dry-run không bao giờ mở mạng; clip niêm phong; không gửi lại giữa các lượt và giữa hai tiến trình; trần theo lệnh, ngày, file duyệt; tên biến key cố định; khóa JSON lặp | đạt |
| `test_decisions_http.py` | 37 | Client HTTP với server giả: bảng mã lỗi, không theo redirect, không dùng proxy, body > 1 MB, giới hạn thời gian khi server nhỏ giọt header hoặc body, key sai dạng hoặc bị server trả lại, TLS, `SSLKEYLOGFILE`, mã request | đạt |
| `test_decisions_replay.py` | 8 | Qua `replay.main` với clip tổng hợp: ITEM giống hệt ở `all`/`realtime`/`every`, từ chối clip niêm phong và `--sealed-test`, cờ sai, cấu hình tắt, lỗi trong shadow | đạt |
| `test_decisions_pipeline.py` | 7 | 63 cảnh tracker × 3 kiểu observer; observer sửa bản sao hay tô đen khung; cụm 8 ITEM qua server giả trễ 1 s; `--mode all` trễ 1 s; put chặn với hàng đợi 2 chỗ | đạt |
| `test_decisions_eval.py` | 2 | Ma trận 3 mức, tỉ lệ hạt khô lọt vào U/R, khoảng Wilson | đạt |
| **Tổng** | **183** | | **đạt** |

Toàn bộ 183 test còn được chạy trong một tiến trình, với lớp chặn của agent soát lượt 2 (`review2/guard.py`) chặn mọi
kết nối và mọi lần tra DNS không tới 127.0.0.1. Kết quả: không có lần nào bị chặn, và không thư mục trạng thái thật nào
được tạo. Sau lượt chạy cuối, cả `%LOCALAPPDATA%\CoffeeSorterAI` lẫn `data\decisions\state` đều không tồn tại.

**Test có sẵn của app** chạy trên worktree và trên cây `9138b53` chưa sửa, cùng một môi trường. Kết quả giống nhau ở **từng
test**:

| File | Số test | Kết quả, trước và sau như nhau |
|---|---|---|
| `test_replay.py` | 67 | 64 đạt, 2 bỏ qua (test chậm), 1 lỗi |
| `test_classifier_outputs.py` | 28 | 20 đạt, 2 hỏng, 6 lỗi |
| `test_tracker.py` | 26 | đạt |
| `test_tracker_rules.py` | 60 | đạt |

Các lỗi và hỏng là do môi trường, không do code:
- 6 lỗi của `test_classifier_outputs`: Smart App Control chặn `numpy.random` (`_bounded_integers`);
- 2 hỏng của `test_classifier_outputs` và 1 lỗi của `test_replay` (`RecorderWindowTests`): cần tín hiệu Qt thật, mà ở đây
  chỉ có PyQt6 giả.

## 3. Dry-run trên clip thật (mục 6.3)

**Điều kiện chạy:**
- 4 clip không niêm phong của phiên `D:/Project/belt-videos/2026-10-09-buoi1`;
- model và cấu hình thật của máy (`--settings D:/Project/CoffeeSorter_AI/data/settings.json`), ONNX Runtime trên CPU;
- client giả, cấu hình shadow mặc định (`min_frames = 3`, `min_detector_conf = 0,6`);
- mỗi clip chạy hai chế độ, mỗi chế độ một lần có shadow và một lần không có: `--mode all` (xử lý mọi khung) và
  `--mode realtime --process-ms 50` (bỏ khung như app khi mỗi khung mất 50 ms).

Code dùng là bản sau lượt sửa của phản biện 1. Các sửa của phản biện 2 (mục 6) chủ yếu nằm ở đường gửi thật. Trên đường
chạy với client giả, chúng chỉ thêm phần kiểm tra và đổi vài trường của bản ghi (mã request, lọc `model`/`usage`, lớp
`try` cho từng vết), không chạm tới cách chọn crop hay cách nhận event. Benchmark ở mục 5 chạy trên code cuối và kiểm lại
"ITEM giống hệt" ở `--mode all` trên 3 clip có hạt.

| Clip (nhóm) | Đếm bằng mắt | Chế độ | ITEM tắt = bật | ITEM | Bản ghi | Request | `no_stable_crop` | Vết hết hạn, không ITEM |
|---|---|---|---|---|---|---|---|---|
| `xanh_vang` (chưa chín) | 57 | all | giống hệt | 57 | 57 | 56 | 1 | 10 |
| `do` (chín) | 33 | all | giống hệt | 32 | 32 | 31 | 1 | 11 |
| `nau_den` (khô) | 68 | all | giống hệt | 65 | 65 | 62 | 3 | 19 |
| `trong` (băng tải trống) | 0 | all | giống hệt | 0 | 0 | 0 | — | 0 |
| `xanh_vang` | 57 | realtime 50 ms | giống hệt | 57 | 57 | 54 | 3 | 12 |
| `do` | 33 | realtime 50 ms | giống hệt | 30 | 30 | 30 | 0 | 20 |
| `nau_den` | 68 | realtime 50 ms | giống hệt | 62 | 62 | 54 | 8 | 52 |
| `trong` | 0 | realtime 50 ms | giống hệt | 0 | 0 | 0 | — | 0 |

Theo tiêu chí của mục 6.3:
1. **Không đổi ITEM.** Ở cả 8 lượt, danh sách ITEM (seq, khung, làn, route, track, bbox, số lần quan sát, dự đoán, xác suất)
   và số khung đọc/xử lý/bỏ giống hệt giữa lượt tắt và lượt bật shadow. Thêm vào đó:
   - test tổng hợp chạy 3 chế độ, cả `--mode every`;
   - 63 cảnh dựng sẵn của tracker (75 ITEM) cho cùng event với ba kiểu observer: không có observer, observer luôn ném
     lỗi, và observer thật;
   - observer cố sửa event, sửa danh sách hay tô đen khung hình cũng không đổi được gì.
2. **Sau `drain()`:** số bản ghi bằng số ITEM, `abandoned` = 0, không còn quả nào ở trạng thái mở. Các vết hết hạn mà
   không có ITEM (cột cuối) có 0 request: mỗi request đều thuộc một bản ghi, và mỗi bản ghi thuộc một ITEM.
3. **Mỗi ITEM đúng một bản ghi; không quả nào có hai request** (số lần thử lớn nhất là 1). Hàng đợi sâu nhất 1, không lần
   nào đầy; observer, pipeline và worker đều 0 lỗi.
4. **File kết quả:** mỗi lượt có `results.jsonl`, `summary.json` và crop đã chọn (`crops/seq####.png`). Header ghi sha256
   của cấu hình, lược đồ, mapping, code và các file model.
5. **Regression mức pipeline:** đã chạy (`tests/test_decisions_pipeline.py`, mục 2).
6. **`no_stable_crop`:** xem mục 4.
7. **Vết `behind` và trùng lệnh.**
   - `excluded_behind_track_ids` khác rỗng: 0 ở mọi lượt.
   - Cặp hai quả cùng làn rất gần nhau (`same_lane_close_pair`): 1 cặp ở `nau_den`, ở cả hai chế độ.
   - ITEM bị nghi trùng: 0.
   - So với số đếm bằng mắt, tracker phát thiếu, không thừa. Ở `--mode all`: `do` thiếu 1 (32/33), `nau_den` thiếu 3
     (65/68). Đây là số của detector và tracker local; shadow không làm đổi được các số này.

## 4. Tỉ lệ `no_stable_crop` và lựa chọn `min_frames` (mục 6.3, tiêu chí 6)

Với cấu hình mặc định (`min_frames = 3`, `min_detector_conf = 0,6`, `min_side_px = 60`):

| Nhóm | `--mode all` | realtime 50 ms |
|---|---|---|
| chưa chín (`xanh_vang`) | 1/57 = 1,8% | 3/57 = **5,3%** |
| chín (`do`) | 1/32 = 3,1% | 0/30 = 0% |
| khô (`nau_den`) | 3/65 = 4,6% (làn 1: 3/19) | 8/62 = **12,9%** (làn 1: 6/19, làn 3: 2/19) |

Nguyên nhân, đọc từ từng bản ghi:
- **Crop quá nhỏ ở làn 1.** Hạt khô ở làn 1 có khung chỉ rộng 47–56 px, dưới ngưỡng 60 px. Đây là làn bị vách che 35–40%
  (kế hoạch coffee-v3, mục "Việc của bạn", bước 2).
- **Quá ít khung.** Ở chế độ realtime, nhiều quả chỉ được thấy 3–5 lần. Khi đó chỉ cần 1–2 lần thấy bị loại (quá nhỏ,
  hay detector dưới 0,6) là quả không còn đủ 3 crop hợp lệ.

Hai nhóm vượt 5%, nên theo đúng tiêu chí 6, tôi chạy lại dry-run trên `xanh_vang` và `nau_den` với hai biến thể:

| Biến thể | `xanh_vang` all / realtime | `nau_den` all / realtime |
|---|---|---|
| Mặc định: `min_frames 3`, `min_detector_conf 0,6`, `min_side_px 60` | 1,8% / 5,3% | 4,6% / 12,9% |
| **A (kế hoạch): `min_frames 2`, `min_detector_conf 0,25`**, `min_side_px 60` | 0% / 0% | 3,1% / 3,2% (cả 2 quả đều ở làn 1) |
| B: như A, thêm `min_side_px 48` | 0% / 0% | 0% / 0% |

`0,25` là `detector_conf` của máy trong `data/settings.json`: mọi ITEM vốn đã đến từ các khung ≥ 0,25.

**Lựa chọn cho pha 2: biến thể A.** File `decisions_shadow/decisions_shadow.example.json` đã đổi theo.
- Mọi nhóm, ở cả hai chế độ, đều dưới 5%.
- Không hạ cỡ crop tối thiểu. Crop nhỏ nhất với A rộng 80 px; với B là 64 px. Chưa biết crop dưới 60 px có làm Decisions
  trả lời kém đi không, nên B chỉ là phương án dự phòng, đo ở pha 2.
- Cách sửa tận gốc cho làn 1 là chỉnh vị trí camera, không phải hạ ngưỡng.
- Code vẫn giữ mặc định của kế hoạch (`min_frames 3`). Lựa chọn nằm trong file cấu hình, và sha256 của cấu hình được gắn
  vào file duyệt ở pha 2.

Lưu ý: chế độ realtime 50 ms gần với laptop chạy CPU hơn là với máy có GPU. Trên GPU, máy xử lý được mọi khung
(11–12 ms một khung), tức gần với `--mode all`.

## 5. Benchmark (mục 6.4)

**Điều kiện chạy:**
- `tools/decisions_bench.py` trên 3 clip có hạt, ở `--mode realtime` không đặt `--process-ms`, tức bỏ khung theo thời gian
  xử lý thật, như app;
- server giả trên 127.0.0.1, chạy trong cùng tiến trình;
- cấu hình biến thể A (mục 4), 2 worker, hàng đợi 32 chỗ;
- mỗi clip chạy một lượt không có shadow, rồi một lượt cho mỗi kịch bản;
- code cuối (`code_sha256` `8d96faf1…`, mục 9).

Mẫu số của cột "Request / quả" là 158 lần qua vạch đếm bằng mắt (57 + 33 + 68).

| Kịch bản | Request / quả | Hàng đợi tối đa | Đầy | Thử lại | Timeout | ITEM → bản ghi p50 / p95 / max | Hook p95, clip tệ nhất |
|---|---|---|---|---|---|---|---|
| Trễ 0,3 s | 152/158 = 0,96 | 1 | 0 | 0 | 0 | 312 / 328 / 343 ms | 0,104 ms |
| Trễ 1 s | 150/158 = 0,95 | 1 | 0 | 0 | 0 | 1.015 / 1.031 / 1.032 ms | 0,108 ms |
| Trễ 3 s | 149/158 = 0,94 | 1 | 0 | 0 | 0 | 3.015 / 3.031 / 3.032 ms | 0,104 ms |
| Lỗi 503 ở 5% | 158/158 = 1,00 (có 8 lần thử lại) | 1 | 0 | 8 | 0 | 515 / 532–1.289 / 2.187 ms | 0,104 ms |
| Timeout 2%, ngẫu nhiên | 151/158 = 0,96 | 1 | 0 | 0 | 0 (*) | 515 / 532 / 532 ms | 0,103 ms |
| Ép 2 lần timeout (`xanh_vang`) | 59 request cho 57 bản ghi | 1 | 0 | 2 | 2 | 516 / 535 / 11.703 ms | 0,111 ms |

(*) Server giả bốc thăm với seed cố định, và trên vài chục request mỗi clip không trúng lần timeout nào. Vì vậy có thêm
lượt ép đúng 2 lần timeout. Ở lượt đó, mỗi lần timeout chờ 10 s (`read_s`), được thử lại đúng một lần, và cả hai đều thành
công. Quả chậm nhất mất 11,7 s từ ITEM tới bản ghi. Hàng đợi vẫn không đầy.

**Ở mọi kịch bản:**
- mỗi ITEM có đúng một bản ghi;
- mọi quả có crop đều `succeeded`; 2–3 quả làn 1 của `nau_den` là `no_stable_crop`;
- 0 `stale`, 0 bỏ dở; bộ ngắt mạch không lần nào ngắt;
- không có ITEM nào bị nghi trùng.

Số ITEM luôn ≤ số đếm bằng mắt (thiếu 4–6 trên 158, không thừa). Vì vậy tỉ lệ trùng (0) không lớn hơn tỉ lệ ITEM thừa của
tracker (0).

**Thời gian thêm trên luồng AI** (đo trực tiếp trong hook, mỗi khung): p50 0,010–0,012 ms, p95 0,09–0,11 ms, p99 ≤ 0,20 ms,
lớn nhất 0,80 ms. Ở 8 lượt của mục 3, lớn nhất là 1,06 ms, chỉ ở một khung.

Thời gian của cả khung, so giữa lượt bật và lượt tắt shadow, gồm cả phần các luồng worker và server giả lấy CPU:
- trên các cặp lượt chạy cùng tốc độ máy: p50 lệch −0,13 tới +0,35 ms, p95 lệch −0,18 tới +0,58 ms;
- lượt ép timeout: p50 −0,12 ms, p95 +0,01 ms.

Laptop đổi qua lại giữa hai mức tốc độ, khoảng 24–25 ms và 35–36 ms một khung, kể cả khi không có shadow. Ví dụ ở mục 3,
`nau_den` không có shadow chạy 25,1 ms, còn `xanh_vang` không có shadow chạy 35,6 ms. Lượt `xanh_vang` không có shadow của
benchmark chính rơi vào mức nhanh, các lượt có shadow rơi vào mức chậm, nên cặp đó (lệch khoảng 11 ms) không so được.

**Các kiểm tra khác:**
- **`--mode all` qua server giả trễ 1 s:** ITEM giống hệt lượt không có shadow trên cả 3 clip; 0 lần hàng đợi đầy, 0
  `stale`, 0 bỏ dở; `put()` chặn và `drain()` đúng như thiết kế.
- **Cụm ITEM dày:** test tổng hợp `test_decisions_pipeline.py` cho 8 ITEM trong 2,3 s, qua server giả trễ 1 s: 0 lần đầy,
  hàng đợi sâu nhất 6, cả 8 quả `succeeded`.
- **Số ITEM ở `--mode realtime`** lệch ±1 giữa các lượt, kể cả giữa hai lượt cùng bật shadow (`do`: 32, 31, 32, 31, 31).
  Đó là do bỏ khung theo thời gian thật, đúng như kế hoạch 6.3 đã nói trước. "ITEM giống hệt" được kiểm ở `--mode all` và
  `--process-ms` cố định (mục 3).

Replay không chờ thời gian thật giữa các khung. Ở mức 24 ms một khung, clip chạy nhanh hơn thời gian thật khoảng 1,4 lần,
nên ITEM đến hàng đợi dày hơn ngoài đời.

Ngưỡng đạt của mục 6.4:
- thời gian thêm p95 ≤ 1 ms: **0,11 ms**;
- ITEM giống hệt: **đạt**;
- 0 lần đầy ở kịch bản 1 s: **0**;
- `--mode all`: **0 đầy, 0 stale, 0 bỏ dở**;
- tỉ lệ trùng ≤ tỉ lệ ITEM thừa: **0 ≤ 0**.

## 6. Phản biện độc lập

Code được soát hai lượt, mỗi lượt do một agent độc lập chỉ đọc, không sửa file. Mỗi lỗi tìm ra đều được tái hiện bằng
script riêng (chỉ dùng 127.0.0.1 và key giả) rồi mới sửa. Mỗi bản sửa có test, và test đó phải hỏng khi đưa lỗi cũ trở
lại:
- lượt 1: 16 phép thử như vậy cho worker/observer; gần như mọi test mới của client HTTP hỏng trên code cũ (2 test qua được
  cả trên code cũ vì hành vi đó vốn đã đúng);
- lượt 2: 10 phép thử cho cổng; mọi test mới hay test đã sửa của client và worker hỏng trên code cũ.

**Lượt 1: 13 lỗi.** Không lỗi nào làm đổi ITEM, mở mạng khi thiếu khóa hay nhận clip niêm phong. Bốn lỗi nặng nằm ở đường
gửi thật (pha 2):
1. Key có ký tự xuống dòng ở cuối (ví dụ đọc bằng `Get-Content -Raw`) đi vào thông báo lỗi rồi bị ghi vào `results.jsonl`.
2. Giới hạn thời gian của một request chỉ áp lúc đọc body. Server nhỏ giọt header giữ một request 9,03 s khi giới hạn là
   2,8 s.
3. Cổng mở client http mà chưa kiểm hết file duyệt:
   - không kiểm upload-manifest;
   - chạy lại cùng lệnh thì gửi lại mọi quả;
   - `--dry-run-upload` không ép client giả;
   - không bắt buộc cờ `--decisions-client http`.
4. Trần request và tiền tính theo từng clip, từng thư mục kết quả và từng ngày, nên không cộng dồn.

Chín lỗi nhỏ:
- luồng AI có thể đứng 4 s khi hàng đợi đầy;
- tên clip có dấu làm hỏng header;
- vết `behind` mang ITEM bị mất crop;
- vài đường lỗi bất ngờ làm mất bản ghi;
- lỗi dựng nhánh thoát ra thành traceback;
- bộ nhớ của bộ chống trùng tăng không giới hạn;
- mapping viết cứng ba thuộc tính lỗi và phá thế hòa theo thứ tự dict;
- chặn clip niêm phong chỉ ở `replay.py`;
- bốn chỗ nhỏ khác trong worker.

Đã sửa hết. Ngoài ra, agent viết test cho mục 6.3 tìm ra thêm một lỗi: observer cũ ghi được vào khung hình mà classifier
đọc ngay sau đó (tô đen khung thì route R thành X). Nay observer chỉ nhận view chỉ đọc.

**Lượt 2: không có lỗi nặng.** Cả 13 bản sửa của lượt 1 đều đã được kiểm lại là đúng. Có 1 lỗi đáng kể:
- **Lỗi đáng kể:** cấu hình đặt được `api_key_env` thành một biến khác (ví dụ token HuggingFace), khi đó cổng mở mà không
  cần `OPENAI_API_KEY`, và token kia bị gửi sang OpenAI. Nay tên biến cố định là `OPENAI_API_KEY`, ở cả cấu hình, file
  duyệt lẫn client.
- **Mười lỗi nhỏ:**
  - dry-run chưa dùng đúng thiết lập bị ép của lô thật;
  - `max_sends_per_fruit` > 1 được nhận dù chỉ có biến thể `x1`;
  - bộ ngắt mạch tính theo clip, không theo lệnh;
  - key bị server trả lại dưới dạng escape JSON lọt qua bộ kiểm;
  - mã request ghi lại khác mã đã gửi;
  - lỗi TLS bị thử lại như lỗi tạm thời;
  - biến `SSLKEYLOGFILE` được tôn trọng;
  - tiền tố niêm phong tắt được bằng cấu hình;
  - khóa JSON lặp lại trong file duyệt;
  - sổ gửi gắn với thư mục code. Nay sổ nằm ở `%LOCALAPPDATA%\CoffeeSorterAI\decisions-state`, dùng chung cho cả máy.
- Thêm hai điểm vặt.

Đã sửa hết. Thêm một kẽ hở mà agent sửa lượt 2 tìm ra khi kiểm lại: khi hàng đợi nghẽn ở `--mode all`, ITEM dự đoán có thể
chưa kịp so với ITEM thật, nên cùng một quả bị gửi hai lần. Nay, khi `dedup.action = skip` (bị ép ở lô thật và ở
dry-run), một ITEM dự đoán mà việc so trùng chưa xong sẽ ra `review_required(duplicate_check_incomplete)`: không giữ chỗ
ngân sách, không ghi vào manifest, không gửi.

## 7. Giới hạn và rủi ro còn lại

1. **Chưa có số chất lượng.** Client giả trả lời theo màu trung bình của crop. `tools/decisions_eval.py` đã viết và có
   test, nhưng in cảnh báo và ghi `meaningful: false` khi client không phải `http`.
2. **Môi trường test không phải môi trường của máy.** Smart App Control đang chặn `python.exe` trong `.venv` của app,
   Python 3.11 của uv, numpy của `.venv` app và DLL `sip` của PyQt6. Vì vậy test và replay chạy bằng Python 3.12 của
   python.org, thư viện của `.venv` repo huấn luyện, và một PyQt6 giả (thư mục `D:\coffee-sorter-work\py312-app-stubs`).
   - Giao diện Qt thật chưa được thử. Pha 1 không đụng tới giao diện.
   - Các test cũ của app hỏng vì môi trường (6 lỗi và 2 hỏng trong `test_classifier_outputs`, 1 lỗi trong `test_replay`)
     hỏng y hệt trên cây `9138b53` chưa sửa, cùng môi trường.
3. **Đường http chưa từng chạm tới `api.openai.com`.**
   - Đã kiểm với DNS giả và TLS trên 127.0.0.1.
   - Bài test bắt tay TLS trọn vẹn dùng một context không chứng chỉ, chỉ trong test, vì Smart App Control chặn cả
     `openssl` lẫn `cryptography` nên không tạo được chứng chỉ thử. Code chạy thật dùng context mặc định có kiểm chứng
     chỉ và tên máy.
4. **Chọn an toàn hơn là tiện.**
   - Lỗi bắt tay TLS (kể cả `SSLEOFError` do mạng chập chờn) dừng cả lệnh, và crop đó vẫn bị tính là đã gửi.
   - Mỗi file duyệt chỉ cho gửi mỗi quả một lần. Muốn gửi lại quả lỗi thì cần một manifest và một file duyệt mới.
5. **View chỉ đọc chỉ chặn ghi nhầm.** Code cố ý bật lại cờ ghi thì vẫn ghi được vào khung, vì numpy cho phép.
6. **Trạng thái của client http** nằm ở `%LOCALAPPDATA%\CoffeeSorterAI\decisions-state`.
   - Không được xóa thư mục này khi một file duyệt còn dùng.
   - Nếu còn sót `budget.lock` do tiến trình bị giết, mọi lần gửi sẽ ra `budget_lock_timeout`; chỉ xóa tay file này khi
     không có lượt chạy shadow nào.
7. **Luật `black_subtype` của mục 4.1 chưa có**, vì lược đồ mặc định không hỏi câu này (Q4).
8. **Replay không chờ thời gian thật giữa các khung**, nên ITEM tới hàng đợi dày hơn ngoài đời. Số đo hàng đợi ở mục 5 là
   bi quan.
9. **Chỉ một phiên quay, một điều kiện sáng.** Làn 1 cho crop nhỏ vì bị vách che.

## 8. Trước pha 2: việc của chủ dự án

Pha 2 là lần đầu crop rời máy. Code từ chối gửi nếu thiếu bất kỳ bước nào dưới đây.

1. **Trả lời Q5 (duyệt gửi crop).** Cần quyết định:
   - nguồn: đề xuất 3 clip có hạt của phiên 1 (`xanh_vang`, `do`, `nau_den`);
   - trần request và trần tiền: đề xuất 200 request và 1 USD;
   - ghi nhận rằng OpenAI giữ log giám sát lạm dụng 30 ngày, có dùng ZDR hay không, chọn vùng xử lý;
   - ai đặt key: khuyến nghị chủ dự án tự đặt, chỉ trong cửa sổ PowerShell đang chạy (`$env:OPENAI_API_KEY = "..."`),
     không dùng `setx`, không ghi vào file.
2. **Xác nhận Q3 và Q4**, hoặc chọn biến thể lược đồ (`level2_yellow`, `other_appearance`, bỏ lớp lỗi).
3. **Q6.** Đề xuất bậc A: 158 quả của phiên 1, nhãn là nhóm của clip.
4. **Trình tự** (README mục 10):
   - tôi chạy dry-run `--dry-run-upload` trên đúng các clip đó, ra một upload-manifest gồm số crop, sha256 từng crop và
     chi phí ước tính;
   - chủ dự án đọc và duyệt: một file duyệt mới theo mẫu mục 7.6, ghi sha256 của manifest;
   - chủ dự án đặt key trong cửa sổ PowerShell;
   - chạy lô thật với đủ 4 khóa;
   - chạy `tools/decisions_eval.py` để có ma trận 3 mức, tỉ lệ hạt khô lọt vào U/R và khoảng Wilson 95%.

   Ước tính của kế hoạch là khoảng 0,02 USD cho 158 quả; số token thật chỉ có ở pha 2.
5. **Commit hay không:** nhánh `wt-decisions-shadow` chưa được commit.

## 9. Mã kiểm tra

| Thứ | sha256 |
|---|---|
| Lược đồ `coffee_decisions_v1.json`, JSON chuẩn hóa | `7d5adba57da56271cfa861d02101fe44392a85e61e9ff62aaf8c68bf04c3a181` (byte của file: `169feb4e…`) |
| Mapping (bảng mức và ngưỡng) | `8cf3adeea131dc7d2f0b89d8b4d98cc6cea0f60464f53721d5a39964d1aef4f2` |
| Cấu hình mẫu, biến thể A, đã gộp với mặc định | `609a8e38743763c5b363ef9d8b94148851e6a5fb592483e0078b38d46632f230` (byte của file: `6ad59bbb…`) |
| Code `decisions_shadow/` (`code_sha256`), bản cuối | `8d96faf17707c1c90fbb60a65d262f90256a57a874f2cdd4e7611443b011d0d5`. Benchmark mục 5 và lượt test cuối chạy trên bản này; các lượt ở mục 3 chạy trên bản trước lượt sửa thứ hai, `344141064ecd87c9…` |
| Detector `coffee-v3-s1-detector-yolo11n.onnx` | `b60fbd3c7ae9de0cdfefbfc5ef0cd2f1ed9ff2a2bdc5c47abb7105d1d988d139` |
| Classifier `coffee-v3-s1b-classifier-efficientnet_b0.onnx` (+ `.data`) | `661ec38de2f250c0257d35a6c81eb89fb0be11e21dc8c509c5449ef9a401cb37` (`.data`: `7a5e7b09…`) |

- Code nền: `9138b53` (nhánh `live`). Nhánh làm việc `wt-decisions-shadow` chưa commit.
- Tài liệu API đọc ngày 2026-10-16 (phụ lục A của kế hoạch); pha 1 không đọc lại.
- Kết quả chạy nằm trong worktree, ở `data/decisions/final/` (không đưa vào git):
  - `on-*` / `off-*`: các lượt có và không có shadow của mục 3;
  - `decisions-*`: kết quả shadow của mục 3;
  - `bench/`: benchmark của mục 5.
- Biến thể crop A/B ở mục 4 chạy trên một bản chụp của code: code trước lượt sửa thứ hai, cùng `code_sha256` với mục 3.
  Kết quả và hai file cấu hình biến thể được chép vào `data/decisions/final/crop-variants/`.
