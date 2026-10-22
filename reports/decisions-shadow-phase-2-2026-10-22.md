# Báo cáo pha 2: nhánh shadow OpenAI Decisions, lô gửi thật đầu tiên

Ngày 2026-10-22. Theo kế hoạch `D:\Project\Ke_hoach_Decisions_API_shadow.md`, mục 8.1, hàng pha 2: lô preflight 20 crop
của `do.mp4`, rồi phần còn lại của Bậc A, mỗi quả MỘT lần, qua `--decisions-client http`. Lô chạy tối 2026-10-21, từ
20:13 tới 20:34.

Đã gửi:
- **152 crop PNG** của từng quả, đúng 152 crop trong `upload-manifest-lo1.json`, mỗi crop đúng một lần;
- không gửi khung hình hay clip nào;
- nguồn là 3 clip phiên 2026-10-09-buoi1: `do.mp4`, `xanh_vang.mp4`, `nau_den.mp4`.

File duyệt: `D:\Project\coffee-sorter-ai\reports\approvals\coffee-v3-decisions-shadow-owner-request.json` (sha256
`146383a6…b4b8fd3`). Chủ dự án trả lời ngày 2026-10-21: "1. ok 2.giữ như vậy 3.được 4.ok".

Câu trả lời của API chỉ được ghi lại để so, **không điều khiển máy và không bao giờ là nhãn**. Thư mục máy chạy
`D:\Project\CoffeeSorter_AI` không bị sửa.

## 0. Kết luận

**Đường gửi thật chạy đúng và đạt mọi tiêu chí qua pha 2 của mục 8.1.** Nhưng **AI không phân loại được quả nào**: cả
126 câu trả lời đều chọn `uncertain`.

| Tiêu chí pha 2 | Kết quả |
|---|---|
| 0 malformed | 0 malformed, 0 cảnh báo của parser (mục 2) |
| Đã đo phân phối độ trễ | p50 562 ms, p95 973 ms, p99 1.664 ms trên 126 request thành công (mục 2) |
| Quét không thấy key | 405 file, 0 file có chuỗi giống key (mục 6) |
| Chi phí trong trần | 0,0195 USD theo `usage`, trần 1 USD và 200 request (mục 2) |
| Chủ dự án xem câu trả lời cạnh crop | Đã có trang `D:\Project\Xem_anh_pha2_Decisions_2026-10-22.html`; **chủ dự án chưa xem** |
| Báo cáo | File này |

Về chất lượng (Bậc A, mục 5):
- Độ phủ (quả được AI xếp vào một mức): **0/154** lệnh ITEM, Wilson 95% 0–2,4%.
- Accuracy khi coi `review_required` là sai: 0/154. Recall Mức 3: 0/65.
- Không có quả nào để tính accuracy trên quả đã quyết định.
- Xác suất cao nhất AI cho bất kỳ lớp nào trong 16 lớp có tên chỉ là **0,03**.
- AI còn cho rằng nhiều quả nâu đen **không phải quả cà phê**: trung vị `is_coffee` 0,19.

Lý do nhìn thấy được trên chính các crop đã gửi:
- ảnh tối: độ sáng trung vị 66–83 trên 255;
- quả nhòe vì chạy trên băng;
- ảnh nhỏ: cạnh ngắn trung vị 145–179 px.

Nhìn bằng mắt cũng khó nói chắc đó là quả cà phê. Kế hoạch mục 8.2 đã cảnh báo đúng điều này: "Ảnh mềm, chi tiết nhỏ hơn
khoảng 6 px không còn".

**Đề xuất:** dừng ở pha 2. Không gửi thêm ảnh và không sang pha 2b/3a cho tới khi camera và đèn cho ảnh quả rõ hơn
(mục 8). Với ảnh hiện tại, Decisions không cho được ý kiến thứ hai nào dùng được.

Hai việc ngoài dự kiến, mục 1 và mục 6 nói rõ:
- 25 quả nâu đen không có câu trả lời, vì OpenAI trả HTTP 429 (giới hạn tốc độ).
- Key được dán vào khung chat, và một lượt gửi chạy song song với script của chủ dự án. Chủ dự án đã thu hồi key ngày
  2026-10-22.

## 1. Các lượt đã chạy

Mọi lượt dùng cùng mã nguồn: commit `96c4fe2`, cây sạch, `code_sha256 02992145…aadae3a`. Mọi lượt chạy
`tools/replay.py --mode all` với cấu hình `data/decisions/phase2/decisions_shadow_phase2.json`.

