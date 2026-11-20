# Coffee Sorter AI — 3 làn, 2 khối đánh, 3 thùng

Bố trí đang dùng (máy ba ngả, kế hoạch `'D'`, chủ máy chốt ngày 2026-10-30: "chạy tới cuối băng là hạt chín, khối 1
là chưa chín, khối 2 là không đạt"):

| Vị trí theo chiều hạt đi | Nhóm tách | Hạt đi tiếp |
|---|---|---|
| Khối 1, 3 solenoid | Chưa chín (xanh đến vàng) | Mọi hạt còn lại |
| Khối 2, 3 solenoid | **Khô + vật khác + lỗi** (quả khô; vật không phải quả cà phê; quả AI không nhận diện được; vật không có lệnh của AI; hạt xanh khối 1 bỏ phát) | Hạt chín |
| Cuối băng | **Chín** (đỏ tươi đến đỏ sẫm), không bao giờ bị đánh | Không có |

Năm nhóm app hiển thị, theo lời chủ máy (2026-10-30): "quả chín là chín, chưa chín là chưa chín, khô là quả khô, vật
khác là vật không phải quả cà phê, lỗi là quả không nhận diện được".

| Nhóm trên màn hình | Mã (cột `route`) | Là gì | Rời băng ở |
|---|---|---|---|
| Chưa chín | `U` | vỏ xanh đến vàng, kể cả quả đỏ chưa tới 2/3 bề mặt | Khối 1 |
| Khô | `D` | quả khô (model 5 màu: nâu hoặc đen) | Khối 2 |
| Vật khác | `V` | vật không phải quả cà phê; chỉ có khi classifier có nhóm này (classifier 4 nhóm, mục 2) | Khối 2 |
| Lỗi | `X` | quả AI không nhận diện được: chưa đủ chắc sau biểu quyết (dưới ngưỡng, sát nhóm khác, hoặc thấy quá ít lần) | Khối 2 |
| Chín | `R` | vỏ đỏ tươi đến đỏ sẫm, phủ ít nhất 2/3 bề mặt quả | Cuối băng |

Giao thức với ESP32 không đổi (chỉ có `U`, `D`, `R`, `X`): app gửi vật khác xuống bo thành `D`, nên khối 2 đánh nó
như quả khô; app vẫn lưu, đếm và hiển thị `V` riêng. Classifier 5 màu và 3 nhóm không có nhóm vật khác, nên với chúng
cột “Vật khác” luôn là 0 và một vật lạ được xếp vào nhóm gần nó nhất (một vật đỏ có thể bị báo là chín và chạy tới
thùng hạt chín).

“Làn” trong app là **3 đường song song**; “khối” là 2 vị trí đánh nối tiếp.
Màn hình có **năm cột đếm** theo thứ tự thùng dọc băng: “Chưa chín” (khối 1), “Khô”, “Vật khác”, “Lỗi” (cả ba ở
khối 2) và “Chín” (cuối băng), thêm cột Tổng (mục 6). Dữ liệu đã lưu và file CSV giữ riêng năm nhóm.

**Khi phiên đang chạy, vật đi qua cảm biến khối 2 mà không có lệnh của AI cũng bị đánh, kể cả bàn tay; ở khối 1 nó
có thể lấy lệnh của một hạt chưa chín đang chờ.** Bấm DỪNG trước khi đưa tay vào băng. (Lời nhắc này nằm ngay trên
tab Giám sát, dưới bảng đếm, và ở cuối tab Cấu hình.)

**Kế hoạch này là `SORT_PLAN = 'D'` của firmware máy 3 làn (mục 9, mặc định).** Từ tối 2026-10-09 tới 2026-10-23 máy
chạy `'T'` (khối 2 đánh hết); từ 2026-10-23 máy chạy `'D'` (bo nạp lại ngày 2026-10-26, dòng
`<INFO:3LAN:A:KHOI2_DANH_LOAI>` thấy ngày 2026-10-27). Ngày 2026-10-29 repo được đổi sang `'R'` (khối 2 chỉ đánh hạt
chín) nhưng bản đó chưa từng được nạp vào bo; ngày 2026-10-30 chủ máy chốt lại `'D'`. Chữ trên màn hình app (tiêu đề
tab Giám sát, bảng đếm, dòng `AI sẵn sàng…` trong nhật ký) viết theo kế hoạch `'D'`; nếu ESP32 mang firmware kế
hoạch khác (`'R'` hoặc `'T'`), app tự nhận ra trong phiên chạy máy và đổi tiêu đề tab Giám sát thành cảnh báo nền đỏ
nói bo đó đang làm gì (`ESP32 CHẠY KẾ HOẠCH R…` / `ESP32 CHẠY KẾ HOẠCH T…`, mục 6); app chỉ báo, không dừng phiên.
Lệnh app gửi xuống ESP32 giống hệt nhau ở cả ba kế hoạch.

## 1. Cài và mở trên laptop Windows

Dùng Python 3.11 hoặc 3.12. Giải nén toàn bộ thư mục, giữ nguyên thư mục `models`.
Mở Terminal trong thư mục có `main.py`:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

Nếu đã dùng Python 3.12 thì thay `-3.11` bằng `-3.12`. Có thể chạy `CHAY_APP.bat`
khi đã cài Python 3.11. Lần đầu cần Internet để cài thư viện; sau đó AI và SQLite chạy
cục bộ, không cần cloud. Camera điện thoại qua URL vẫn cần mạng kết nối với laptop.

App dùng ONNX Runtime bản GPU (`onnxruntime-gpu`, kèm CUDA/cuDNN qua pip), không cần cài
PyTorch/Ultralytics. Khi bấm BẮT ĐẦU, nhật ký ghi `AI chạy trên: GPU (CUDA)` hoặc `CPU`;
máy không có GPU NVIDIA hoặc driver cũ sẽ tự chạy bằng CPU.

Đo ngày 2026-10-05 trên RTX 5060 Laptop, khung 960 px: detector khoảng 9 ms/khung;
classifier khoảng 1,4 ms/hạt (53 hạt/khung mất khoảng 73 ms). Đây là video ghép từ ảnh
validation rất dày hạt, không phải băng chuyền thật; tốc độ thực tế phụ thuộc số hạt và camera.

**Không chép thư mục `.venv` sang máy khác**: nó gắn với đường dẫn Python của máy tạo ra nó.
Trên máy mới hãy tạo lại `.venv` theo lệnh ở trên. Đường dẫn model đã lưu mà không còn tồn tại
sẽ tự quay về thư mục `models` đi kèm.
Không cài `opencv-python-headless` thay cho bản thường trên Windows nếu bạn cần cửa sổ GUI.

## 2. Model đã kèm theo

Ba file được lấy từ `runs/coffee-v2-r2/export` của gói Drive bạn gửi:

- `models/best.onnx`: detector YOLO11n, 1 lớp `coffee`.
- `models/coffee-v2-classifier-efficientnet_b0.onnx`: classifier 5 màu.
- `models/coffee-v2-classifier-efficientnet_b0.onnx.data`: giữ cạnh classifier, không đổi tên.

Classifier kiểm tra thứ tự màu từ metadata: green, yellow, red, brown, black.
Tiền xử lý khớp mã `preprocess_crop_v2` trong dự án train: RGB, resize INTER_AREA,
224×224, chuẩn hóa ImageNet, float32 CHW. Detector dùng letterbox 640×640,
RGB/255, NMS. App lấy biểu quyết EMA trên các lần quan sát cùng ID (tối thiểu 3)
và gom xác suất thành chưa chín (xanh + vàng), chín (đỏ), khô (nâu + đen). Kết quả yếu hoặc sát ngưỡng là “lỗi” (`X`).
`models/model_manifest.json` ghi SHA-256 để đối chiếu đúng file đã gửi.

**Classifier 3 nhóm và 4 nhóm.** Ngoài classifier 5 màu, app nhận classifier có đúng 3 đầu ra theo thứ tự **U, R, D**
(chưa chín, chín, khô) và classifier có đúng 4 đầu ra theo thứ tự **U, R, D, V** (chưa chín, chín, khô, vật khác):
chọn file ở tab Cấu hình như mọi classifier khác. Khi nạp, app đọc số đầu ra của file:
- 5 đầu ra: chạy như trước nay; metadata `class_names` phải ghi green, yellow, red, brown, black.
- 3 đầu ra: nếu file có metadata `class_names` thì nó phải ghi đúng ba nhóm theo đúng thứ tự, viết một trong các
  cách `["U","R","D"]`, `["unripe","ripe","dry"]`, `["chua-chin","chin","kho"]` (nhóm `D` cũng nhận `khong-dat`,
  `Không đạt`, `reject`); thứ tự khác hay tên lớp khác bị từ
  chối. File không có metadata đó vẫn được nạp, app coi thứ tự là U, R, D và ghi rõ điều này vào nhật ký.
- 4 đầu ra: metadata `class_names` **bắt buộc** và phải ghi đúng bốn nhóm theo đúng thứ tự, ví dụ `["U","R","D","V"]`
  (cũng nhận `["unripe","ripe","dry","other"]`, `["chua-chin","chin","kho","vat-khac"]`, `Vật khác`, `foreign`,
  `not-coffee`). File 4 đầu ra không ghi tên lớp bị từ chối (có thể là bốn màu, app không đoán).
- Số đầu ra khác (ví dụ 6): app báo lỗi bằng tiếng Việt và không chạy.

Nhật ký ghi `Classifier 5 màu…`, `Classifier 3 nhóm…` hoặc `Classifier 4 nhóm…` ngay sau dòng `AI chạy trên`. Model
3 nhóm và 4 nhóm không cho màu, nên với chúng: nhãn trên **Ảnh AI** ghi tên nhóm (`chua-chin`, `chin`, `kho`,
`vat-khac`) thay cho tên màu; ngưỡng chắc chắn và cách biểu quyết như classifier 5 màu. Trong SQLite và file CSV, cột
`color` lúc đó chỉ là `green`, `red`, `brown` (và `other` cho vật khác) ghi **thay cho nhóm** U, R, D, V (không phải
màu model đoán). Với model 3 nhóm, hai ô yellow, black của cột `probabilities` luôn bằng 0 (vẫn là vectơ 5 màu như
trước); với model 4 nhóm, cột `probabilities` là bốn số theo thứ tự U, R, D, V và vật khác là một nhóm riêng khi biểu
quyết (không cộng chung với khô). Cột `route` vẫn là quyết định của app.

Ảnh AI ghi trên mỗi hạt: làn, số vết, tên nhóm của app (`chua-chin`, `chin`, `kho`, `vat-khac`, `loi` cho lỗi), kèm
trong ngoặc màu model thấy (classifier 5 màu) hoặc nhóm dẫn đầu của hạt lỗi, rồi điểm, ví dụ `L1 #7 chin (red) 98%`,
`L2 #9 loi (kho) 47%`.

## 3. Chạy xem AI trước

1. Đặt camera nhìn từ trên xuống, thấy đủ 3 làn **trước khối 1**, rồi vẽ 3 vùng làn ở tab Cấu hình (chưa vẽ thì
   app chia ảnh thành 3 cột đều nhau theo chiều ngang); camera đặt cố định, không lia/zoom lúc chạy.
2. Tab **Cấu hình**: camera `0` hoặc `1` cho webcam; có thể nhập URL camera điện thoại
   hoặc đường dẫn video lưu sẵn. Video lưu sẵn chỉ được dùng để xem AI.
3. Chọn chiều đi trong ảnh và vị trí vạch camera. Hạt phải được thấy trước khi qua vạch;
   vạch phải nằm trước cảm biến khối 1 đủ xa để xử lý AI và gửi lệnh xong trước khi hạt đến.
   Nếu các làn không chia đều trong ảnh (camera nghiêng, máy 3 làn): bấm **Vẽ vùng làn**,
   bấm 4 góc cho từng làn từ trái sang phải, rồi **LƯU CẤU HÌNH**. Khi đã vẽ, app chỉ xét
   hạt có tâm nằm trong vùng làn và bỏ mọi khung bên ngoài; số làn là thứ tự vùng đã vẽ.
4. Giữ “Chỉ xem AI”, nhập tên lô/phiên, bấm BẮT ĐẦU. Kiểm tra đúng màu, đúng làn và số đếm.
5. Bấm DỪNG & LƯU PHIÊN. Mỗi lần bắt đầu là một phiên mới, không xóa phiên cũ.

Theo vết (tracker): tab Cấu hình có mục **Cách theo vết hạt**. Mặc định là **v2**: ghép hạt theo
thời gian trôi qua giữa hai khung hình và tốc độ đo được của chính hạt (hạt nhanh hay khung hình bị bỏ
vì máy bận không làm lạc vết), không khóa theo làn (tâm hạt nhảy qua lại sát vách vẫn là một hạt),
khung sai đứng yên không nuốt hạt đang chạy, và hạt khuất ngay trước vạch được phát lệnh ở thời điểm
dự đoán qua vạch. Lệnh chỉ phát cho hạt đã thấy ít nhất ba lần và thật sự đi xuôi làn. Chọn **v1**
để quay về cách cũ (IoU/khoảng cách theo pixel trong từng làn) nếu cần. Các tham số `track_*` của v2
nằm trong `data/settings.json` (quãng đường tính theo tỉ lệ chiều cao ảnh, tốc độ theo số chiều cao ảnh
mỗi giây), giải thích ở `config.py`; giá trị sai kiểu (chữ, số âm) bị thay bằng mặc định và app ghi một
dòng vào nhật ký.
Tracker v2 còn làm ba việc để mỗi hạt đúng một lệnh trên băng tải thật:
- Thời gian giữa hai khung hình được tính bằng số khung camera đã qua nhân chu kỳ khung, không bằng giờ
  từng khung tới máy (giờ đó lúc sớm lúc muộn tới cả trăm mili giây dù camera chụp đều). App đưa số thứ tự
  khung của camera cho tracker; khi phát lại file video trong app, số khung của file được dùng theo cách đó
  (công cụ `tools/replay.py` cũng vậy, nên dấu thời gian trong file hay trong .csv không làm lệch kết quả).
- Khung của detector hay dài ra một phía (dính vào đầu chặn cuối làn, dính một khung sai nằm sát hạt):
  tracker đi theo mép khung còn chạy đúng nhịp thay vì tâm khung.
- Khung thừa quanh hạt (khung mờ nằm trước mặt hạt, khung bám sau đuôi hạt, vết bị đứt rồi sinh lại) được
  gộp vào hạt đó: một hạt chỉ có một lệnh. Vì vậy **hai hạt thật chạm đuôi nhau** mà hạt sau chỉ được
  thấy lần đầu khi đã chạm hạt trước có thể chỉ được một lệnh, trừ khi hạt sau được thấy rõ, tách khỏi hạt
  trước, trong ít nhất 5 khung hình. Thả hạt giãn cách.
Hạt phải đi một chiều, giãn cách, không chồng lên nhau hay vượt nhau. ID có thể sai khi hạt sát
nhau/mất hình/đảo chiều; không thể bảo đảm nhận đúng từng hạt chỉ bằng đếm FIFO trong các tình huống đó.
Model có phát hiện giả trên ảnh đen/trắng trơn khi thử; phát hiện đứng yên không qua vạch
sẽ không được đếm. Cần kiểm tra phông băng, ánh sáng và video thật trước khi chạy máy.
Báo cáo validation trong gói train không phải kiểm định băng chuyền thực tế.

## 4. Nạp ESP32

Máy có **3 làn × 2 khối**: nạp firmware và làm theo hướng dẫn ở mục 9 (`firmware/CoffeeSorter_ESP32_3Lan`). Bản
firmware 4 làn cũ (`firmware/CoffeeSorter_ESP32`) đã bỏ khỏi dự án ngày 2026-10-23 (còn trong lịch sử git). Từ ngày
đó app chỉ nói chuyện với firmware COFFEE3: bo còn mang firmware cũ bị từ chối lúc bắt tay (`Không có firmware
COFFEE3 …`), nạp lại là hết. **Code thử cảm biến→đánh cũ không tương thích app này.**

Đấu dây (chân cụ thể ở bảng mục 9): firmware mặc định cảm biến active LOW, MOSFET active HIGH. Nguồn cảm biến 3.3V,
mỗi OUT kéo lên 3.3V bằng 10k; GPIO34/35/36 không có kéo lên nội.
MOSFET nhận tín hiệu 3.3V đã phải thử LED trước; S/IN kéo xuống GND 10k.
Cuộn solenoid dùng nguồn riêng đúng điện áp định mức, diode vạch về cuộn +.
Thứ tự giắc MOSFET phải theo nhãn board, không suy từ màu dây. Không cấp 12/24V vào GPIO.

## 5. Chạy với phần cứng và chỉnh thời gian

> **Máy 3 làn: cách xử lý khi hạt và lệnh AI không khớp, các dòng báo và các hằng số thời gian khác với mục này; xem mục 9.**

- Làm trống băng và vùng giữa camera, khối 1, khối 2 trước mỗi phiên điều khiển.
- Chọn đúng COM, baud 115200; bỏ “Chỉ xem AI”.
- Bấm BẮT ĐẦU, chờ dòng **ESP32: SẴN SÀNG · có thể cấp hạt** rồi mới cấp hạt.
- Thử từng làn và từng nhóm trước khi cấp nhiều hạt.
- Tab Cấu hình có 6 hàng **Chờ / Đánh / Nghỉ** (3 làn × 2 khối). Chỉnh khi đã dừng, lưu rồi bắt đầu lại.
  Chờ tính từ lúc cảm biến tại đúng khối thấy hạt, không phải từ lúc camera thấy hạt.
  Đánh sớm → tăng Chờ; đánh trễ → giảm Chờ. Mặc định 100 / 80 / 300 ms chỉ để thử.
  Chọn Đánh/Nghỉ theo giới hạn xung và chu kỳ làm việc của cuộn.

Laptop gửi quyết định cho **mọi hạt**. ESP32 ghép FIFO với cảm biến
khối 1 theo từng làn; hạt xanh/vàng bị tách ở khối 1 sẽ không vào danh sách khối 2.
Hạt còn lại được ghép với cảm biến khối 2; với kế hoạch `'D'` (mặc định, mục 9) khối 2 kích solenoid cho quả khô,
vật khác (gửi xuống bo là `D`), quả lỗi và vật không có lệnh; hạt chín đi qua tới cuối băng.
Firmware có giới hạn hàng đợi, thời gian chờ hạt, kiểm tra xung chồng nhau và heartbeat.
Nếu không khớp/thất lạc hạt/hết thời gian thì tắt tất cả solenoid và hủy hàng đợi.
App dừng phiên; không tự nối lại hàng đợi cũ sau rút USB/reset ESP32.

Thời gian tối đa chờ hạt (`FIRST_MAX_AGE_MS` / `SECOND_MAX_AGE_MS` đầu file `.ino` ở mục 9): camera→khối1 8 giây,
khối1→khối2 15 giây.
Nếu băng chậm/khoảng cách dài cần chỉnh hai hằng số rồi nạp lại. Khi mất ánh xạ,
dừng cấp hạt, làm trống băng và khởi động phiên mới.

**NGẮT SOLENOID chỉ tắt cuộn, không cắt nguồn động cơ.** Động cơ 24V đang cấp trực tiếp,
phải dừng bằng công tắc riêng. Nút phần mềm không thay cho công tắc dừng nguồn công suất.
Firmware không có phản hồi xác nhận solenoid đã đánh trúng. Nếu đánh hụt hạt xanh/vàng,
thứ tự ở khối 2 có thể lệch; cần hiệu chỉnh cơ khí và thử giãn cách trước.

## 6. Lưu trữ và quản lý

- SQLite: `data/coffee_sorter.sqlite3`, tạo khi mở app, không cần server hay Internet.
- Mỗi hạt qua vạch camera lưu thời gian, ID, làn, màu, nhóm, xác suất và trạng thái lệnh.
  Với classifier 3 nhóm và 4 nhóm, ô màu chỉ là green / red / brown / other ghi thay cho nhóm (xem mục 2).
- Lịch sử: tìm theo tên/ngày, xem tổng năm nhóm và từng làn, xuất CSV UTF-8 cho Excel.
- Màn hình đếm năm cột theo thứ tự thùng của kế hoạch `'D'`: **Chưa chín** (khối 1), **Khô**, **Vật khác**, **Lỗi**
  (cả ba ở khối 2) và **Chín** (cuối băng), thêm cột Tổng; hàng cuối cộng cả phiên. SQLite và file CSV ghi riêng
  từng hạt ở cột `route`: `U` chưa chín, `R` chín, `D` khô, `V` vật khác, `X` lỗi; file CSV có thêm cột cuối
  `route_label` ghi tên nhóm bằng chữ. Lược đồ SQLite không đổi: phiên cũ (chưa có nhóm `V`) vẫn mở và xuất được như
  trước, cột “Vật khác” của chúng là 0.
- Số đếm là theo nhóm AI tại vạch, không theo thùng: phiên chạy bằng firmware kế hoạch khác (`'T'`, `'R'`) thì hạt
  rơi vào thùng khác. Chọn một phiên trong Lịch sử: dưới số đếm từng làn có thêm một câu đọc từ trạng thái lệnh đã
  lưu: `Phiên này chạy kế hoạch D: khối 2 đã đánh N hạt (khô, vật khác, lỗi, chưa chín sót ở khối 1); M hạt chín chạy
  tới cuối băng.`, `Phiên này chạy kế hoạch R: khối 2 CHỈ đánh hạt chín (N hạt); M hạt khô, vật khác hoặc lỗi chạy
  tới cuối băng.` hoặc `Phiên này chạy kế hoạch T: khối 2 đã đánh N hạt, kể cả M hạt chín; không hạt nào được cho đi
  qua khối 2.` (khối 2 chưa gặp hạt chín nào: `Khối 2 đã đánh N hạt; không hạt nào được cho đi qua khối 2.`; nếu
  phiên có lệnh kết thúc ở trạng thái `unconfirmed` thì câu nối thêm `K lệnh không có xác nhận đã đánh (khối bỏ
  phát, lệnh hết hạn hoặc phiên dừng giữa chừng): hạt của các lệnh đó có thể đã chạy tới cuối băng.`)
  (phiên xem AI và phiên chưa có phản hồi của khối 2 thì không có câu này).
- **App tự đối chiếu kế hoạch của ESP32 với chữ trên màn hình.** Chữ trên màn hình viết theo kế hoạch `'D'`
  (khối 2 đánh khô, vật khác và lỗi). Trong mỗi phiên chạy máy, app đọc dòng `<INFO:3LAN:…>` của firmware 3 làn (in lúc
  khởi động và ngay sau mỗi lần ARM): `KHOI2_DANH_LOAI` hoặc dòng không ghi kế hoạch (firmware trước
  2026-10-09) = khớp, nhật ký có một dòng `ESP32 chạy kế hoạch D: KHỐI 2 ĐÁNH KHÔ + VẬT KHÁC + LỖI, khớp với màn
  hình (…)`. `KHOI2_DANH_CHIN` (`'R'`) và `KHOI2_DANH_TAT_CA` (`'T'`) = không khớp. Với firmware không in dòng đó (bản cũ hơn 2026-10-09) app suy
  ra kế hoạch khi khối 2 **cho một hạt đi qua** (`…:2:PASS`): hạt chín đi qua = `'D'`, hạt khô, vật khác (bo nhận
  nó là `D`) hoặc lỗi đi qua = `'R'`. Trước đó, nếu dòng ngay sau `<ARMED:…>` không phải
  `<INFO:3LAN:…>` và app chưa biết kế hoạch, nhật ký có MỘT dòng `CHÚ Ý: ESP32 không tự báo kế hoạch (…)`: bo ấy
  mang firmware cũ hơn bản 2026-10-09 (tiêu đề chưa đổi). Không khớp: tiêu đề tab Giám sát đổi thành nền đỏ, nói
  bằng chữ bo đó đang làm gì (`ESP32 CHẠY KẾ HOẠCH R: KHỐI 2 CHỈ ĐÁNH QUẢ CHÍN → KHÔ, VẬT KHÁC VÀ LỖI CHẠY TỚI
  CUỐI BĂNG` hoặc `ESP32 CHẠY KẾ HOẠCH T: KHỐI 2 ĐÁNH HẾT → QUẢ CHÍN RƠI CHUNG THÙNG VỚI KHÔ, VẬT KHÁC, LỖI`), chú thích đổi
  theo, nhật ký có dòng `CẢNH BÁO: ESP32 đang chạy KẾ HOẠCH R (…)` / `…KẾ HOẠCH T (…)`.
  App **chỉ báo, không dừng phiên** (kế hoạch khác vẫn chạy được, lệnh gửi xuống giống nhau); tiêu đề đỏ ở nguyên
  tới lần BẮT ĐẦU sau. Thấy tiêu đề đỏ: hạt đang rơi vào thùng khác với màn hình; nạp lại firmware 3 làn
  (`SORT_PLAN = 'D'`).
  Các phiên xem AI ghi rõ PREVIEW, không giả là máy đã tách.
- Số lượng là **AI đếm tại vạch**. `ACT` chỉ xác nhận GPIO được kích;
  `PASS` chỉ xác nhận cảm biến và quyết định đi tiếp; không xác nhận hạt vào đúng thùng.
- ACK bị mất được gửi lại cùng seq, firmware không tạo thêm hạt trùng.
- Mở lại app sau gián đoạn: phiên chưa kết thúc được đánh dấu INTERRUPTED, dữ liệu vẫn giữ.
- Muốn sao lưu: đóng app hoàn toàn rồi sao chép cả thư mục `data`.
  Khi cập nhật app, giữ thư mục `data` để giữ lịch sử và cấu hình.

## 7. Kiểm tra đã thực hiện

Nạp và suy luận hai model thật; kiểm tra GUI ba tab, thống kê/lịch sử;
kiểm tra Python về 4 nhóm, crossing một lần, lưu/mở lại SQLite, chống trùng, CSV,
handshake, phản hồi Serial chia nhỏ và gửi lại khi mất ACK.
Kiểm tra C++ dùng chính core và toàn bộ sketch qua mock Arduino: FIFO hai khối,
GPIO, debounce, thời gian xung, dừng, watchdog, tràn hàng đợi, xung chồng nhau,
lệnh cũ/sai và tràn millis. **Chưa thử trên ESP32/băng chuyền của bạn hoặc biên dịch
bằng toolchain board thực tế.** Không dùng kết quả này để khẳng định độ chính xác máy.

Chạy lại kiểm tra Python:
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
```

## 8. Quay video dữ liệu (`QUAY_VIDEO.bat`)

Công cụ riêng để ghi lại đúng khung hình app nhận từ camera (Camo), dùng làm dữ liệu train. Không chạy AI,
không cần ESP32. Đóng app Coffee Sorter trước khi mở, vì hai chương trình không dùng chung camera được.

1. Chạy `QUAY_VIDEO.bat`, nhập **Camera ID** giống trong app, bấm **MỞ CAMERA**.
2. Hình phải **DỌC** (cao hơn rộng), kín khung, băng tải chạy **từ trên xuống dưới**. Nếu nhật ký ghi `NGANG`
   hoặc thanh trạng thái báo `HÌNH CÓ VIỀN ĐEN`: sửa trong Camo (xoay/cắt hình), rồi **ĐÓNG CAMERA** và mở lại.
   Viền xanh mảnh quanh hình xem trước chỉ để thấy mép hình; nó không nằm trong file. Hướng băng tải thì công cụ
   không tự kiểm tra được (điện thoại gắn ngược vẫn cho hình dọc): dòng `Hạt phải chạy từ TRÊN xuống DƯỚI trong hình`
   luôn nằm dưới hình xem trước, và mỗi clip ghi `belt_direction: top_to_bottom` bất kể app đang đặt hướng nào.
   Khoảng 5 giây sau khi mở camera, công cụ đo xong **tốc độ bình thường** của camera. Camo qua Media Foundation
   đưa đều khoảng 29,4–29,5 khung/giây dù khai báo 30; khi đó nhật ký có dòng `Camera đưa đều 29.4 khung/giây
   (khai báo 30)…`: đó là bình thường, không phải mất khung. Nên chờ qua 5 giây đó rồi mới ghi clip đầu tiên.
3. Mỗi clip là **một nhóm hạt**: chọn nhóm, nhập số hạt thả vào, **BẮT ĐẦU GHI**, chờ dòng trạng thái đỏ
   `ĐANG GHI` và số khung trong dòng đó bắt đầu tăng rồi mới thả hạt, **DỪNG GHI**. Đầu mỗi buổi ghi một clip
   **Băng tải trống** trước.
   Thanh trạng thái nền đỏ = đang ghi, đang có sự cố, hoặc clip vừa rồi phải ghi lại.
4. Sau clip có hạt: gõ **số hạt nhặt lại** rồi Enter (với clip sạch, ô đã sẵn con trỏ). Số lệch thì ghi lý do vào ô
   *Ghi chú sau khi ghi*; số lệch nhiều (gõ 2 thay vì 20) thì trong hộp hỏi lý do Enter rơi vào `Sửa lại số`.
   Lỡ lưu nhầm số: bấm **SỬA SỐ ĐÃ LƯU**, gõ số đúng rồi LƯU (clip có thêm `count_out_corrected: true`); sửa được
   cho tới khi bắt đầu clip sau. Không đếm được: **KHÔNG ĐẾM ĐƯỢC**. Clip hỏng (nhầm nhóm, hạt rơi…): **CLIP HỎNG – BỎ**
   (công cụ hỏi lại một lần) rồi ghi lại nhóm đó; công cụ chỉ đánh dấu, không bao giờ xóa hay đổi tên file.
5. Dòng `CẦN SỬA` trong nhật ký nghĩa là clip có vấn đề (mất phần đầu/phần cuối, mất khung, camera chậm, hình đứng
   yên, camera treo, ảnh đen, viền đen, độ sáng trôi…). Khi đó công cụ hiện **hộp cảnh báo phải bấm mới tắt**, dòng
   trạng thái giữ lời nhắc đỏ `CLIP VỪA GHI CẦN SỬA` cho tới clip sau, và nếu vẫn muốn lưu số hạt thì bị hỏi lại
   (`Vẫn dùng, lưu số` / `Trở lại`). Đọc lý do, sửa, rồi ghi lại nhóm đó.
   - **Camera chậm / mất khung** chỉ có một tiêu chí, dùng cho cả báo động lúc đang ghi lẫn file `.json`: tốc độ của
     một giây gần nhất thấp hơn 95 % tốc độ bình thường của chính camera (ví dụ dưới 28 khi camera vẫn đưa 29,4)
     **liên tục hơn 2 giây**, hoặc **một khoảng trống dài hơn 200 ms** giữa hai khung. Lúc đang ghi, dòng trạng thái
     báo ngay `CHỈ … KHUNG/GIÂY` hoặc `CAMERA ĐÃ NGỪNG … ms` (có tiếng báo) và giữ nó tới hết clip; clip nào không
     có báo động đó thì sau khi dừng cũng không bị đánh dấu vì tốc độ khung. Vài khung rớt lẻ tẻ không bị coi là lỗi.
   - **Độ sáng**: chỉ độ sáng *trôi chậm* (trung bình từng giây lệch nhau hơn 12/255 trong một clip) mới là `CẦN SỬA`
     (phơi sáng chưa khóa hoặc đèn thay đổi). Đèn nhấp nháy nhanh (gợn khoảng 1 Hz, cỡ 10 %) chỉ có dòng
     `LƯU Ý: Ánh sáng nhấp nháy nhanh…`: clip vẫn dùng được, khóa phơi sáng không sửa được nó.
6. Clip **tự dừng** giữa chừng (ổ đĩa còn dưới 1 GB, không ghi được file, camera mất hình hoặc treo): có tiếng báo,
   hộp cảnh báo `Clip bị cắt` và lời nhắc đỏ `CLIP VỪA RỒI BỊ CẮT`. **Dừng thả hạt ngay**; hạt thả sau lúc đó không
   được ghi. Xử lý sự cố rồi ghi lại nhóm đó từ đầu. Tiếng báo cũng kêu khi có sự cố trong lúc đang ghi.
7. Trong một buổi mọi clip phải cùng cỡ hình; đổi Camo giữa buổi thì đặt tên buổi mới.

Mỗi clip nằm trong `belt-videos\<tên buổi>\` gồm `<nhóm>_<ngày-giờ>.avi` (MJPEG, đúng từng khung),
`.csv` (thời điểm, độ sáng từng khung), `.json` (nhóm, số hạt, cảnh báo, mã SHA-256) và `.jpg` (khung đầu tiên,
để so khung hình bằng mắt). Clip dài tự cắt thành nhiều phần `_p02`, `_p03`…: **số hạt (`count_in`,
`count_out`) là của cả clip** – tất cả file có cùng giá trị `clip` – không phải của từng file
(`count_scope` = `clip`, `parts_total` = số phần). Giây trong `.csv` của mỗi phần bắt đầu từ 0; `seconds_offset`
trong `.json` cho biết phần đó bắt đầu sau khung đầu tiên của clip bao nhiêu giây.

**Khi làm dữ liệu, bỏ qua** clip có `usable: false`, `status: recording` (chưa đóng xong), `ended_by` khác
`stop`/`rollover`, hoặc có `flagged: true` / `warnings` không rỗng. `flagged` là dấu của cả clip (mọi phần đều
mang): nó là `true` khi file có cảnh báo trong `warnings`, hoặc khi cửa sổ thấy sự cố lúc đang ghi (liệt kê trong
`live_alarms`). Clip có dấu mà người ghi vẫn bấm `Vẫn dùng, lưu số` thì có thêm `kept_flagged: true`: đọc
`warnings` và `live_alarms` rồi mới quyết định dùng hay không. Vài số đo đi kèm: `leading_gap_ms` (từ lúc bấm
BẮT ĐẦU GHI tới khung đầu tiên được lưu), `trailing_gap_ms` (camera đứng bao lâu ngay trước khi dừng),
`expected_fps` (tốc độ bình thường của camera; `expected_fps_source` cho biết nó là `measured` – đo lúc xem trước,
ghi ở `camera_fps_measured` –, `reported` – số camera tự khai, khi clip bắt đầu trước lúc đo xong – hay `nominal` – 30),
`slow_seconds` / `slow_fps` (quãng dài nhất camera chậm liên tục và tốc độ thấp nhất trong quãng đó; quá 2 giây thì
clip bị đánh dấu) và `estimated_missing_frames` (số khung ước lượng thiếu so với tốc độ bình thường: **chỉ là con
số**, tự nó không đánh dấu clip). `brightness_drift` là độ sáng trôi chậm, `brightness_ripple` là phần nhấp nháy
nhanh. `warning_kinds` là tên ngắn của từng dòng trong `warnings` (`cut`, `broken_file`, `short`, `lost_head`,
`lost_tail`, `frames`, `frozen`, `slow`, `black`, `dark`, `clipped`, `light`, `border`, `landscape`, `directshow`);
`remarks` là những dòng `LƯU Ý` không làm clip thành `CẦN SỬA`. Clip tự dừng vì Camo đổi độ phân giải có
`ended_by: size_changed` (camera vẫn chạy; sang tên buổi mới hoặc sửa lại Camo rồi ghi lại nhóm đó).
Nếu file `.json` bị chương trình khác giữ quá lâu, mã SHA-256 được lưu ra file `.sha256` cạnh clip và nhật ký có
dòng `LƯU Ý: chưa ghi được mã kiểm tra…`.

## 9. Firmware cho máy 3 làn (`firmware/CoffeeSorter_ESP32_3Lan`)

Dành cho máy **2 khối × 3 làn**, ESP32 classic / WROOM-32. Giao thức **COFFEE3** (từ 2026-10-23): như COFFEE2 cũ
nhưng bảng thời gian chỉ còn 6 hàng, hàng i = kênh i ở bảng dưới; bắt tay `<HELLO:3>` / `<READY:COFFEE3>`. App và
firmware cũ (COFFEE2, 8 hàng) không nói chuyện được với bản mới. Ba làn chạy độc lập.

**Kế hoạch phân loại.** Hằng số `SORT_PLAN` ở đầu file `.ino` (mục 2 của file), sửa một ký tự rồi nạp lại:
- `'R'` (bản sửa ngày 2026-10-29, chưa từng nạp vào bo; chủ máy đổi lại `'D'` ngày 2026-10-30): khối 1 đánh hạt
  xanh (U); khối 2 chỉ đánh hạt AI báo là chín (R); hạt không đạt (D), hạt chưa chắc (X) và hạt AI không gửi lệnh
  không bị khối nào đánh, chạy tới cuối băng. Đặt thùng: khối 1 = hạt xanh, khối 2 = hạt chín, cuối băng = hạt
  không đạt (cả hạt chưa chắc). Lỗi nặng nhất của kế hoạch này là một hạt KHÔNG chín bị đánh vào thùng hạt chín (hạt AI sót lấy lệnh
  của hạt chín sau nó, hay hạt xanh bị khối 1 đánh hụt mà có hạt chín đi sát sau): phải đặt MIN / MAX của cả hai
  đoạn (`FIRST_*` và `SECOND_*`, mục “BAT BUOC” đầu file) trước khi phân loại hạt thật.
- `'D'` (**mặc định**, chạy trên máy từ 2026-10-23, chủ máy chốt ngày 2026-10-30; máy ba ngả, chữ trên màn hình app
  viết theo kế hoạch này): khối 1 đánh hạt xanh (U); khối 2 đánh hạt không đạt (D) và hạt chưa chắc (X), cùng hạt AI
  không gửi lệnh và hạt xanh lọt qua khối 1; hạt chín (R) không bao giờ bị đánh, chạy tới cuối băng. Đặt thùng: khối
  1 = hạt xanh, khối 2 = hạt không đạt + chưa chắc (trên màn hình app từ 2026-10-30: khô + vật khác + lỗi; app gửi
  vật khác xuống bo là `D`), cuối băng = hạt chín. Kế hoạch này cần đặt MIN / MAX của cả hai đoạn (`FIRST_*` và `SECOND_*`, mục
  “BAT BUOC” đầu file), để hạt AI sót không lấy nhầm lệnh của hạt sau.
- `'T'` (từ tối 2026-10-09 tới 2026-10-23, máy hai ngả): khối 1 đánh hạt xanh (U); **khối 2 đánh TẤT CẢ** những gì đi
  qua cảm biến của nó: hạt đỏ (R), hạt nâu/đen (D), hạt chưa chắc (X), hạt AI không gửi lệnh, hạt xanh lọt qua
  khối 1. Không có gì được phép chạy tới cuối băng. Đặt thùng: khối 1 = hạt xanh, khối 2 = hạt chín (mọi hạt
  không xanh). Chỉ hai thùng. **Bàn tay hay vật lạ đi qua cảm biến khối 2 khi phiên đang chạy cũng bị đánh.**

Bo đang chạy kế hoạch nào: dòng `<INFO:3LAN:A:KHOI2_DANH_CHIN:…>` (`'T'`: `…KHOI2_DANH_TAT_CA…`, `'D'`:
`…KHOI2_DANH_LOAI…`) lúc khởi động; dòng `<INFO:3LAN:A:KHOI2_DANH_CHIN>` **ngay sau mỗi lần app ARM** (đầu mỗi
phiên, kể cả khi bo không reset lúc app mở cổng); và dòng thứ hai của lệnh `S`. Hai dòng `INFO` có trong nhật ký
của app, và app đọc chúng để đối chiếu với chữ trên màn hình (mục 6: tiêu đề đỏ khi bo chạy kế hoạch khác). Phần
còn lại của mục này viết từ khi máy chạy kế hoạch `'T'`; chỗ nào `'R'` / `'D'` khác thì ghi trong ngoặc.

Ở kế hoạch `'T'`, việc khối 2 đánh **không phụ thuộc lệnh AI**: mỗi lần cảm biến khối 2 thấy vật là một phát cho
solenoid khối 2 của làn đó. Lệnh đang chờ của làn đó (nếu có) vẫn được lấy ra theo quy tắc ghép cũ, chỉ để dòng
`EVENT` mang đúng số `seq` cho app.

| Hạt (kế hoạch `'T'`) | Rơi ở đâu |
|---|---|
| U xanh/vàng | Khối 1 |
| R đỏ, D nâu/đen, X chưa chắc | Khối 2 |
| Hạt AI không gửi lệnh (AI sót), vật lạ, bàn tay | Khối 2 |
| U mà khối 1 bỏ phát vì solenoid còn bận (`SKIP`), hoặc khối 1 đánh hụt | Khối 2 (một hạt xanh lẫn vào thùng hạt chín) |
| Hạt mà khối 2 bỏ phát vì solenoid còn bận (`SKIP` / `NOTE:BUSY`), hoặc khối 2 đánh hụt | Cuối băng |

Cuối băng bình thường **trống**: thấy hạt ở cuối băng nghĩa là khối 2 đã bỏ phát (hai hạt cùng làn quá sát nhau)
hoặc đánh hụt (chỉnh Chờ / Đánh của hàng 4–6). (`'R'`: D, X, hạt AI sót và hạt xanh bị bỏ phát chạy tới cuối băng;
hạt xanh bị khối 1 đánh hụt mà có hạt chín đi sát sau thì bị khối 2 đánh vào thùng hạt chín, kể cả khi đã đặt
MIN / MAX. `'D'`: R chạy tới cuối băng.)

**Hai việc phải làm trước khi chạy hạt thật:**
1. **Vẽ đúng 3 vùng làn trong app** (tab Cấu hình → Vẽ vùng làn → LƯU CẤU HÌNH). Chưa vẽ thì app chia ảnh thành
   3 cột đều nhau: hạt dễ bị gán sai làn.
2. **Đo thời gian hạt đi rồi đặt `…_MIN_AGE_MS` / `…_MAX_AGE_MS`** (xem "Thời gian hạt đi" bên dưới). Cho tới lúc
   đó phải thả hạt thưa.

| Kênh | Vị trí | OUT cảm biến | GPIO S/IN MOSFET | Hàng trong bảng thời gian của app |
|---|---|---|---|---|
| 1 | Khối 1, làn 1 | 27 | 26 | 1 |
| 2 | Khối 1, làn 2 | 32 | 18 | 2 |
| 3 | Khối 1, làn 3 | 33 | 19 | 3 |
| 4 | Khối 2, làn 1 | 34 | 21 | 4 |
| 5 | Khối 2, làn 2 | 35 | 22 | 5 |
| 6 | Khối 2, làn 3 | 36 / VP | 16 | 6 |

Chân và cực tính lấy nguyên từ sketch thử `Test_6_CamBien_6_Solenoid.ino`: cảm biến có hạt = LOW, MOSFET HIGH =
solenoid có điện, 115200 baud. Bảng thời gian trong app có 6 hàng, đúng thứ tự kênh ở bảng trên.
Điều kiện đấu dây (cũng ghi ở mục 4), phải kiểm tra lại trên máy:
- OUT cảm biến tương thích 3,3 V và **không thả nổi**; nếu OUT là open-collector thì phải có điện trở kéo lên 10k
  tới 3,3 V (GPIO34/35/36 không có kéo lên nội). Kiểm tra: băng trống, gõ `S`, cả 6 `RAW` phải là 1.
- Mỗi S/IN của MOSFET **phải có điện trở kéo xuống 10k**. Trong lúc ESP32 reset hoặc đang nạp, 6 chân này thả nổi
  và chỉ điện trở đó giữ solenoid tắt. Kiểm tra: bật nguồn solenoid, giữ nút EN 10 giây, không solenoid nào nhúc nhích.

**Nạp từ Arduino IDE.** Boards Manager: **esp32 by Espressif Systems bản 3.x** (đã biên dịch với 3.3.10;
`sorter_core3.h` cần C++14 trở lên nên bản 2.x nhiều khả năng không biên dịch được — chưa thử). Mở `firmware/CoffeeSorter_ESP32_3Lan/CoffeeSorter_ESP32_3Lan.ino`, giữ
`sorter_core3.h` trong cùng thư mục. Tools → Board → **ESP32 Dev Module**, các mục khác trong Tools **để mặc
định**, chọn đúng cổng COM, bấm Upload. Không thấy cổng COM: cài driver USB của board (CP210x hoặc CH340). IDE
đứng ở `Connecting....`: giữ nút BOOT trên board tới khi bắt đầu ghi. Mở Serial Monitor (115200, Newline) sẽ thấy
`<READY:COFFEE3>` và `<INFO:3LAN:A:KHOI2_DANH_LOAI:…>`; hai dòng này chỉ in một lần lúc khởi động, không thấy thì bấm nút EN hoặc
gõ `H`. **Đóng Serial Monitor trước khi chạy app.**
Trên laptop này bản firmware biên dịch và liên kết xong khi dựng đúng như Arduino IDE (ESP32 Dev Module, mọi mục
Tools mặc định): 313856 byte flash (23 %), 28516 byte RAM (8 %), không cảnh báo, với `SORT_PLAN = 'D'` và giao thức
COFFEE3 (biên dịch lại bằng arduino-cli ngày 2026-10-23). Nếu IDE báo
`An Application Control policy has blocked this file` thì một trong ba điều sau đã xảy ra: có mục Tools bị đổi
khỏi mặc định, gói esp32 đã được cập nhật khỏi 3.3.10, hoặc IDE không được dùng hơn 30 ngày (IDE xóa bản core
dựng sẵn và Windows chặn công cụ dựng lại nó). Đặt các mục Tools về mặc định, hoặc biên dịch trên máy tính khác.

**Thử tay trên Serial Monitor.** Chỉ khi app chưa chạy phiên; khi phiên đang chạy các lệnh này bị coi là lệnh sai,
máy báo `BAD_COMMAND` và tắt hết. Trong 2 giây sau mỗi dòng app gửi (app đang nối vào cổng), lệnh thử tay cũng bị
bỏ qua và máy trả lời `App dang ket noi: bo qua lenh thu tay.`

| Gõ | Tác dụng |
|---|---|
| `1` … `6` | Đánh thử solenoid của kênh đó **một lần**, dài bằng cột Đánh app gửi gần nhất (chưa gửi: 80 ms), rồi nghỉ |
| `S` | Trạng thái 6 kênh: RAW cảm biến (0 = có vật), số lần đã thấy, solenoid IDLE/PULSE/REST, số lần đã đánh, Chờ/Đánh/Nghỉ |
| `H` | Hướng dẫn |
| `X` hoặc `OFF` | Tắt cả 6 solenoid ngay |

Dòng thứ hai của `S` nói kế hoạch đang chạy:
`KE HOACH T: khoi 1 danh hat XANH | khoi 2 danh TAT CA (KHOI2_DANH_TAT_CA) | cuoi bang TRONG`
(`'R'`: `KE HOACH R: … | khoi 2 danh hat CHIN | cuoi bang: hat KHONG DAT`; `'D'`: `KE HOACH D: …`).
Khác sketch thử: không có chế độ `ON` (cảm biến → solenoid) và không có dòng `MON` mỗi 250 ms; xem cảm biến bằng `S`.

**Chính sách khi hạt và lệnh AI không khớp.** Hằng số `MISMATCH_POLICY` ở đầu file `.ino`, sửa rồi nạp lại:
- `'A'` (mặc định): máy **chạy tiếp**. Hạt tới cảm biến mà AI không gửi lệnh: khối 1 không đánh; **khối 2 đánh**
  (khối 2 đánh mọi thứ), nên hạt lạ vào thùng hạt chín. (`'R'`: khối 2 không đánh hạt lạ, nó chạy tới cuối băng;
  `'D'`: khối 2 đánh hạt lạ như hạt chưa chắc.) Khi phiên đang chạy **không đưa tay hay vật lạ qua cảm biến**:
  ở kế hoạch `'T'` **bất cứ thứ gì đi qua cảm biến khối 2 đều bị solenoid đánh, kể cả bàn tay**. Bấm DỪNG trước.
- `'B'`: gặp các trường hợp đó thì `<FAULT:…>`, tắt hết, app dừng phiên. Ở kế hoạch `'T'` cũng vậy:
  vật đi qua cảm biến khối 2 mà không có lệnh AI đang chờ → `<FAULT:UNMATCHED_SENSOR2>`.

Chính sách A **không bỏ qua cảm biến hỏng**. Hai giới hạn (cũng ở đầu file `.ino`, đặt 0 để tắt) vẫn tắt hết và
dừng phiên:
- `SENSOR_SILENT_LIMIT` (mặc định 5): 5 lệnh **liên tiếp** hết hạn ở cùng một cảm biến mà cảm biến đó không thấy
  hạt nào → `<FAULT:SENSOR_SILENT_KxLy>` (K = khối, L = làn). Nguyên nhân: cảm biến hỏng, lệch, tuột dây; vùng làn
  trong app vẽ sai; với khối 2 còn có thể do cảm biến khối 1 báo giả. Nếu tắt giới hạn này, cảm biến khối 2 hỏng
  sẽ để mọi hạt không xanh của làn đó chạy ra cuối băng mà máy không báo gì (`'D'`: mọi hạt không đạt của làn đó
  chạy vào hạt chín).
- `SENSOR_STUCK_MS` (mặc định 3000): khi phiên đang chạy, một cảm biến báo có hạt liên tục quá 3 giây (hạt kẹt,
  cảm biến bị che, dây lỏng) → `<FAULT:SENSOR_STUCK_KxLy>`.

Dòng firmware gửi thêm ở chính sách A (hiện trong nhật ký của app và bảng `hardware_events`; app không dừng):

| Dòng | Nghĩa | Máy làm gì |
|---|---|---|
| `<NOTE:NOITEM:1:làn:n>` | Cảm biến khối 1 thấy hạt, không có lệnh AI nào đang chờ | Khối 1 không đánh; ghi nhớ một mục "hạt lạ" để giữ đúng thứ tự ở khối 2; **khối 2 đánh** nó (`'R'`: khối 2 không đánh) |
| `<NOTE:NOITEM:2:làn:n>` | Cảm biến khối 2 thấy vật, không có gì đang chờ (hạt AI sót, hạt khối 1 đánh hụt, bàn tay…) | **Đánh** (`'R'`: không đánh, hạt chạy tới cuối băng) |
| `<NOTE:EARLY:khối:làn:n>` | Chỉ có lệnh còn quá mới so với `…_MIN_AGE_MS` nên không thể là của hạt này | Như NOITEM; lệnh đó vẫn chờ đúng hạt của nó |
| `<NOTE:BUSY:2:làn:n>` | Vật không có lệnh AI tới khối 2 lúc solenoid còn đang đánh/nghỉ (không có ở `'R'`) | Không đánh được, hạt chạy tới cuối băng |
| `<NOTE:EXPIRED:2:làn:n>` | Hạt lạ đã thấy ở khối 1 nhưng không tới khối 2 trong `SECOND_MAX_AGE_MS` | Bỏ mục đó |
| `<EVENT:mã:seq:khối:SKIP>` | Hạt `seq` cần đánh nhưng solenoid chưa kịp rảnh (hai hạt cùng làn cách nhau dưới Đánh + Nghỉ) | Khối 1: hạt xanh đi tiếp và **khối 2 đánh nó** (một hạt xanh vào thùng hạt chín). Khối 2: hạt đó **chạy tới cuối băng**. (`'R'`: khối 2 không đánh hạt xanh còn sót; `'D'`: hạt không đạt bị bỏ phát ở khối 2 chạy vào hạt chín) |
| `<EVENT:mã:seq:khối:EXPIRED>` | Lệnh của hạt `seq` chờ quá `FIRST_/SECOND_MAX_AGE_MS` mà hạt không tới cảm biến | Bỏ lệnh đó |
| `<INFO:HAT_DI:K1:min=…:max=…:n=…>` | Thời gian hạt đi đo được (ms) từ lúc ESP32 nhận lệnh tới cảm biến khối 1; `n` = số hạt đã đo. Gửi mỗi khi min hoặc max thay đổi (cả hai chính sách) | Không làm gì; dùng để đặt `FIRST_MIN/MAX_AGE_MS` |
| `<INFO:HAT_DI:K2:min=…:max=…:n=…>` | Như trên, từ cảm biến khối 1 tới cảm biến khối 2 | Dùng để đặt `SECOND_MIN/MAX_AGE_MS` |
| `<INFO:3LAN:A:KHOI2_DANH_TAT_CA>` | In ngay sau `<ARMED:…>` của mỗi phiên mới (cả hai chính sách; `'R'`: `…KHOI2_DANH_CHIN`, `'D'`: `…KHOI2_DANH_LOAI`): kế hoạch bo đang chạy | Không làm gì; app đọc dòng này để đối chiếu với chữ trên màn hình |
| `<INFO:CANH_BAO:CHUA_DAT_MIN_MAX:…>` | In sau dòng trên khi `FIRST_MIN_AGE_MS` còn bằng 0 (`'R'` / `'D'`: hoặc `SECOND_MIN_AGE_MS` còn bằng 0): khối 1 đang chạy **không có bảo vệ chống ghép nhầm** | Không làm gì. Thấy dòng này thì phải thả hạt thưa; đo và đặt MIN / MAX (xem "Thời gian hạt đi") |

`n` là số lần xảy ra kể từ dòng trước; firmware gửi nhiều nhất một dòng `NOTE` mỗi 250 ms. Trong lịch sử của app,
hạt có `SKIP` ở khối 2 hoặc `EXPIRED` kết thúc với trạng thái `unconfirmed`. Mọi hạt được khối 2 đánh ghi là
`block2_ACT`, kể cả hạt xanh bị `SKIP` ở khối 1 rồi được khối 2 đánh; ở kế hoạch `'T'` không có trạng thái
`block2_PASS`. (`'R'`: hạt D, X đi qua khối 2 ghi `block2_PASS`; hạt xanh bị `SKIP` ở khối 1 dừng ở `block1_SKIP`
và hết phiên thành `unconfirmed`. `'D'`: hạt R ghi `block2_PASS`.) App không có ô đếm số hạt bị khối 2 bỏ phát:
đếm các dòng `<EVENT:…:2:SKIP>` và `<NOTE:BUSY:2:…>` trong nhật ký / bảng `hardware_events`.
- **Bình thường** là 1 đến 5 dòng `NOTE` trên 100 hạt. `NOTE:NOITEM` hoặc `EVENT …:EXPIRED` cho **phần lớn hạt của
  một làn** nghĩa là vùng làn vẽ sai, camera bị xê dịch hoặc AI không thấy hạt: dừng và kiểm tra, vì khi đó khối
  1 không đánh hạt xanh nào của làn ấy và mọi hạt của làn ấy, kể cả hạt xanh, bị khối 2 đánh vào thùng hạt chín
  (`'R'`: không hạt nào của làn ấy bị đánh, tất cả chạy ra cuối băng).
- **`SKIP` ở khối 2** (hoặc `NOTE:BUSY:2`) nghĩa là một hạt đã chạy ra cuối băng. Thấy nhiều: thả hạt thưa hơn,
  hoặc giảm cột Nghỉ
  của hàng 4, 5, 6 trong app cho tới khi Đánh + Nghỉ ngắn hơn khoảng cách gần nhất giữa hai hạt cùng làn.
- Thấy nhiều `EARLY`: `…_MIN_AGE_MS` đang đặt lớn hơn thời gian hạt đi thật, hoặc vạch camera / tốc độ băng đã đổi.

Dòng `<NACK:NOT_CLEAR…>` (app báo `Không nhận xác nhận cho <ARM:…>`): ESP32 từ chối bắt đầu phiên, và phần đuôi của
dòng nói vì sao. `:BOOT` = bo vừa cấp điện hoặc vừa reset chưa đủ 1 giây. `:K1L2`, `:K2L3`… = cảm biến của khối và
làn đó đang đọc "có vật" (kể cả khi đèn trên cảm biến không sáng: dây tín hiệu lỏng hoặc OUT thả nổi cũng đọc ra
như vậy). Cụ thể: lúc bấm BẮT ĐẦU có vật trước một cảm biến
hoặc một OUT cảm biến đang thả nổi. Làm trống băng; gõ `S` trên Serial Monitor, cả 6 `RAW` phải là 1. Sau khi mở
cổng, firmware từ chối `ARM` trong 1 giây đầu nên vài dòng `NACK` lúc bắt tay là bình thường.

Các lỗi tắt hết và dừng phiên ở cả hai chính sách: `HEARTBEAT_LOST` (mất tín hiệu laptop quá 1,2 giây),
`BAD_COMMAND`, `BAD_CONFIG`, `ITEM_REJECTED` (lệnh sai,
sai phiên, làn ngoài 1–3), `SESSION_CONFLICT`, `QUEUE1_FULL` / `QUEUE2_FULL` / `SHOT_QUEUE_FULL` (hàng đợi đầy; cảm
biến khối 1 nháy liên tục gây `QUEUE2_FULL`; `SHOT_QUEUE_FULL` chỉ gặp khi cột Chờ lớn hơn 8 lần (Đánh + Nghỉ) và cảm
biến nháy liên tục; ở kế hoạch `'T'` mỗi lần cảm biến khối 2 nháy là một phát được hẹn dù không có hạt, nên giữ Chờ
của hàng 4, 5, 6 nhỏ hơn 8 lần (Đánh + Nghỉ), ví dụ Đánh 30 + Nghỉ 20 thì Chờ dưới 400), `RX_OVERFLOW`, `TX_OVERFLOW`, `PULSE_LIMIT` (một cuộn có điện quá 3,1 giây: chốt an toàn thứ
hai), `SENSOR_STUCK_KxLy`. Chỉ ở chính sách A: `SENSOR_SILENT_KxLy`. Chỉ ở chính sách B: `UNMATCHED_SENSOR1/2`,
`STALE_ITEM`, `STALE_QUEUE`, `PULSE_OVERLAP`.

**Thời gian hạt đi** (đầu file `.ino`) — **bắt buộc đo trước khi phân loại hạt thật.** Firmware ghép lệnh AI với hạt
theo thứ tự trong từng làn; thứ duy nhất ngăn ghép nhầm là bốn hằng số tuổi. Mặc định `FIRST_MAX_AGE_MS` 8000,
`SECOND_MAX_AGE_MS` 15000, `FIRST_MIN_AGE_MS` và `SECOND_MIN_AGE_MS` 0 (tắt): với các giá trị này **chỉ cần một
lệnh thừa (AI báo hạt không có thật), một hạt AI sót, một lần cảm biến nháy hay hai hạt dính nhau là mọi hạt đi sau
trong làn đó có thể bị xử lý lệch một hạt** (hạt này nhận quyết định của hạt kia) cho tới khi làn đó trống 8 giây
(khối 1) / 15 giây (khối 2). Firmware không tự biết việc này và không báo gì. Chỉ đặt MIN thôi không chặn được
lệnh thừa; phải đặt cả MAX. Với kế hoạch `'T'`, khối 2 đánh mọi hạt nên lệch một hạt **chỉ còn tác hại ở khối 1**:
một hạt không xanh bị đánh vào thùng hạt xanh, hoặc một hạt xanh không bị khối 1 đánh và rơi vào thùng hạt chín ở
khối 2. Vì vậy với `'T'` chỉ `FIRST_MIN_AGE_MS` / `FIRST_MAX_AGE_MS` quyết định hạt rơi vào thùng nào;
`SECOND_…` chỉ còn để dòng `EVENT` mang đúng `seq` và để bắt lỗi cảm biến khối 2 im lặng. (`'R'`: lệch một hạt ở
khối 2 nghĩa là một hạt không chín bị đánh vào thùng hạt chín.)
- Cho tới khi đặt xong: **thả hạt thưa** — trong một làn, hạt sau chỉ vào khi hạt trước đã qua khối 1
  (`'R'` / `'D'`: đã qua khối 2).
- Cách đo: chạy một phiên trong app, thả thưa vài chục hạt đủ các nhóm (không để hạt nào bị sót hay dính nhau:
  trong nhật ký không có dòng `NOTE` nào). Trong ô nhật ký của tab Giám sát, firmware in ví dụ
  `<INFO:HAT_DI:K1:min=2890:max=3120:n=40>` và `<INFO:HAT_DI:K2:min=1950:max=2080:n=25>` mỗi khi min hoặc max thay
  đổi. Lấy dòng **cuối cùng** của K1 và của K2 (các dòng này cũng nằm trong bảng `hardware_events`). Hạt xanh bị
  khối 1 đánh không tới khối 2 nên K2 chỉ đếm hạt đỏ, nâu/đen và chưa chắc.
- Đặt `FIRST_MIN_AGE_MS` = 70 % min và `FIRST_MAX_AGE_MS` = 130 % max của dòng K1; `SECOND_…` theo dòng K2; nạp
  lại. Khi đó lệnh thừa hết hạn trước khi hạt kế tới, và hạt bị AI sót **hầu như** không còn lấy nhầm lệnh
  của hạt đi sau nó (vẫn nhầm nếu hạt sau bám sát hơn 30 % quãng đường). Khi `FIRST_MIN_AGE_MS` còn bằng 0 (`'R'` / `'D'`: khi
  một trong hai MIN còn bằng 0), sau mỗi lần ARM firmware in `<INFO:CANH_BAO:CHUA_DAT_MIN_MAX:…>` vào nhật ký của app; đặt xong thì dòng đó mất.
- **Cái MIN / MAX không chặn được** (đã ghi lại bằng các phép thử `ripe_limit_*`): trong một làn, hạt không có lệnh
  đi **trước** một hạt có lệnh, gần hơn (thời gian đi − MIN, tức khoảng 30 % quãng đường), vẫn lấy lệnh của hạt đó
  (ví dụ quãng tới khối 1 dài 3000 ms, MIN 2100: đi trước 300 ms thì lấy nhầm, đi trước 1000 ms thì không).
  Với kế hoạch `'T'` việc này chỉ còn tác hại ở khối 1: hạt lạ đi sát trước một hạt xanh bị đánh thay nó vào thùng
  hạt xanh, còn hạt xanh thật rơi ở khối 2.
  Nặng nhất với kế hoạch `'R'`: **hạt xanh bị khối 1 đánh hụt** (firmware đã bắn nên không còn nhớ gì về nó) mà có hạt chín đi sau nó gần
  hơn (thời gian đi khối 1 → khối 2) − `SECOND_MIN_AGE_MS` thì hạt xanh lấy lệnh R của hạt chín và bị đánh vào
  thùng hạt chín; hạt chín thật chạy ra cuối băng. Ví dụ đoạn khối 1 → khối 2 dài 2000 ms, MIN 1400: hạt chín đi sau
  300 ms thì hạt xanh bị đánh, đi sau 800 ms thì không. Cách chặn nằm ở máy, không ở firmware: chỉnh Chờ / Đánh của
  hàng 1–3 cho khối 1 đánh **trúng** (thả 50 hạt xanh, không hạt nào được tới khối 2) và thả hạt thưa. Chính sách
  `'B'` cũng không chặn được: hạt lạ gặp một lệnh đang chờ là “khớp”, không phải lỗi.
- Đoạn thứ nhất tính từ lúc ESP32 nhận lệnh, nên nó đổi theo **vạch camera** (`Vạch camera (% chiều cao ảnh)`),
  tốc độ AI của máy tính và tốc độ băng. Đổi một trong các thứ đó thì phải đo lại, nếu không mọi hạt thành `EARLY`:
  khối 1 không đánh hạt nào và tất cả, kể cả hạt xanh, bị khối 2 đánh (`'R'`: không hạt nào bị đánh, tất cả chạy
  ra cuối băng).
- Kiểm tra chéo bằng giờ trong bảng `hardware_events` của SQLite. Với cùng một `seq`: từ dòng
  `<ACK_ITEM:mã:seq>` tới dòng `<EVENT:mã:seq:1:…>` **đầu tiên** là đoạn thứ nhất; từ dòng `<EVENT:mã:seq:1:PASS>`
  tới dòng `<EVENT:mã:seq:2:…>` đầu tiên là đoạn thứ hai (giờ do laptop ghi, sai lệch cỡ chục ms).

**Kiểm tra.** `tests/test_core3_static.cpp`: trình biên dịch tự chạy logic của `sorter_core3.h` lúc biên dịch
(biên dịch không lỗi = đạt), chạy được bằng chính trình biên dịch ESP32 mà Arduino IDE đã cài:
```
%LOCALAPPDATA%\Arduino15\packages\esp32\tools\esp-x32\2601\bin\xtensa-esp32-elf-g++.exe -std=gnu++2b -fsyntax-only tests/test_core3_static.cpp
```
`tests/test_core3.cpp` và `tests/test_firmware3.cpp` cần g++ trên máy tính (laptop viết firmware không có, nên hai
file này mới được kiểm tra cú pháp, chưa chạy):
```
g++ -std=c++17 -Wall -Wextra -o test_core3 tests/test_core3.cpp && ./test_core3
g++ -std=c++17 -Wall -Wextra -Itests/arduino -o test_firmware3 tests/test_firmware3.cpp && ./test_firmware3
```
Cả ba kế hoạch đều có trong ba file kiểm tra: các tình huống viết trước 2026-10-09 chạy ở kế hoạch `'D'` và
không bị sửa; các hàm `ripe_*` là của kế hoạch `'R'`, trong đó ba hàm `ripe_limit_*` ghi lại các giới hạn đã biết
của kế hoạch đó (hạt không chín bị đánh vào thùng hạt chín khi thứ tự trong làn bị lệch); các hàm `t_*` là của kế
hoạch `'T'` (mọi nhóm ở mọi làn bị khối 2 đánh, hạt lạ bị đánh, hạt xanh lọt qua khối 1 bị đánh, solenoid bận, hết
hạn, chính sách B, khối 1 giống hệt nhau ở ba kế hoạch, chuỗi ngẫu nhiên). Trong `test_firmware3.cpp` bước 1 kiểm
tra bản build mặc định là `'D'`, bước 24 chạy kế hoạch `'T'` qua cả sketch, bước 22 là kế hoạch `'D'`, các bước
còn lại (2–21 và 23) chạy ở kế hoạch `'R'` (đổi kế hoạch bằng hai biến của core).

**Bản firmware có kế hoạch `'T'` (tối 2026-10-09) mới được biên dịch, chưa được nạp và chưa chạy trên ESP32 / băng
chuyền thật.** Sau khi nạp: thử tay từng kênh (`1`…`6`, `S`; dòng thứ hai của `S` phải là `KE HOACH T: …`), **chỉ
đặt hai thùng** (khối 1 = hạt xanh, khối 2 = hạt chín; cuối băng để trống), đóng app rồi mở lại, bấm BẮT ĐẦU và tìm
dòng `ESP32 chạy kế hoạch KHỐI 2 ĐÁNH TẤT CẢ, khớp với màn hình` trong nhật ký (tiêu đề đỏ = bo còn chạy kế hoạch
khác), rồi chạy vài hạt từng nhóm ở từng làn: hạt nào cũng phải rời băng ở khối 1 hoặc khối 2.

## 10. Nhánh shadow OpenAI Decisions (thử nghiệm, pha 1: chưa có mạng)

Kế hoạch đầy đủ: `D:\Project\Ke_hoach_Decisions_API_shadow.md`. Package `decisions_shadow/` gửi **đúng một crop rõ
nhất cho mỗi hạt có lệnh ITEM** tới `/v1/decisions`, chạy ở worker nền qua một hàng đợi có giới hạn, rồi đưa câu trả
lời qua bảng mức cố định (Mức 1/2/3 hoặc `review_required`) và ghi vào `results.jsonl`. **Nó không điều khiển máy:**
route của ITEM vẫn hoàn toàn do classifier local quyết định; lỗi của shadow không bao giờ làm dừng phiên hay đổi lệnh.

Pha 1 chỉ chạy qua `tools/replay.py`, với client `fake` (trả lời ngay trong máy, không mạng, không đọc key) hoặc
`mock` (server giả `tools/decisions_mock_server.py`, chỉ ở 127.0.0.1):
```powershell
copy decisions_shadow\decisions_shadow.example.json data\decisions_shadow.json
python tools\replay.py D:\Project\belt-videos\2026-10-09-buoi1\do.mp4 --group chin --count 33 ^
       --settings data\settings.json --decisions-config data\decisions_shadow.json --decisions-out data\decisions
```
Client `http` (gửi thật tới OpenAI, từ pha 2) chỉ mở khi đủ cả bốn khóa:
1. cấu hình: `enabled`, `client: "http"`, `network.allow_network`, `crop.upscale_factor` = 1 và
   `budget.max_sends_per_fruit` = 1 (code chỉ có biến thể `x1`, nên lần gửi thứ hai của một hạt là gửi lại đúng crop
   đó);
2. cờ lúc chạy, không lưu lại: `--decisions-client http --allow-network --allow-upload --confirmation
   SEND_CROPS_TO_OPENAI_DECISIONS` (`client: "http"` trong cấu hình chưa đủ);
3. file duyệt của chủ dự án (`--decisions-approval`): sha256 khớp `network.approval_sha256`, không khóa nào ghi hai lần,
   đúng kiểu từng khóa, đúng phạm vi, model, lược đồ và mapping, `api_key_env` đúng là `"OPENAI_API_KEY"`, clip nằm
   trong `allowed_sources`, `crop_variants` đúng là `["x1"]`, `max_sends_per_fruit` đúng là 1, có `max_requests` và
   `max_usd`; cùng upload manifest đã duyệt (`--decisions-upload-manifest`): sha256 khớp `upload_manifest_sha256`,
   không khóa nào ghi hai lần, số crop không vượt `max_requests`, clip đang chạy có trong manifest. Một khóa ghi hai lần
   bị từ chối vì JSON lấy giá trị sau còn người duyệt đọc thấy giá trị đầu (file cấu hình cũng vậy);
4. biến môi trường `OPENAI_API_KEY`. Tên biến cố định: `api_key_env` của cấu hình chỉ được là `OPENAI_API_KEY` và cổng
   luôn đọc đúng biến đó, nên một cấu hình sửa tay không trỏ được client sang key của dịch vụ khác (HF, Roboflow,
   W&B).

Thiếu khóa nào thì không có kết nối nào; mọi bản ghi ra `review_required(network_disabled)` và lý do được in ra, ghi
trong `gate.reasons` của header và summary. Key không bao giờ nằm trong file cấu hình, `data/settings.json`, log hay kết
quả. Clip `kiem-tra-*` (theo tên clip hay tên bất kỳ file nào của nó, không phân biệt hoa thường) bị từ chối với mọi
client, ở replay, ở `ShadowRuntime` và ở cổng. Tiền tố này cố định trong code: `sources.refuse_sealed_prefix` của cấu
hình chỉ THÊM được một tiền tố nữa, không bỏ được `kiem-tra-`.

Lô gửi thật luôn có một lần dry-run trước, trên đúng các clip và cấu hình của lô (`--mode all`, cùng máy, cùng
settings):
```powershell
python tools\replay.py D:\Project\belt-videos\2026-10-09-buoi1 --settings data\settings.json ^
       --decisions-config data\decisions_shadow.json --decisions-out data\decisions --decisions-client fake --dry-run-upload
```
- `--dry-run-upload` không bao giờ mở mạng, kể cả khi đủ các khóa của client http: client luôn là client giả, header và
  summary ghi `dry_run: true`. Worker vẫn chọn crop và mã hóa PNG y như lô thật, với đúng các giá trị bị ép của lô thật
  (`dedup.action` = `skip`, `max_sends_per_fruit` = 1, ghi trong `forced_config`), rồi ghi lại các crop SẼ gửi: hạt
  nghi trùng mà lô thật sẽ bỏ không có trong manifest.
- Mỗi LỆNH (một clip hay cả buổi quay) ghi đúng MỘT manifest, `<--decisions-out>\<tên lượt chạy>-upload-manifest.json`,
  gồm mọi clip của lệnh, sha256 từng crop và chi phí ước tính; lệnh in sha256 của file đó. Một manifest cho cả lệnh,
  không phải một manifest mỗi clip, vì file duyệt chỉ gắn với một `upload_manifest_sha256`.
- Chủ dự án duyệt đúng các con số đó: ghi sha256 của manifest vào `upload_manifest_sha256` của file duyệt, sha256 của
  file duyệt vào `network.approval_sha256` của cấu hình, rồi chạy lô thật bằng đúng lệnh đó, bỏ `--dry-run-upload`,
  thay `--decisions-client fake` bằng `--decisions-client http` và thêm `--allow-network --allow-upload --confirmation
  SEND_CROPS_TO_OPENAI_DECISIONS --decisions-approval <file duyệt> --decisions-upload-manifest <manifest trên>`.
- Lô thật chỉ gửi crop có trong manifest (crop khác ra `review_required(crop_not_in_manifest)`), bỏ hạt nghi trùng
  (`dedup.action` bị ép thành `skip`), và mỗi hạt gửi đúng một lần (`max_sends_per_fruit` = 1 ở cả file duyệt và cấu
  hình). Các giá trị bị ép được ghi trong `forced_config` của header và summary.

Trạng thái của client http nằm ở thư mục CỐ ĐỊNH của máy, `%LOCALAPPDATA%\CoffeeSorterAI\decisions-state\`, ngoài thư
mục code và không phụ thuộc `--decisions-out`: chạy từ một worktree khác, từ app chính sau khi gộp code hay sau khi
dọn `data\decisions` vẫn là cùng các bộ đếm và cùng sổ gửi. **Không xóa thư mục này khi một file duyệt còn dùng:** xóa
là tổng của file duyệt và sổ gửi về 0, nên cùng file duyệt gửi lại được các hạt đã gửi.
- `budget-YYYY-MM-DD.json`: request và USD ước tính của cả ngày (`max_requests_per_day`, `max_estimated_usd_per_day`
  trong cấu hình);
- `approval-<sha256 của file duyệt>.json`: tổng request và USD của file duyệt đó qua mọi lượt chạy và mọi ngày
  (`max_requests`, `max_usd` của file duyệt);
- `sent-<sha256 của file duyệt>.json`: số lần đã gửi mỗi crop, nên chạy lại cùng lệnh không gửi lại hạt nào
  (`review_required(already_sent)`);
- `budget.lock`: khóa chung mỗi lần đọc hay ghi các file trên, chờ tối đa `budget.lock_wait_s` (không quá 10 s). Khóa
  còn sót do tiến trình bị giết làm mọi lần gửi ra `budget_lock_timeout`: chỉ xóa tay khi không có lượt chạy shadow nào
  đang chạy.

Trần request của một lệnh là giá trị nhỏ nhất giữa `max_requests_per_run` của cấu hình, `max_requests` của file duyệt
và `--decisions-max-requests`; mọi clip của lệnh dùng chung một trần. Mọi clip của lệnh cũng dùng chung một bộ ngắt
mạch: lỗi dừng lượt chạy (400, 401, 403, 3xx, hết hạn mức, key bị trả lại) ở một clip thì các clip sau của lệnh không
gửi gì nữa (`review_required(breaker_open)`), và `decisions_command.breaker` của báo cáo ghi lý do. Client `fake` và
`mock` chỉ đếm trong bộ nhớ và không bao giờ ghi vào thư mục trạng thái.

Câu trả lời của client `fake` chỉ suy ra từ màu trung bình của crop để thử đường xử lý; nó KHÔNG phải phân loại thật.
Câu trả lời của Decisions không bao giờ được dùng làm nhãn (`label_source_allowed: false` trong mọi bản ghi).

Kiểm tra (không cần mạng, không cần key): `python -m unittest discover -s tests -p "test_decisions_*.py" -v`.

### Trong app với camera thật (pha 3a)

Từ 27/10/2026 `CHAY_APP_DECISIONS.bat` là cách mở app chính. Script hỏi key (không hiện chữ, chỉ nằm trong tiến
trình) rồi mở app ngay trong thư mục này, với `data\settings.json` và cơ sở dữ liệu của app như `CHAY_APP.bat`. Bỏ
trống key thì app chạy y như `CHAY_APP.bat` (shadow báo TẮT). Khi app đóng, script quét kết quả, cơ sở dữ liệu và cài
đặt: không được có key. (Trước ngày đó app này chạy từ worktree `wt-decisions-shadow`, với cơ sở dữ liệu riêng; các
phiên thử shadow 22/10/2026 nằm ở đó.)

Shadow chỉ bật cho một phiên khi đủ cả:
- ô **"Gửi crop tới OpenAI (shadow)"** được chọn. Ô này bỏ chọn mỗi lần mở app, khóa lại khi phiên chạy, và không bao giờ
  được lưu vào `data\settings.json` hay `sessions.settings`. Trong app nó đứng thay cho các cờ lúc chạy của replay;
- phiên **"Chỉ xem AI"** (PREVIEW). Phiên điều khiển ESP32 không bao giờ có shadow ở pha này;
- nguồn là **camera thật**, không phải file video;
- `data\decisions_shadow.json` bật; với client `http`, cổng còn đòi file duyệt có `live_camera_allowed: true` (không cần
  upload manifest, chỉ có trần) và `OPENAI_API_KEY` trong môi trường của app.

Mỗi phiên bật shadow ghi vào `data\decisions\live\app_live_s<số phiên>_<giờ>\` (`results.jsonl`, `crops\`, và
`summary.json` khi xong). Khung log hiện một dòng cho mỗi hạt có ITEM ("OpenAI · hạt … · máy R: AI chưa xếp được
loại … · khả năng là quả cà phê …%") và một
dòng tổng kết sau khi dừng phiên. Lúc dừng phiên, app không chờ: một luồng nền đợi các câu trả lời còn lại (tối đa
`job_deadline_s` + 5 s) rồi ghi `summary.json`; đóng app trước lúc đó thì `results.jsonl` vẫn đủ các dòng đã ghi.
Lỗi của response (429, hết hạn mức…) giữ thêm trong `request.history` các header `retry-after`, `x-ratelimit-*` và mã,
loại, thông báo lỗi (đã che key), để biết đã chạm giới hạn nào.
