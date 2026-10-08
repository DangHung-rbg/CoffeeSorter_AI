# Coffee Sorter AI — 4 làn, 2 khối đánh, 3 thùng

Bản cập nhật theo bố trí đã chốt:

| Vị trí theo chiều hạt đi | Nhóm tách | Hạt đi tiếp |
|---|---|---|
| Khối 1, 4 solenoid | Xanh/vàng (chưa chín) | Chín, hạt loại, chưa chắc |
| Khối 2, 4 solenoid | Nâu/đen và hạt AI chưa chắc | Chín |
| Thùng cuối | Hạt chín đỏ tự rơi | Không cần solenoid |

“Làn” trong app là **4 đường song song**; “khối” là 2 vị trí đánh nối tiếp.
Model của bạn nhận diện 5 màu, không có lớp riêng cho mọi dạng mốc, sâu, vỡ hay hư hỏng.
Trong bản này “hạt loại” gom nâu/đen. Hạt chưa chắc được thống kê riêng và cũng vào khối 2,
để không đưa vào thùng chín.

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
và gom xác suất thành xanh/vàng, chín, nâu/đen. Kết quả yếu hoặc sát ngưỡng là “chưa chắc”.
`models/model_manifest.json` ghi SHA-256 để đối chiếu đúng file đã gửi.

**Classifier 3 nhóm.** Ngoài classifier 5 màu, app nhận classifier có đúng 3 đầu ra theo thứ tự **U, R, D**
(chưa chín, chín, khô): chọn file ở tab Cấu hình như mọi classifier khác. Khi nạp, app đọc số đầu ra của file:
- 5 đầu ra: chạy như trước nay; metadata `class_names` phải ghi green, yellow, red, brown, black.
- 3 đầu ra: nếu file có metadata `class_names` thì nó phải ghi đúng ba nhóm theo đúng thứ tự, viết một trong ba
  cách `["U","R","D"]`, `["unripe","ripe","dry"]`, `["chua-chin","chin","kho"]`; thứ tự khác hay tên lớp khác bị từ
  chối. File không có metadata đó vẫn được nạp, app coi thứ tự là U, R, D và ghi rõ điều này vào nhật ký.
- Số đầu ra khác (ví dụ 4): app báo lỗi bằng tiếng Việt và không chạy.

Nhật ký ghi `Classifier 5 màu…` hoặc `Classifier 3 nhóm…` ngay sau dòng `AI chạy trên`. Model 3 nhóm không phân
biệt xanh với vàng, nâu với đen, nên với nó: nhãn trên **Ảnh AI** ghi tên nhóm (`chua-chin`, `chin`, `kho`) thay
cho tên màu; ngưỡng chắc chắn, bảng đếm, lệnh gửi ESP32 và lịch sử không đổi. Trong SQLite và file CSV, cột
`color` lúc đó chỉ còn ba giá trị `green`, `red`, `brown` ghi **thay cho nhóm** U, R, D (không phải màu model
đoán), và hai ô yellow, black của cột `probabilities` luôn bằng 0; cột `route` vẫn là quyết định của app.

## 3. Chạy xem AI trước

1. Đặt camera nhìn từ trên xuống, thấy đủ 4 làn **trước khối 1**. Các làn phải khớp
   bốn vùng chia đều theo chiều ngang ảnh; camera đặt cố định, không lia/zoom lúc chạy.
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

## 4. Nạp ESP32 mới

**Code thử cảm biến→đánh cũ không tương thích app này.**

Mở `firmware/CoffeeSorter_ESP32/CoffeeSorter_ESP32.ino` bằng Arduino IDE.
Giữ `sorter_core.h` trong cùng thư mục. Chọn board ESP32 Dev Module (ESP32 classic/WROOM),
nạp firmware rồi đóng Serial Monitor để app sử dụng COM. Tốc độ firmware là 115200.
Mapping giữ nguyên bảng chân đã gửi:

| Vị trí | OUT cảm biến | GPIO S/IN MOSFET | Đầu ra tải |
|---|---|---|---|
| Khối 1, làn 1 | 27 | 26 | A CH1 |
| Khối 1, làn 2 | 32 | 18 | A CH2 |
| Khối 1, làn 3 | 33 | 19 | A CH3 |
| Khối 1, làn 4 | 25 | 23 | A CH4 |
| Khối 2, làn 1 | 34 | 21 | B CH1 |
| Khối 2, làn 2 | 35 | 22 | B CH2 |
| Khối 2, làn 3 | 36 / VP | 16 | B CH3 |
| Khối 2, làn 4 | 39 / VN | 17 | B CH4 |