| Giờ (21/10) | Lượt | Ai chạy | Request | Kết quả |
|---|---|---|---|---|
| 20:13 | `replay_do_all_20261021-201322-do` | Script `GUI_ANH_DECISIONS.bat` của chủ dự án | 1 | HTTP 429 "hết credit": tài khoản lúc đó 0 USD. Ngắt mạch dừng lượt (`stopped: quota`) |
| 20:18 | `…-201827-do` (preflight 20) | Script của chủ dự án | 20 | 20 câu trả lời, 0 lỗi, kiểm "LÀNH" |
| 20:21 | `…-202120-do` (phần còn lại) | Script của chủ dự án | 0 | Cả 32 quả `already_sent` (xem dưới) |
| 20:21 | `…-202147-do` | Agent, bằng key chủ dự án dán vào chat | 11 | 11 câu trả lời |
| 20:24 | `…-202454-xanh_vang` | Script của chủ dự án | 57 | 57 câu trả lời |
| 20:29 | `…-202924-nau_den` | Script của chủ dự án | 63 | 38 câu trả lời; 25 bị HTTP 429 `rate_limited` rồi `stale` (mục 3). 2 quả `no_stable_crop`, không gửi |

Lượt `202120` không gửi gì, và đó là đúng:
- seq 1 đã được tính là đã gửi ở lượt `201322`: lần gửi lỗi vẫn giữ lượt gửi, vì lỗi có thể đã bị tính tiền;
- seq 2–21 đã gửi ở `201827`;
- seq 22–32 do lượt `202147` chạy song song gửi trước.

Như vậy hai tiến trình đã chạy cùng clip cùng lúc, và sổ gửi bền ở `%LOCALAPPDATA%\CoffeeSorterAI\decisions-state` không
để crop nào bị gửi hai lần. Đây là lần đầu điều đó được thử trên đường thật.

Shadow không làm đổi lệnh của máy:
- 4 lượt `do` ra cùng 32 lệnh ITEM (R 27, X 5);
- so từng seq giữa các lượt, làn, khung ITEM và route local giống hệt (0 khác biệt);
- mọi lượt: hàng đợi sâu nhất 1, 0 `queue_full`, 0 lỗi observer và worker, 0 job bỏ dở khi dừng;
- thời gian hook p95 0,09–0,13 ms, p99 ≤ 0,29 ms mỗi khung.

## 2. Request, chi phí, độ trễ, refusal

| | Số |
|---|---|
| Request (tổng của các summary, khớp số đếm từ bản ghi) | 152 |
| HTTP 200 | 126 |
| HTTP 429 `rate_limited` | 25 (chỉ ở clip nâu đen) |
| HTTP 429 hết credit (`quota`) | 1 |
| Lần thử lại | 0 |
| Crop đã gửi / không có trong manifest / gửi hơn một lần | 152 / 0 / 0 |
| Token input / output (126 câu trả lời) | 194.670 / 0 |
| Token input mỗi request | trung vị 1.641 (1.069–1.667) |
| Chi phí theo `usage` (0,10 USD / 1 triệu token input) | **0,0195 USD** |
| Bộ đếm ngân sách | 152 request, 0,0247 USD |

Bộ đếm ngân sách tính mọi request theo ước tính, kể cả 26 lần 429, nên cao hơn chi phí thật. Cả hai số đều trong trần
1 USD và 200 request. Ước tính trong file duyệt là 0,0304 USD.

Độ trễ trên 126 request thành công:

| | min | p50 | p95 | p99 | max |
|---|---|---|---|---|---|
| Đầu-cuối (ms) | 437 | 562 | 973 | 1.664 | 1.734 |
| `openai-processing-ms` | 174 | 247 | 385 | 465 | 1.166 |

Các lần 429 trả về sau trung vị 313 ms.

Malformed: 0. Câu `appearance_class` không bị từ chối lần nào. Các câu khác có lúc bị AI từ chối trả lời (`refusal`),
tính trên 126 câu trả lời:
- `is_damaged`: 25;
- `is_husk_intact`: 21;
- `is_dry`: 21, trong đó 16 ở quả nâu đen;
- `is_coffee`: 2.

Refusal của một predicate không làm hỏng bản ghi. Parser ghi nó đúng là refusal.

## 3. 25 quả nâu đen không có câu trả lời: HTTP 429

25 trong 63 request của clip nâu đen nhận HTTP 429, được phân loại là `rate_limited` (không phải hết credit). Các lần
429 xen kẽ với các lần thành công trong suốt clip. Clip xanh vàng chạy ngay trước đó gửi 57 request, không có lần 429 nào.

Worker không thử lại các quả này, vì quả đã quá hạn chờ (`stale`). Theo code (`worker.py:623-627`):
- thời gian chờ trước lần thử lại là backoff (khoảng 1 s ở lần đầu) hoặc giá trị `Retry-After` của OpenAI, lấy số lớn hơn;
- nếu chờ xong mà quá hạn chót 30 s của job thì job thành `stale`.

Các job này mới chạy khoảng 0,3 s, nên OpenAI chắc đã yêu cầu chờ hơn 29 s. Giá trị cụ thể **không được ghi lại**: bản ghi
chỉ lưu `x-request-id`, `openai-processing-ms` và `openai-version`, không lưu `Retry-After` hay các header
`x-ratelimit-*`. Vì vậy không biết đã chạm giới hạn nào. Tư liệu ngày 2026-10-16 (`kiem-soat-api.txt:189-203`):
- bậc Build ghi 5.000 RPM cho `gpt-6-luna`;
- chưa rõ Decisions có giới hạn riêng hay không.

Nhịp gửi lúc đó chỉ khoảng 1 request mỗi 3 giây, nên nhiều khả năng đây là một giới hạn riêng của bản beta hoặc của tài
khoản mới.

Hệ quả:
- 25 crop này đã nằm trong sổ gửi, vì một lần gửi lỗi vẫn giữ lượt gửi;
- file duyệt hiện tại không cho gửi lại chúng;
- crop seq 1 của clip đỏ (lần 429 hết credit) cũng vậy.

Với kết quả ở mục 4, gửi lại 26 crop này cũng không đổi kết luận.

## 4. Câu trả lời của AI

| Nhóm clip | Quả (fruit.csv) | Lệnh ITEM | Có câu trả lời | AI chọn `uncertain` | `is_coffee` trung vị (q1–q3) | Xác suất lớn nhất của một lớp có tên |
|---|---|---|---|---|---|---|
| đỏ (`chin`) | 33 | 32 | 31 | 31 | 0,67 (0,41–0,75) | 0,03 |
| xanh vàng (`chua-chin`) | 57 | 57 | 57 | 57 | 0,61 (0,40–0,72) | 0,02 |
| nâu đen (`kho`) | 69 | 65 | 38 | 38 | 0,19 (0,07–0,34) | 0,01 |

Lý do review trên 154 bản ghi:

| Lý do | Số bản ghi | Ghi chú |
|---|---|---|
| `is_coffee_uncertain` | 91 | |
| `not_coffee` | 30 | 21 trong số đó là quả nâu đen |
| `stale` | 25 | |
| `api_uncertain` | 5 | |
| `no_stable_crop` | 2 | |
| `quota` | 1 | |

Trong câu trả lời có tín hiệu, nhưng còn quá yếu và có chỗ đi ngược:
- `is_coffee` tách quả tươi (đỏ, xanh vàng) với quả nâu đen khá rõ: AUC 0,86. Nhưng chiều tách là AI thấy quả khô **ít giống
  quả cà phê hơn**.
- `is_dry` tách nâu đen với phần còn lại chỉ ở mức AUC 0,69, trên 22 quả nâu đen và 83 quả tươi. 16 quả nâu đen bị AI từ
  chối câu này.
- Đây chỉ là mô tả, **không phải chọn ngưỡng**. Kế hoạch mục 8.2 yêu cầu ít nhất 30 quả T và 30 quả F; `is_dry` của nâu đen
  mới có 22.

Chất lượng crop đã gửi (theo nhóm đỏ / xanh vàng / nâu đen):
- cạnh ngắn trung vị 179 / 165 / 145 px (nhỏ nhất 89 / 109 / 80);
- độ nét trung vị 15,8 / 14,3 / 13,1;
- độ sáng trung vị 71,5 / 83,3 / 66,3 trên 255.

Trên trang xem ảnh, phần lớn crop là một vệt đỏ sẫm hoặc nâu nhòe trên nền băng đen.

## 5. Chỉ số Bậc A (mục 8.3)

Công cụ: `tools/decisions_eval.py`, gọi qua `tools/decisions_pha2_tonghop.py`. Công cụ này gộp các lượt của cùng clip
thành một bản ghi mỗi quả: ưu tiên bản có câu trả lời, rồi đến bản đã thật sự gọi API. `meaningful: true` vì client là
`http`.

Nhãn là nhóm clip: `chin` → level1, `chua-chin` → level2, `kho` → level3. Mẫu số là bản ghi có ITEM (154). Quả không có
ITEM được báo riêng ở dưới.

Ma trận 1c, mọi bản ghi:

| Nhóm thật | level1 | level2 | level3 | review_required |
|---|---|---|---|---|
| `chin` (level1) | 0 | 0 | 0 | 32 |
| `chua-chin` (level2) | 0 | 0 | 0 | 57 |
| `kho` (level3) | 0 | 0 | 0 | 65 |

| Chỉ số | Mọi bản ghi (154) | Chỉ quả rõ (110) |
|---|---|---|
| Độ phủ (quả được quyết định) | 0/154 (0–2,4%) | 0/110 (0–3,4%) |
| Accuracy trên quả đã quyết định | không tính được (n = 0) | không tính được |
| Accuracy, coi review là sai | 0/154 (0–2,4%) | 0/110 (0–3,4%) |
| Macro-F1, coi review là sai | 0,0 | 0,0 |
| Recall Mức 3 | 0/65 (0–5,6%) | 0/41 (0–8,6%) |
| Precision Mức 3 | không tính được (0 quả được xếp Mức 3) | không tính được |
| Mức 3 lọt vào U/R đầu-cuối (4b) | 0/65 (0–5,6%) | 0/41 (0–8,6%) |
| Tỉ lệ review | 154/154 | 110/110 |
| Request trên mỗi bản ghi | 0,987 | 0,991 |
| Đồng thuận với route local | không tính được (n = 0) | không tính được |

Số "lọt vào U/R" bằng 0 **không phải công của AI**. Theo chính sách 5.6, bản ghi review cho route X, còn quả không có câu
trả lời giữ route local, mà classifier local cho D ở 61 quả nâu đen và X ở 4 quả.

"Quả rõ" là quả có cờ `clean` trong `coffee-v3-work/s1b/classifier/fruit.csv`, ghép theo làn và khung ITEM (± 15 khung):
15 đỏ, 54 xanh vàng, 41 nâu đen. Báo riêng theo kế hoạch mục 8.2 và Q4, tất cả đều `review_required`:
- đỏ: 7 quả nghi ngờ, 10 quả lệch nhóm (cam, vàng-cam, xanh-vàng);
- xanh vàng: 3 quả nghi ngờ;
- nâu đen: 23 quả "nâu khô hay chín sẫm";
- 1 bản ghi nâu đen không ghép được với quả nào.

Quả không có ITEM:
- đỏ: `do-08`;
- nâu đen: `nd-24`, không qua vạch;
- nâu đen: 4 quả qua vạch không ghép được ITEM nào: `nd-34`, `nd-41`, `nd-62`, `nd-63`. Có 1 ITEM thừa không ghép được,
  nên nhiều khả năng một trong 4 quả này có ITEM lệch khung quá ± 15. Khi đó số quả qua vạch mà không có ITEM là 3, khớp với
  mức "lệch −3" của replay.

## 6. Key và bảo mật

Kế hoạch và file duyệt muốn key chỉ nằm trong cửa sổ PowerShell của chủ dự án (`api_key_scope: process_only`). Thực tế:
- Lượt 20:13 và 20:18–20:34 chạy bằng `GUI_ANH_DECISIONS.bat`, chủ dự án tự dán key vào cửa sổ của script.
- Lúc 20:20 chủ dự án dán key vào khung chat, kèm lời cho phép dùng. Agent đưa key vào biến môi trường của đúng một tiến
  trình (lượt `202147`), không ghi ra file.
- Key vì thế nằm trong lịch sử phiên chat (file transcript của Claude Code, ngoài dự án). **Chủ dự án đã thu hồi key ngày
  2026-10-22.** Lần gửi sau phải tạo key mới và chỉ dán vào cửa sổ script.

Kết quả quét ngày 2026-10-22: 405 file, 0 file có chuỗi `sk-…` dài ≥ 20 ký tự. Cách quét:
- đọc cả UTF-8 lẫn UTF-16, vì log của PowerShell là UTF-16;
- phạm vi: `data/decisions/phase2/` (kết quả, crop, log), `reports/`, `tools/`, thư mục trạng thái
  `%LOCALAPPDATA%\CoffeeSorterAI\decisions-state` và `coffee-sorter-ai/reports/approvals/`.

Lượt `202147` cũng đã quét bằng chính chuỗi key, lúc 20:25 ngày 21/10: 0 file.

Ba điều ngoài kế hoạch, đều không làm lộ gì thêm và không gửi trùng:
- key qua khung chat;
- hai tiến trình chạy song song;
- 25 lần 429.

Tất cả vẫn trong phạm vi file duyệt:
- đúng 3 nguồn, đúng 152 crop trong manifest;
- mỗi crop một lần;
- dưới trần chi phí.

## 7. Giới hạn