Firmware mặc định cảm biến active LOW, MOSFET active HIGH. Nguồn cảm biến 3.3V,
mỗi OUT kéo lên 3.3V bằng 10k; GPIO34/35/36/39 không có kéo lên nội.
MOSFET nhận tín hiệu 3.3V đã phải thử LED trước; S/IN kéo xuống GND 10k.
Cuộn solenoid dùng nguồn riêng đúng điện áp định mức, diode vạch về cuộn +.
Thứ tự giắc MOSFET phải theo nhãn board, không suy từ màu dây. Không cấp 12/24V vào GPIO.

## 5. Chạy với phần cứng và chỉnh thời gian

- Làm trống băng và vùng giữa camera, khối 1, khối 2 trước mỗi phiên điều khiển.
- Chọn đúng COM, baud 115200; bỏ “Chỉ xem AI”.
- Bấm BẮT ĐẦU, chờ dòng **ESP32: SẴN SÀNG · có thể cấp hạt** rồi mới cấp hạt.
- Thử từng làn và từng nhóm trước khi cấp nhiều hạt.
- Tab Cấu hình có 8 hàng **Chờ / Đánh / Nghỉ**. Chỉnh khi đã dừng, lưu rồi bắt đầu lại.
  Chờ tính từ lúc cảm biến tại đúng khối thấy hạt, không phải từ lúc camera thấy hạt.
  Đánh sớm → tăng Chờ; đánh trễ → giảm Chờ. Mặc định 100 / 80 / 300 ms chỉ để thử.
  Chọn Đánh/Nghỉ theo giới hạn xung và chu kỳ làm việc của cuộn.

Laptop gửi quyết định cho **mọi hạt**, kể cả hạt chín. ESP32 ghép FIFO với cảm biến
khối 1 theo từng làn; hạt xanh/vàng bị tách ở khối 1 sẽ không vào danh sách khối 2.
Hạt còn lại được ghép với cảm biến khối 2, loại nâu/đen/chưa chắc mới kích solenoid.
Firmware có giới hạn hàng đợi, thời gian chờ hạt, kiểm tra xung chồng nhau và heartbeat.
Nếu không khớp/thất lạc hạt/hết thời gian thì tắt tất cả solenoid và hủy hàng đợi.
App dừng phiên; không tự nối lại hàng đợi cũ sau rút USB/reset ESP32.

Thời gian tối đa chờ hạt trong `sorter_core.h`: camera→khối1 8 giây, khối1→khối2 15 giây.
Nếu băng chậm/khoảng cách dài cần chỉnh hai hằng số rồi nạp lại. Khi mất ánh xạ,
dừng cấp hạt, làm trống băng và khởi động phiên mới.

**NGẮT SOLENOID chỉ tắt cuộn, không cắt nguồn động cơ.** Động cơ 24V đang cấp trực tiếp,
phải dừng bằng công tắc riêng. Nút phần mềm không thay cho công tắc dừng nguồn công suất.
Firmware không có phản hồi xác nhận solenoid đã đánh trúng. Nếu đánh hụt hạt xanh/vàng,
thứ tự ở khối 2 có thể lệch; cần hiệu chỉnh cơ khí và thử giãn cách trước.

## 6. Lưu trữ và quản lý

- SQLite: `data/coffee_sorter.sqlite3`, tạo khi mở app, không cần server hay Internet.
- Mỗi hạt qua vạch camera lưu thời gian, ID, làn, màu, nhóm, xác suất và trạng thái lệnh.
  Với classifier 3 nhóm, ô màu chỉ là green / red / brown ghi thay cho nhóm (xem mục 2).
- Lịch sử: tìm theo tên/ngày, xem tổng ba nhóm và từng làn, xuất CSV UTF-8 cho Excel.
- “Hạt loại” gồm nâu/đen + chưa chắc; cột “Chưa chắc” là phần nằm trong hạt loại,
  không cộng thêm lần nữa vào tổng. Các phiên xem AI ghi rõ PREVIEW, không giả là máy đã tách.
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