- Một phiên, một điều kiện sáng, một tư thế camera. Nhãn là nhóm clip. Classifier local s1b đã học trên chính các clip này.
- Vì AI không quyết định quả nào, pha này **không đo được độ chính xác** của Decisions. Nó chỉ cho thấy: trên ảnh của
  camera và đèn hiện tại, AI không đưa ra được câu trả lời có ích.
- Kết quả là của một model beta (`gpt-6-luna`) vào một ngày. Tài liệu API đọc lại ngày 2026-10-21 (`api_docs_read_on`
  trong file duyệt).
- 26 crop không có câu trả lời (25 `stale`, 1 hết credit) và không gửi lại được dưới file duyệt này.
- Không biết giới hạn nào gây ra 429, vì header không được ghi (mục 3).

## 8. Việc tiếp theo

1. **Trước hết là ảnh.** Camera và đèn phải cho quả sáng hơn, nét hơn và lớn hơn trên khung hình. Ảnh tốt hơn cũng giúp
   detector và classifier local của máy. Chỉ khi đó mới đáng gửi lại.
2. **Nếu sau này thử lại Decisions**, cần lần lượt:
   - quay clip mới qua đường camera của app;
   - dry-run, làm manifest mới;
   - có file duyệt MỚI;
   - dùng key mới.

   Các file duyệt cũ không được sửa.
3. **Sửa nhỏ trong code trước lô sau.** Mỗi việc cần test và soát như pha 1:
   - ghi `Retry-After` và các header `x-ratelimit-*` vào `request.history`;
   - giãn nhịp gửi, hoặc cho lô replay một hạn chót job dài hơn để chờ được `Retry-After`;
   - cân nhắc không tính lượt gửi khi lỗi chắc chắn chưa bị tính tiền (429 hết credit hoặc rate limit). Việc này đổi một
     quyết định thiết kế của mục 5.4, nên cần chủ dự án đồng ý;
   - từ chối chạy khi một tiến trình khác đang dùng cùng file duyệt. Sổ gửi đã chặn được gửi trùng, nhưng hai tiến trình
     song song làm báo cáo khó đọc.
4. Pha 2b (bộ đánh giá có nhãn) và 3a (shadow trong app) **không nên bắt đầu** với ảnh hiện tại.

## 9. Mã kiểm tra

| Thứ | Giá trị |
|---|---|
| Commit mã nguồn của các lượt | `96c4fe2` (nhánh `wt-decisions-shadow`), `code_sha256 02992145182b132eeecd530fd9dc180af160d124f5afa980f4e0d15b5aadae3a` |
| Model | `gpt-6-luna`, endpoint `/v1/decisions` |
| File duyệt | `146383a6f628ce30e0446997be80aa2d4619bac50f21f8cccaffe7772b4b8fd3` |
| Upload manifest `upload-manifest-lo1.json` (152 crop) | `bd0aaeef8f2ca56b707210b2c8f204180f6af921ef781ad457a24174cb716437` |
| `decision_schema_sha256` | `7d5adba57da56271cfa861d02101fe44392a85e61e9ff62aaf8c68bf04c3a181` |
| `mapping_sha256` | `8cf3adeea131dc7d2f0b89d8b4d98cc6cea0f60464f53721d5a39964d1aef4f2` |
| `config_sha256` (ghi trong các lượt) | `6808e306bd4c3efca78f7ca9d4d0be560821f657f11c2a06e5b95aed262ba627` |
| Danh sách sha256 từng crop đã gửi | `data/decisions/phase2/tonghop-2026-10-22/crops_da_gui.csv`, sha256 `c7a0f426ffd9ad831aadc99ac45ac559d3211930b7ab1b209df15cdd8856138e` |
| Số liệu tổng hợp | `data/decisions/phase2/tonghop-2026-10-22/tonghop.json`, sha256 `3ff68f2e80c36151a63114bdc46759022cebc88238610c5f218a15dd09c27942` |
| Công cụ tổng hợp | `tools/decisions_pha2_tonghop.py`, sha256 `892b6db630d17fa775a10ec77067896bbef3a8083e5941844c101bc293323731` |
| Trang xem ảnh | `D:\Project\Xem_anh_pha2_Decisions_2026-10-22.html`, sha256 `0c127f9d4fdf001f0088e721a1c70200c93785cd488ee3b331e31202d707d42d` |
| Ngày đọc tài liệu API | 2026-10-21 |

Chạy lại tổng hợp (chỉ đọc kết quả có sẵn, không mở mạng; thư mục `--out` phải chưa tồn tại):

```
python tools/decisions_pha2_tonghop.py --out data/decisions/phase2/tonghop-<ngày> --html D:/Project/<trang>.html
```
