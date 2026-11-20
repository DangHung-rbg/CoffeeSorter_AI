// =====================================================================================
// CoffeeSorter_ESP32_3Lan.ino - FIRMWARE CHAY THAT cho may phan loai 2 KHOI x 3 LAN.
// Board: ESP32 classic / WROOM-32 (Arduino IDE: "ESP32 Dev Module"). KHONG dung cho S3/WROVER.
// Can goi board "esp32 by Espressif Systems" ban 3.x (da bien dich voi 3.3.10).
// Giu file sorter_core3.h trong cung thu muc. Serial 115200 baud.
// Giao thuc COFFEE3 voi app tren laptop: bang thoi gian 6 hang (3 lan x 2 khoi).
// May chi co 3 lan; ban firmware 4 lan cu da bo khoi du an ngay 23/10/2026 (con trong lich su git).
//
// MAY LAM GI
//   Camera + AI tren laptop gui cho moi hat: lan (1..3) va nhom
//       U = chua chin (xanh den vang),  R = chin (do tuoi den do sam),  D = hat khong dat,  X = chua chac.
//   Hat khong dat (D, tu 29/10/2026): moi thu khong chin va khong chua chin: qua nau, den / kho, hu (sau, dap,
//   thoi) va vat la khong phai qua ca phe. Hat AI chua chac (X) cung tinh la khong dat.
//   Moi lan co cam bien + solenoid rieng o tung khoi; 3 lan chay doc lap voi nhau.
//   Thoi gian Cho / Danh / Nghi cua tung solenoid do app gui xuong moi lan bam BAT DAU.
//
// KE HOACH PHAN LOAI: hang so SORT_PLAN o muc 2 ben duoi. Doi ke hoach = doi MOT ky tu, nap lai.
//   SORT_PLAN = 'T' (may HAI NGA: "khoi 2 danh het", dung tu 09/10 toi 23/10/2026):
//       KHOI 1 danh hat XANH (U).   KHOI 2 danh TAT CA nhung gi con lai.   CUOI BANG = khong co gi.
//       Hat nao                                    Roi o dau
//       U  xanh / chua chin                        khoi 1
//       R  chin                                    khoi 2
//       D  hat khong dat                           khoi 2
//       X  AI chua chac                            khoi 2
//       hat AI khong gui lenh (AI sot)             khoi 2
//       U ma khoi 1 bo phat hoac danh hut          khoi 2
//       hat ma khoi 2 bo phat vi solenoid con ban  cuoi bang (khoi 2 da sot hat nay)
//       lenh het han (hat khong toi cam bien)      khong danh gi
//     Khoi 2 danh MOI LAN cam bien cua no thay vat, co lenh AI hay khong. Lenh AI o khoi 2 chi con dung
//     de bao cho app biet hat nao da duoc danh (dong EVENT).
//     Dat thung: khoi 1 = thung hat XANH, khoi 2 = thung hat CHIN (= moi hat KHONG xanh). Chi HAI thung.
//     Cuoi bang binh thuong TRONG. Thay hat o cuoi bang = khoi 2 da bo phat hoac danh hut hat do.
//     CANH BAO: khi phien dang chay, BAT CU THU GI di qua cam bien khoi 2 deu bi solenoid danh, KE CA
//     BAN TAY. Khong dua tay / vat la vao vung cam bien va solenoid khi phien dang chay: bam DUNG truoc.
//   SORT_PLAN = 'R' (ban sua ngay 29/10/2026, CHUA TUNG NAP vao bo; chu may da doi y ngay 30/10/2026):
//       KHOI 1 danh hat XANH (U).   KHOI 2 danh hat CHIN (R).   CUOI BANG = hat KHONG DAT (D + chua chac X).
//       Hat nao                                    Roi o dau
//       U  xanh / chua chin                        khoi 1
//       R  chin                                    khoi 2
//       D  hat khong dat                           cuoi bang (khong khoi nao danh)
//       X  AI chua chac                            cuoi bang (khong khoi nao danh)
//       hat AI khong gui lenh (AI sot)             cuoi bang (khong khoi nao danh)
//       U ma khoi 1 bo phat vi solenoid con ban    cuoi bang (khoi 2 KHONG danh no nhu hat chin)
//       R ma khoi 2 bo phat vi solenoid con ban    cuoi bang (mat mot hat chin sang phia hat khong dat)
//       lenh het han (hat khong toi cam bien)      khong danh gi
//     Khoi 2 CHI danh khi AI da gui lenh R cho hat do. Khong co lenh R = khong danh.
//     Dat thung: khoi 1 = thung hat XANH, khoi 2 = thung hat CHIN, cuoi bang = thung hat KHONG DAT.
//   SORT_PLAN = 'D' (MAC DINH, chay tren may tu 23/10/2026; chu may chot ngay 30/10/2026: "chay toi cuoi bang
//   la hat chin, khoi 1 la chua chin, khoi 2 la khong dat"):
//       KHOI 1 danh hat XANH (U).   KHOI 2 danh hat KHONG DAT (D) va CHUA CHAC (X).   CUOI BANG = hat chin.
//       U -> khoi 1;   D, X -> khoi 2;   R -> cuoi bang (khong bao gio bi danh);
//       hat AI khong gui lenh (AI sot) va U ma khoi 1 bo phat -> khoi 2 danh (de khong lan vao hat chin);
//       D / X ma khoi 2 bo phat vi solenoid con ban -> cuoi bang (lan vao hat chin).
//     Dat thung: khoi 1 = thung hat XANH, khoi 2 = thung hat KHONG DAT, cuoi bang = thung hat CHIN.
//   Ca ba ke hoach: firmware khong biet solenoid co danh TRUNG hat hay khong. Hat bi danh hut di
//   tiep nhu mot hat khong co lenh. Ke hoach 'T': khoi 2 danh no nhu moi hat khac. Ke hoach 'R' va 'D':
//   neu dung luc do co lenh cua hat khac dang cho o khoi 2 cua lan ay thi no co the lay nham lenh do
//   (xem muc BAT BUOC ben duoi: dat MIN / MAX).
//   Ke hoach 'R': hat XANH bi khoi 1 danh hut ma co hat CHIN di sau no gan hon
//   (thoi gian di khoi 1 -> khoi 2) - SECOND_MIN_AGE_MS thi van bi khoi 2 danh vao thung hat chin,
//   KE CA KHI DA DAT MIN / MAX. Cach chan: chinh hang 1-3 trong app cho khoi 1 danh TRUNG (tha 50
//   hat xanh, khong hat nao duoc toi khoi 2) va tha hat thua.
//   Ke hoach dang chay duoc in ra o: dong <INFO:3LAN:...> luc khoi dong, dong <INFO:3LAN:...> ngay
//   sau MOI lan app ARM (dau moi phien, ke ca khi bo khong reset), va lenh S.
//   Ten ke hoach trong cac dong do: 'T' = KHOI2_DANH_TAT_CA, 'R' = KHOI2_DANH_CHIN, 'D' = KHOI2_DANH_LOAI.
//   App doc dong do: neu bo KHONG chay ke hoach 'D' thi tieu de trong app doi thanh canh bao mau do.
//
// NOI DAY (lay nguyen tu Test_6_CamBien_6_Solenoid.ino, da chay tren may that)
//   Kenh   Vi tri          OUT cam bien    S/IN MOSFET    Hang trong bang cua app
//    1     Khoi 1 lan 1    GPIO27          GPIO26         1
//    2     Khoi 1 lan 2    GPIO32          GPIO18         2
//    3     Khoi 1 lan 3    GPIO33          GPIO19         3
//    4     Khoi 2 lan 1    GPIO34          GPIO21         4
//    5     Khoi 2 lan 2    GPIO35          GPIO22         5
//    6     Khoi 2 lan 3    GPIO36 (VP)     GPIO16         6
//   May chi co 3 lan. Lenh ITEM cho lan ngoai 1..3 bi tu choi (<FAULT:ITEM_REJECTED>, tat het,
//   dung phien). Trong app nen VE DUNG 3 VUNG LAN truoc khi chay (chua ve thi app chia anh thanh
//   3 cot deu nhau).
//   Cam bien: CO HAT = LOW. OUT cua cam bien phai tuong thich 3V3 va KHONG duoc tha noi: neu OUT
//   la open-collector thi PHAI CO pull-up ngoai 10k len 3V3 (GPIO34/35/36 khong co pull-up noi).
//   Kiem tra: bang trong, go S -> ca 6 RAW phai la 1.
//   MOSFET: HIGH = solenoid co dien. Moi S/IN PHAI CO pull-down 10k xuong GND: luc ESP32 dang
//   reset hoac dang nap, 6 chan nay tha noi va chi dien tro do giu solenoid tat.
//   Kiem tra: bat nguon solenoid, giu nut EN 10 giay -> khong solenoid nao duoc nhuc nhich.
//   Diode song song moi cuon.
//
// BAT BUOC TRUOC KHI PHAN LOAI HAT THAT: DO THOI GIAN HAT DI, roi dat 4 hang so MIN / MAX o muc 4.
//   Khi MIN con 0 va MAX con 8000 / 15000 thi chi can MOT lenh thua (AI bao hat khong co that),
//   MOT hat AI sot, hay hai hat dinh nhau la moi hat di sau TRONG LAN DO co the bi xu ly lech mot
//   hat (hat nay nhan quyet dinh cua hat kia) cho toi khi lan do trong 8 giay (khoi 1) / 15 giay
//   (khoi 2). Firmware khong tu biet duoc viec nay. Cho toi luc da dat MIN / MAX: tha hat THUA
//   (trong mot lan, hat sau chi vao khi hat truoc da qua khoi 2).
//   Voi ke hoach 'T', khoi 2 danh moi hat nen "lech mot hat" chi con tac hai o KHOI 1: mot hat KHONG
//   xanh bi danh vao thung hat xanh, hoac mot hat xanh khong bi khoi 1 danh va roi vao thung hat chin
//   o khoi 2. Vi vay voi ke hoach 'T' chi can do va dat FIRST_MIN_AGE_MS / FIRST_MAX_AGE_MS (dong K1).
//   Voi ke hoach 'R', "lech mot hat" o khoi 2 nghia la mot hat KHONG chin bi danh vao thung hat
//   chin: day la loi nang nhat cua ke hoach do, nen viec dat MIN / MAX cang can lam truoc.
//   Cach do: chay mot phien trong app, tha thua vai chuc hat. Trong nhat ky cua app, firmware in
//       <INFO:HAT_DI:K1:min=..:max=..:n=..>   tu luc nhan ITEM toi cam bien khoi 1 (ms, n = so hat)
//       <INFO:HAT_DI:K2:min=..:max=..:n=..>   tu cam bien khoi 1 toi cam bien khoi 2
//   moi khi min / max thay doi. Lay dong CUOI CUNG cua K1 va K2: dat MIN = 70% min, MAX = 130% max,
//   nap lai. Doi vach camera, toc do bang hay may tinh chay AI thi phai do lai.
//   Khi FIRST_MIN_AGE_MS con = 0 (ke hoach 'R' va 'D': hoac SECOND_MIN_AGE_MS con = 0), sau moi lan ARM
//   firmware in them dong
//       <INFO:CANH_BAO:CHUA_DAT_MIN_MAX:...>
//   vao nhat ky cua app. Thay dong nay = may dang chay KHONG co bao ve noi tren.
//
// CAC HANG SO BAN CO THE MUON DOI (muc 1, 2, 3, 4 ngay ben duoi; sua roi nap lai)
//   SENSOR_PIN / MOSFET_PIN      chan cua 6 kenh
//   SENSOR_ACTIVE / MOSFET_ON    cuc tinh cam bien / module MOSFET
//   SORT_PLAN                    'D' = khoi 2 danh hat KHONG DAT + chua chac (mac dinh); 'R' = khoi 2 chi danh
//                                hat CHIN; 'T' = khoi 2 danh TAT CA
//   MISMATCH_POLICY              'A' = hat khong khop lenh AI thi chay tiep; 'B' = dung may
//   SENSOR_SILENT_LIMIT          (A) bay nhieu lenh lien tiep het han o mot cam bien -> loi (0 = tat)
//   SENSOR_STUCK_MS              cam bien bi che lien tuc lau hon the khi dang chay -> loi (0 = tat)
//   FIRST_MAX_AGE_MS             ITEM cho cam bien khoi 1 toi da bao lau (mac dinh 8000)
//   SECOND_MAX_AGE_MS            hat cho cam bien khoi 2 toi da bao lau (mac dinh 15000)
//   FIRST_MIN_AGE_MS             thoi gian NGAN NHAT tu luc nhan ITEM toi cam bien khoi 1 (0 = tat)
//   SECOND_MIN_AGE_MS            thoi gian NGAN NHAT tu cam bien khoi 1 toi cam bien khoi 2 (0 = tat)
//   DETECT_DEBOUNCE_MS / CLEAR_DEBOUNCE_MS   loc nhieu cam bien
//   NOTE_GAP_MS                  khoang cach it nhat giua hai dong <NOTE:...>
//   Thoi gian Cho / Danh / Nghi KHONG nam o day: chinh trong tab Cau hinh cua app.
//
// AN TOAN
//   Tat ca 6 solenoid ve OFF khi: app bam dung (<ESTOP>), mat nhip tim cua laptop qua
//   HEARTBEAT_MS, hoac co bat ky loi nao (<FAULT:...>). Chua ARM thi cam bien khong kich gi.
//   Che do danh ('P'): moi xung tu tat sau thoi gian Danh; khong xung nao dai qua PULSE_MAX_MS.
//   Che do cua chan ('G'): chu may chot 31/10/2026 ~09:30: CO DIEN = CHAN (loi duoi ra), MAT DIEN = CHO QUA.
//   Luc nghi khong co dien; cuon day chi co dien trong luc chan hat, va KHONG co chot PULSE_MAX_MS khi dang
//   chay phien (chu may: "dung tu ngat"). Dung phien / mat ket noi / loi: tat het = ca 6 mat dien (cho qua).
//
// THU TAY TREN SERIAL MONITOR (115200 baud, chon Newline) - chi khi app CHUA chay phien:
//   1..6 = danh thu kenh do 1 lan;  S = trang thai;  H = huong dan;  X hoac OFF = tat het.
//   Khi phien dang chay cac lenh nay KHONG duoc nhan (may bao BAD_COMMAND va tat het).
//   Khi app dang noi (vua gui dong nao do trong MANUAL_LOCK_MS) cac lenh nay cung bi bo qua.
// =====================================================================================
#include <Arduino.h>
#include <stdio.h>
#include <stdarg.h>
#include <string.h>
#include <ctype.h>
#if defined(ARDUINO_ARCH_ESP32)
#include "driver/gpio.h"
#endif
#include "sorter_core3.h"

// ====== 1. CHAN VA CUC TINH. Thu tu: kenh 1..6 = K1L1, K1L2, K1L3, K2L1, K2L2, K2L3 ======
const uint8_t SENSOR_PIN[CHANNELS] = {27, 32, 33, 34, 35, 36};
const uint8_t MOSFET_PIN[CHANNELS] = {26, 18, 19, 21, 22, 16};
// DOI O DAY neu logic cam bien/module cua ban nguoc lai.
const uint8_t SENSOR_ACTIVE = LOW;
const uint8_t MOSFET_ON = HIGH;
const uint8_t MOSFET_OFF = LOW;

// ====== 2. KE HOACH PHAN LOAI: KHOI 2 DANH HAT GI (bang day du o dau file) ======
// 'T' (may HAI NGA): khoi 1 danh hat XANH (U); khoi 2 danh TAT CA nhung gi di qua cam bien
//       cua no: hat chin, hat khong dat, hat chua chac, hat AI khong gui lenh, hat xanh lot qua khoi 1.
//       Khong co gi duoc phep chay toi cuoi bang. BAN TAY di qua cam bien khoi 2 cung bi danh.
// 'R': khoi 1 danh hat XANH (U); khoi 2 danh hat CHIN (R).
//       Hat khong dat (D), hat chua chac (X) va hat AI khong gui lenh KHONG bi danh: chay toi cuoi bang.
//       Khoi 2 chi danh khi AI da gui lenh R cho hat do.
// 'D' (MAC DINH): khoi 1 danh hat XANH (U); khoi 2 danh hat KHONG DAT (D) va hat chua chac (X).
//       Hat chin (R) khong bao gio bi danh: chay toi cuoi bang.
// Doi ke hoach thi phai DOI CHO THUNG HUNG o khoi 2 va o cuoi bang. App tren laptop gui lenh
// giong het nhau cho ca ba ke hoach; chu tren man hinh app viet theo ke hoach 'D'.
const char SORT_PLAN = 'D';

// ====== 2b. CACH SOLENOID LAM VIEC (chu may chot ngay 30/10/2026) ======
// 'G' (mac dinh): CUA CHAN. Solenoid giu trang thai: CHAN hat (loi duoi ra) hoac CHO QUA (loi thut vo);
//       chieu dien theo GATE_BLOCK_POWERED (31/10 ~09:30: CO DIEN = CHAN, MAT DIEN = CHO QUA). Cam bien thay hat thu n cua lan -> lay lenh thu n cua AI cho lan
//       do (hang doi nhu cu): hat can tach (khoi 1: xanh; khoi 2: khong dat, chua chac, hat la, xanh con sot)
//       -> CHAN va GIU chan cho cac hat can tach di lien sau; hat can cho qua (chin; o khoi 1 la moi hat khong
//       xanh) -> CHO QUA ngay. Doi trang thai sau 'Cho' cua app (dat 0 = ngay khi cam bien bao).
//       Trang thai NGHI = GATE_REST_PASS: dat ngay khi app bam BAT DAU (ARM). GATE_IDLE_MS = 0 (chu may 31/10 ~11:45:
//       "hat xanh qua la giu luon, nao co hat do qua roi thut lai"): da chan thi GIU CHAN toi khi co hat can cho qua. NGHI = CHO QUA = MAT DIEN, loi thut vo; chi co dien, duoi ra khi can chan.
//       Chua bam BAT DAU, dung phien, mat ket noi, loi: MAT DIEN ca 6 (thut vo). Cot Danh / Nghi khong dung.
//       Moi hat: EVENT WAIT + ACT (bi chan) hoac PASS (cho qua). Het phien in <INFO:DEM:Kx:thay=:chan=:qua=>.
// 'P': DANH MOT NHIP nhu truoc 30/10 (Cho -> Danh -> Nghi, co dien = danh).
#ifdef TEST_ACTUATION  // chi bo kiem tra tren may tinh dung: tests/test_firmware3.cpp chay lai che do 'P'
const char ACTUATION = TEST_ACTUATION;
#else
const char ACTUATION = 'G';
#endif
const uint32_t GATE_IDLE_MS = 0;     // che do 'G': bay nhieu ms khong co hat thi ve NGHI; 0 = giu toi hat ke tiep
const bool GATE_REST_PASS = true;    // che do 'G': NGHI = CHO QUA (false = chan)
const bool GATE_BLOCK_POWERED = true; // che do 'G': true = CO DIEN la CHAN, mat dien la cho qua (chu may 31/10 ~09:30);
                                      // false = lap dao: co dien la cho qua, mat dien la chan

// ====== 3. CHINH SACH KHI HAT VA LENH AI KHONG KHOP ======
// 'A' (mac dinh): may CHAY TIEP. Hat toi cam bien ma AI khong gui lenh (AI sot 1-5 hat / 100):
//       khoi 1 KHONG danh. Khoi 2: ke hoach 'T' danh (khoi 2 danh moi hat); ke hoach 'R' KHONG danh
//       (hat la chay toi cuoi bang cung hat khong dat); ke hoach 'D' danh nhu hat chua chac.
//       ITEM khong co hat toi thi het han va bi bo (co dong ghi chu), khong dung may.
//       Solenoid con ban thi bo phat do (co dong ghi chu), khong dung may. Hat bi bo phat chay
//       tiep: ke hoach 'T' hat xanh bi khoi 1 bo phat se bi khoi 2 danh, hat bi khoi 2 bo phat ra cuoi
//       bang; ke hoach 'R' no ra cuoi bang (phia hat khong dat) du la hat xanh hay hat chin.
//       LUU Y: khi phien dang chay KHONG dua tay / vat la qua cam bien. Ke hoach 'T': BAT CU THU GI di
//       qua cam bien khoi 2 deu bi danh, ke ca ban tay. Ke hoach 'R': vat di qua
//       cam bien khoi 2 lay lenh dang cho cu nhat cua lan do, neu la lenh hat chin thi solenoid danh.
//       Ke hoach 'D': bat cu thu gi di qua cam bien khoi 2 ma khong co lenh AI deu bi danh.
// 'B': gap cac truong hop tren thi <FAULT:...>, tat het, app dung phien.
//       (Ke hoach 'T' + 'B': vat di qua cam bien khoi 2 ma khong co lenh AI -> <FAULT:UNMATCHED_SENSOR2>.)
const char MISMATCH_POLICY = 'A';
// Chinh sach A KHONG bo qua cam bien hong. Hai gioi han duoi day van tat het va dung phien:
// SENSOR_SILENT_LIMIT: bay nhieu muc LIEN TIEP het han o cung mot cam bien ma cam bien do khong
//   thay hat nao -> <FAULT:SENSOR_SILENT_KxLy> (cam bien hong / lech / bi che, vung lan trong app
//   ve sai; voi khoi 2 con co the do cam bien khoi 1 bao gia). AI sot 1-5 hat / 100 khong tao ra
//   5 lan lien tiep. 0 = tat (khi do cam bien khoi 2 hong thi may khong bao gi: ke hoach 'T' moi hat
//   khong xanh cua lan do chay ra cuoi bang, ke hoach 'R' moi hat chin cua lan do chay ra cuoi bang,
//   ke hoach 'D' moi hat khong dat cua lan do lan vao hat chin).
// SENSOR_STUCK_MS: khi phien dang chay, mot cam bien bao CO HAT lien tuc lau hon the (hat ket,
//   cam bien bi che, day long) -> <FAULT:SENSOR_STUCK_KxLy>. Hat di qua chi che vai chuc ms. 0 = tat.
// 30/10/2026: chu may yeu cau "bo cai tu dung di" (khoi 1 danh truot, cam bien khoi 1 bao gia lam may dung giua
//   phien) -> 0 = TAT. Muc het han van duoc bo qua va ghi <NOTE:EXPIRED:...>, may chay tiep. Doi lai 5 de bat lai.
const uint8_t SENSOR_SILENT_LIMIT = 0;
const uint32_t SENSOR_STUCK_MS = 3000;

// ====== 4. THOI GIAN (ms) ======
// Mot muc trong hang doi chi duoc ghep voi hat khi tuoi cua no nam giua MIN va MAX.
// MAX: qua bay nhieu ms ma hat khong toi cam bien thi bo muc do.
// 30/10/2026: dat theo dong <INFO:HAT_DI:...> cua cac phien that 305-343 (chu may dong y "co"):
//   khoi 1 thuong 1,4-2,2 s; khoi 1 -> khoi 2 thuong 1,9-2,7 s (cac so 9 ms, 66 ms, 10-15 s la ghep nham).
#ifndef TEST_OLD_AGES  // tests/test_firmware3.cpp chay lai cac kich ban viet voi gioi han cu (MIN = 0, MAX 8000 / 15000)
const uint32_t FIRST_MAX_AGE_MS = 4500;    // tu luc nhan ITEM toi cam bien khoi 1 (truoc 30/10: 8000)
const uint32_t SECOND_MAX_AGE_MS = 5000;   // tu cam bien khoi 1 toi cam bien khoi 2 (truoc 30/10: 15000)
// MIN: 0 = TAT. Khi da do duoc thoi gian hat di (dong <INFO:HAT_DI:...>), dat MIN = 70% thoi gian
// ngan nhat va MAX = 130% thoi gian dai nhat. Luc do hat bi AI sot hau nhu khong con "lay nham"
// ITEM cua hat phia sau no, va lenh thua het han truoc khi hat ke tiep toi.
// Ke hoach 'T': chi FIRST_MIN / FIRST_MAX quyet dinh hat roi vao thung nao (khoi 1 danh dung hat xanh);
// SECOND_MIN / SECOND_MAX chi con de dong EVENT mang dung so hat va de bat loi cam bien khoi 2 im lang.
const uint32_t FIRST_MIN_AGE_MS = 900;     // tu luc nhan ITEM toi cam bien khoi 1 (~70% cua 1,35 s)
const uint32_t SECOND_MIN_AGE_MS = 1300;   // tu cam bien khoi 1 toi cam bien khoi 2 (~70% cua 1,9 s)
#else
const uint32_t FIRST_MAX_AGE_MS = 8000, SECOND_MAX_AGE_MS = 15000, FIRST_MIN_AGE_MS = 0, SECOND_MIN_AGE_MS = 0;
#endif
const uint32_t DETECT_DEBOUNCE_MS = 3;     // cam bien phai bao CO HAT lien tuc bay nhieu ms
const uint32_t CLEAR_DEBOUNCE_MS = 30;     // cam bien phai TRONG lien tuc bay nhieu ms moi tinh hat moi
const uint32_t SENSOR_REFIRE_MS = 150;     // che do 'G': cam bien bao lai trong bay nhieu ms (tu lan bao truoc) thi bo qua:
                                           // hat dap vao loi roi bat lai, khong phai hat moi (31/10: hat "ma" sau 40-130 ms)
const uint32_t NOTE_GAP_MS = 250;          // toi da 1 dong <NOTE:...> moi 250 ms
const uint32_t HEARTBEAT_MS = 1200;        // khong nen doi: app gui <PING> moi 200 ms
const uint32_t BOOT_SETTLE_MS = 1000;      // sau khi cap dien bay nhieu ms moi cho ARM. KHONG TANG:
                                           // app chi thu ARM 3 lan trong khoang 1,2 giay sau khi mo cong
const uint32_t MANUAL_LOCK_MS = 2000;      // sau moi dong cua app ('<...>'), bo qua lenh thu tay bay nhieu ms
const uint32_t PULSE_MAX_MS = 3000;        // thoi gian Danh lon nhat app duoc phep gui
const uint32_t PULSE_GUARD_MS = 100;       // chot thu hai: cuon nao co dien qua MAX + GUARD -> loi, tat het

static_assert(SORT_PLAN == 'T' || SORT_PLAN == 'R' || SORT_PLAN == 'D', "SORT_PLAN chi nhan 'T', 'R' hoac 'D'");
static_assert(ACTUATION == 'G' || ACTUATION == 'P', "ACTUATION chi nhan 'G' (cua chan) hoac 'P' (danh mot nhip)");
static_assert(MISMATCH_POLICY == 'A' || MISMATCH_POLICY == 'B', "MISMATCH_POLICY chi nhan 'A' hoac 'B'");
static_assert(FIRST_MIN_AGE_MS < FIRST_MAX_AGE_MS, "FIRST_MIN_AGE_MS phai nho hon FIRST_MAX_AGE_MS");
static_assert(SECOND_MIN_AGE_MS < SECOND_MAX_AGE_MS, "SECOND_MIN_AGE_MS phai nho hon SECOND_MAX_AGE_MS");
static_assert(SENSOR_STUCK_MS == 0 || SENSOR_STUCK_MS >= 500, "SENSOR_STUCK_MS: 0 (tat) hoac tu 500 ms tro len");

// Ke hoach dang chay, in ra o dong <INFO:3LAN:...> (luc khoi dong va sau moi lan ARM), lenh S va lenh H.
// Ten ke hoach: 'T' = KHOI2_DANH_TAT_CA, 'R' = KHOI2_DANH_CHIN, 'D' = KHOI2_DANH_LOAI.
const char* const BLOCK2_HITS = SORT_PLAN == 'T' ? "TAT_CA" : SORT_PLAN == 'R' ? "CHIN" : "LOAI";
const char* const BLOCK2_HELP = SORT_PLAN == 'T' ? "MOI THU" : SORT_PLAN == 'R' ? "hat CHIN" : "hat KHONG DAT";
const char* const PLAN_LINE = SORT_PLAN == 'T'
  ? "KE HOACH T: khoi 1 danh hat XANH | khoi 2 danh TAT CA (KHOI2_DANH_TAT_CA) | cuoi bang TRONG"
  : SORT_PLAN == 'R'
  ? "KE HOACH R: khoi 1 danh hat XANH | khoi 2 danh hat CHIN | cuoi bang: hat KHONG DAT"
  : "KE HOACH D: khoi 1 danh hat XANH | khoi 2 danh hat KHONG DAT + chua chac | cuoi bang: hat CHIN";
// In sau moi lan ARM khi chua dat MIN (xem "BAT BUOC TRUOC KHI PHAN LOAI HAT THAT" o dau file).
// Ke hoach 'T': khoi 2 danh moi hat, nen chi MIN cua doan toi khoi 1 moi anh huong toi cho hat roi.
const bool MIN_AGE_NOT_SET = FIRST_MIN_AGE_MS == 0 || (SORT_PLAN != 'T' && SECOND_MIN_AGE_MS == 0);
const char* const MIN_AGE_WARNING = SORT_PLAN == 'T'
  ? "<INFO:CANH_BAO:CHUA_DAT_MIN_MAX:khoi 1 co the danh nham hat khong xanh hoac bo sot hat xanh>"
  : SORT_PLAN == 'R'
  ? "<INFO:CANH_BAO:CHUA_DAT_MIN_MAX:hat KHONG chin co the bi danh vao thung hat chin>"
  : "<INFO:CANH_BAO:CHUA_DAT_MIN_MAX:hat khong dat co the lot vao thung hat chin o cuoi bang>";

// ====== Trang thai ======
SorterCore3 sorter;
uint32_t sessionToken = 0, lastHost = 0, bootTime = 0;
bool hostSeen = false;       // da tung nhan dong bat dau bang '<' (app dang noi vao cong nay)
uint32_t lastHostLine = 0;   // luc nhan dong '<...>' gan nhat
struct SensorState {
  bool candidate = false, stable = false, any = false;
  uint32_t since = 0, detections = 0;
  uint32_t lastDetect = 0, refires = 0;  // che do 'G': luc tinh hat gan nhat; so lan bao lai bi bo qua
};
SensorState sensors[CHANNELS];
bool outputOn[CHANNELS] = {};         // muc dang ghi ra tung chan MOSFET
uint32_t outputSince[CHANNELS] = {};  // luc chan do duoc bat (cho chot thu hai)
uint32_t outputPulses[CHANNELS] = {}; // dem so lan kich (lenh S)

// Hang doi gui Serial khong chan loop: viec in khong duoc lam keo dai xung solenoid.
const uint8_t TX_LINES = 32, TX_WIDTH = 96;
char tx[TX_LINES][TX_WIDTH];
uint8_t txHead = 0, txCount = 0, txPos = 0;
bool txOverflow = false;
char rx[128];
uint8_t rxLen = 0;
bool rxDiscard = false;      // sau RX_OVERFLOW: bo het phan con lai cua dong qua dai
// Thoi gian hat di da bao cho app trong phien nay ([0] = ITEM -> khoi 1, [1] = khoi 1 -> khoi 2).
bool ageSent[2] = {};
uint32_t ageSentMin[2] = {}, ageSentMax[2] = {};
bool countsPending = false;  // phien vua ARM chua in so dem <INFO:DEM:...>

void queueLine(const char* format, ...) __attribute__((format(printf, 1, 2)));
void queueLine(const char* format, ...) {
  if (txCount == TX_LINES) { txOverflow = true; return; }
  char* row = tx[(txHead + txCount) % TX_LINES];
  va_list args;
  va_start(args, format);
  vsnprintf(row, TX_WIDTH - 1, format, args);  // chua 1 cho cho '\n'; dong dai qua thi bi cat
  va_end(args);
  size_t len = strlen(row);
  row[len] = '\n';
  row[len + 1] = '\0';
  ++txCount;
}

void drainTx() {
  if (!txCount) return;
  size_t remaining = strlen(tx[txHead]) - txPos;
  int available = Serial.availableForWrite();
  if (available <= 0) return;
  size_t n = remaining;
  if (n > size_t(available)) n = size_t(available);
  if (n > 64) n = 64;
  txPos += Serial.write(reinterpret_cast<const uint8_t*>(tx[txHead] + txPos), n);
  if (txPos == strlen(tx[txHead])) { txHead = (txHead + 1) % TX_LINES; --txCount; txPos = 0; }
}

// Ghi muc OFF vao chot ngo ra TRUOC khi chan thanh OUTPUT. Voi core ESP32 3.x, digitalWrite()
// goi truoc pinMode() bi bo qua, nen tren ESP32 goi thang gpio_set_level() cua ESP-IDF.
void latchOff(uint8_t pin) {
#if defined(ARDUINO_ARCH_ESP32)
  gpio_set_level(gpio_num_t(pin), MOSFET_OFF);
#else
  digitalWrite(pin, MOSFET_OFF);
#endif
}

// Duong DUY NHAT bat/tat solenoid khi dang chay. ch = 0..5.
void setOutput(uint8_t ch, bool on) {
  if (ch >= CHANNELS) return;
  digitalWrite(MOSFET_PIN[ch], on ? MOSFET_ON : MOSFET_OFF);
  if (on && !outputOn[ch]) { outputSince[ch] = millis(); ++outputPulses[ch]; }
  outputOn[ch] = on;
}

void reportEvent(uint32_t seq, uint8_t stage, const char* action) {
  queueLine("<EVENT:%lu:%lu:%u:%s>", (unsigned long)sessionToken, (unsigned long)seq, unsigned(stage), action);
}
// So dem tung kenh cua phien vua chay (sorter.seen / blocked / passed). In MOT lan: TRUOC <ESTOP_ACK> (app dung phien
// binh thuong va con doc cong) hoac NGAY SAU <FAULT:...> (dong loi phai di truoc).
void printCounts() {
  if (!countsPending) return;
  countsPending = false;
  // Mot dong moi khoi, so cua lan 1,2,3 cach nhau dau phay: <INFO:DEM:K1:thay=5,3,0:chan=2,1,0:qua=3,2,0>
  for (uint8_t k = 0; k < 2; ++k) {
    const uint8_t a = uint8_t(k * LANES);
    queueLine("<INFO:DEM:K%u:thay=%lu,%lu,%lu:chan=%lu,%lu,%lu:qua=%lu,%lu,%lu>", unsigned(k + 1),
      (unsigned long)sorter.seen[a], (unsigned long)sorter.seen[a + 1], (unsigned long)sorter.seen[a + 2],
      (unsigned long)sorter.blocked[a], (unsigned long)sorter.blocked[a + 1], (unsigned long)sorter.blocked[a + 2],
      (unsigned long)sorter.passed[a], (unsigned long)sorter.passed[a + 1], (unsigned long)sorter.passed[a + 2]);
  }
}
void reportFault(const char* reason) { queueLine("<FAULT:%s>", reason); printCounts(); }  // loi: dong FAULT di truoc
const char* const NOTE_NAME[NOTE_KINDS] = {"NOITEM", "EARLY", "BUSY", "EXPIRED"};
void reportNote(uint8_t kind, uint8_t stage, uint8_t lane, uint16_t count) {
  queueLine("<NOTE:%s:%u:%u:%u>", kind < NOTE_KINDS ? NOTE_NAME[kind] : "?", unsigned(stage), unsigned(lane), unsigned(count));
}

// ====== THU TAY (chi khi CHUA ARM) ======
void printHelp() {
  if (txCount + 8 > TX_LINES) return;
  queueLine("CoffeeSorter 3 LAN (2 khoi x 3 lan) | che do %c | 115200 baud, chon Newline", MISMATCH_POLICY);
  queueLine("THU TAY, chi khi app CHUA chay phien: 1..6 danh thu kenh do 1 lan; S trang thai; H; X tat het");
  queueLine("Kenh 1,2,3 = khoi 1 (danh hat XANH); kenh 4,5,6 = khoi 2 lan 1,2,3 (danh %s)", BLOCK2_HELP);
  queueLine("Khoi1: CB27/32/33 -> SOL26/18/19; Khoi2: CB34/35/36 -> SOL21/22/16.");
  queueLine("Lenh S: RAW 0 = CO VAT, 1 = TRONG (cam bien active LOW); xN = so lan da thay / da danh.");
  queueLine("Danh thu dung cot Danh app gui gan nhat (chua gui: 80 ms); lenh 1..6 khong ap dung Cho.");
  if (ACTUATION == 'G' && GATE_BLOCK_POWERED) queueLine("CUA CHAN: nghi = mat dien, thut vo; chan hat = co dien, duoi ra; lenh 1..6 = duoi Danh ms");
  if (ACTUATION == 'G' && !GATE_BLOCK_POWERED) queueLine("CUA CHAN: chan hat = mat dien, duoi; cho qua = co dien, thut vo; 1..6 = thut vo Danh ms");
}

void printStatus() {
  if (txCount + 10 > TX_LINES) return;
  static const char* const PHASE[3] = {"IDLE", "PULSE", "REST"};
  queueLine("3 LAN | che do %c | chua ARM | moi dong: cam bien | solenoid | Cho/Danh/Nghi", MISMATCH_POLICY);
  queueLine("%s", PLAN_LINE);
  for (uint8_t ch = 0; ch < CHANNELS; ++ch) {
    const uint8_t phase = sorter.channels[ch].phase;
    const Timing& t = sorter.timing[ch];
    queueLine("%u K%uL%u: CB GPIO%u RAW=%d %s x%lu | SOL GPIO%u %s x%lu | %lu/%lu/%lu ms",
      unsigned(ch + 1), unsigned(ch / LANES + 1), unsigned(ch % LANES + 1),
      unsigned(SENSOR_PIN[ch]), digitalRead(SENSOR_PIN[ch]), sensors[ch].stable ? "CO" : "KHONG",
      (unsigned long)sensors[ch].detections,
      unsigned(MOSFET_PIN[ch]), phase < 3 ? PHASE[phase] : "?", (unsigned long)outputPulses[ch],
      (unsigned long)t.wait, (unsigned long)t.pulse, (unsigned long)t.rest);
  }
  for (uint8_t k = 0; k < 2; ++k) {
    const uint8_t a = uint8_t(k * LANES);
    queueLine("Dem phien cuoi khoi %u (thay/chan/qua): L1 %lu/%lu/%lu  L2 %lu/%lu/%lu  L3 %lu/%lu/%lu", unsigned(k + 1),
      (unsigned long)sorter.seen[a], (unsigned long)sorter.blocked[a], (unsigned long)sorter.passed[a],
      (unsigned long)sorter.seen[a + 1], (unsigned long)sorter.blocked[a + 1], (unsigned long)sorter.passed[a + 1],
      (unsigned long)sorter.seen[a + 2], (unsigned long)sorter.blocked[a + 2], (unsigned long)sorter.passed[a + 2]);
  }
}

// Dong KHONG bat dau bang '<' = nguoi go tren Serial Monitor. Chi goi khi CHUA ARM.
// Khong lenh nao o day ARM duoc may; lenh 1..6 chi tao DUNG MOT xung, tu tat trong tick().
void manualCommand(const char* s, uint32_t now) {
  while (*s == ' ') ++s;
  size_t len = strlen(s);
  while (len && s[len - 1] == ' ') --len;
  if (len == 0) return;
  const char c = (len == 1) ? char(toupper((unsigned char)s[0])) : char(0);
  const bool off = len == 3 && toupper((unsigned char)s[0]) == 'O' && toupper((unsigned char)s[1]) == 'F' &&
                   toupper((unsigned char)s[2]) == 'F';
  if (c >= '1' && c < char('1' + CHANNELS)) {
    const uint8_t ch = uint8_t(c - '1');
    if (sorter.manual(ch, now)) {
      queueLine("SOL%u ON | GPIO%u | %lu ms", unsigned(ch + 1), unsigned(MOSFET_PIN[ch]), (unsigned long)sorter.timing[ch].pulse);
    } else {
      queueLine("SOL%u BUSY: bo qua lan nay (dang danh/nghi)", unsigned(ch + 1));
    }
  } else if (c == 'S') {
    printStatus();
  } else if (c == 'H') {
    printHelp();
  } else if (c == 'X' || off) {
    sorter.stop();
    queueLine("TAT: da tat 6 solenoid.");
  } else {
    queueLine("Lenh sai. Khi app chua chay phien: 1..6 / S / H / X.");
  }
}

// ====== GIAO THUC COFFEE3 ======
void processCommand(const char* s, uint32_t now) {
  if (s[0] == '<') { hostSeen = true; lastHostLine = now; }
  if (strcmp(s, "<PING>") == 0) { lastHost = now; queueLine("<PONG>"); return; }
  if (strcmp(s, "<HELLO:3>") == 0) { queueLine("<READY:COFFEE3>"); return; }
  if (strcmp(s, "<ESTOP>") == 0) { printCounts(); sorter.stop(); queueLine("<ESTOP_ACK>"); return; }
  if (s[0] != '<') {
    // Lenh thu tay. Dang ARM thi KHONG nhan: xu ly nhu moi lenh sai khac (tat het, bao loi).
    if (sorter.armed) { sorter.trip("BAD_COMMAND"); return; }
    // App dang noi (no gui HELLO / PING it nhat moi 0,2 giay): khong nhan lenh thu tay, de mot dong
    // rac ngay sau khi phien bi loi khong kich duoc solenoid.
    if (hostSeen && !SorterCore3::elapsed(now, lastHostLine, MANUAL_LOCK_MS)) {
      queueLine("App dang ket noi: bo qua lenh thu tay.");
      return;
    }
    manualCommand(s, now);
    return;
  }
  unsigned long a = 0, b = 0, c = 0, d = 0;
  char route = 0;
  int end = 0;
  if (sscanf(s, "<CFG:%lu:%lu:%lu:%lu>%n", &a, &b, &c, &d, &end) == 4 && end == int(strlen(s))) {
    if (sorter.armed || a < 1 || a > CHANNELS || b > 30000 || c < 1 || c > PULSE_MAX_MS || d > 30000) {
      sorter.trip("BAD_CONFIG");
      return;
    }
    // Chua ARM: tat xung thu tay (neu co) truoc khi doi thoi gian, de khong xung nao bi keo dai.
    sorter.stop();
    // Bang cua app co 6 hang: hang i = kenh i = khoi*3 + lan (dem tu 1), cung thu tu voi SENSOR_PIN.
    Timing& t = sorter.timing[a - 1];  // 0..5
    t.wait = uint32_t(b);
    t.pulse = uint32_t(c);
    t.rest = uint32_t(d);
    queueLine("<ACK_CFG:%lu>", a);
    return;
  }
  end = 0;
  if (sscanf(s, "<ARM:%lu>%n", &a, &end) == 1 && end == int(strlen(s)) && a && a <= UINT32_MAX) {
    bool newSession = false;
    if (sorter.armed) {
      if (a != sessionToken) { sorter.trip("SESSION_CONFLICT"); return; }
    } else {
      // Chi ARM khi da qua thoi gian on dinh va CA 6 cam bien deu trong.
      bool clear = SorterCore3::elapsed(now, bootTime, BOOT_SETTLE_MS);
      for (uint8_t ch = 0; ch < CHANNELS; ++ch) if (sensors[ch].stable || sensors[ch].candidate) clear = false;
      if (!clear) {
        // Noi ro ly do de nguoi dung doc duoc ngay trong nhat ky cua app:
        //   :BOOT  = ESP32 vua cap dien / vua reset, chua du BOOT_SETTLE_MS;
        //   :KxLy  = cam bien khoi x, lan y dang doc "co vat" (ke ca chi thoang qua).
        // Nhieu nhat 5 + 6 x 5 = 35 ky tu, vua voi why[48].
        char why[48];
        size_t n = 0;
        why[0] = '\0';
        if (!SorterCore3::elapsed(now, bootTime, BOOT_SETTLE_MS)) {
          n += size_t(snprintf(why + n, sizeof why - n, ":BOOT"));
        }
        for (uint8_t ch = 0; ch < CHANNELS && n + 6 < sizeof why; ++ch) {
          if (sensors[ch].stable || sensors[ch].candidate) {
            n += size_t(snprintf(why + n, sizeof why - n, ":K%uL%u", unsigned(ch / LANES + 1), unsigned(ch % LANES + 1)));
          }
        }
        queueLine("<NACK:NOT_CLEAR%s>", why);
        return;
      }
      sessionToken = uint32_t(a);
      sorter.arm();  // arm() tat het va xoa hang doi truoc khi nhan lenh
      ageSent[0] = ageSent[1] = false;
      countsPending = true;
      newSession = true;
    }
    lastHost = now;
    queueLine("<ARMED:%lu>", a);
    if (newSession) {
      // Dau moi phien noi lai ke hoach dang chay: dong <INFO:3LAN:...> luc khoi dong khong toi duoc app khi bo
      // khong reset luc app mo cong. App doc dong nay de biet chu tren man hinh co dung voi bo hay khong.
      // (Lenh ARM lap lai cua cung phien thi khong in lai.)
      queueLine("<INFO:3LAN:%c:KHOI2_DANH_%s>", MISMATCH_POLICY, BLOCK2_HITS);
      if (MIN_AGE_NOT_SET) queueLine("%s", MIN_AGE_WARNING);
    }
    return;
  }
  end = 0;
  if (sscanf(s, "<ITEM:%lu:%lu:%lu:%c>%n", &a, &b, &c, &route, &end) == 4 && end == int(strlen(s))) {
    // Lan hop le la 1..3.
    if (!sorter.armed || a != sessionToken || b > UINT32_MAX || c < 1 || c > LANES ||
        !sorter.accept(uint32_t(b), uint8_t(c), route, now)) {
      sorter.trip("ITEM_REJECTED");
      return;
    }
    lastHost = now;
    queueLine("<ACK_ITEM:%lu:%lu>", a, b);
    return;
  }
  sorter.trip("BAD_COMMAND");
}

void setup() {
  for (uint8_t ch = 0; ch < CHANNELS; ++ch) {
    // OFF truoc khi chan thanh OUTPUT, roi ghi OFF lan nua (nhu sketch test).
    latchOff(MOSFET_PIN[ch]);
    pinMode(MOSFET_PIN[ch], OUTPUT);
    digitalWrite(MOSFET_PIN[ch], MOSFET_OFF);
    // GPIO34/35/36 khong co pull-up noi; khong de OUT cam bien tha noi.
    pinMode(SENSOR_PIN[ch], INPUT);
  }
  Serial.begin(115200);
  bootTime = millis();
  lastHost = bootTime;
  sorter.strict = (MISMATCH_POLICY == 'B');
  sorter.block2HitsAll = (SORT_PLAN == 'T');
  sorter.block2HitsRipe = (SORT_PLAN == 'R');
  sorter.firstMaxAge = FIRST_MAX_AGE_MS;
  sorter.secondMaxAge = SECOND_MAX_AGE_MS;
  sorter.firstMinAge = FIRST_MIN_AGE_MS;
  sorter.secondMinAge = SECOND_MIN_AGE_MS;
  sorter.noteGap = NOTE_GAP_MS;
  sorter.silentLimit = SENSOR_SILENT_LIMIT;
  sorter.gate = (ACTUATION == 'G');
  sorter.gateIdle = GATE_IDLE_MS;
  sorter.gateRestPass = GATE_REST_PASS;
  sorter.gatePassPowered = !GATE_BLOCK_POWERED;
  sorter.output = setOutput;
  sorter.event = reportEvent;
  sorter.note = reportNote;
  sorter.fault = reportFault;
  sorter.stop();
  for (uint8_t ch = 0; ch < CHANNELS; ++ch) {
    sensors[ch].candidate = sensors[ch].stable = digitalRead(SENSOR_PIN[ch]) == SENSOR_ACTIVE;
    sensors[ch].since = bootTime;
  }
  queueLine("<READY:COFFEE3>");
  queueLine("<INFO:3LAN:%c:KHOI2_DANH_%s:go H de xem lenh thu tay>", MISMATCH_POLICY, BLOCK2_HITS);
}

void loop() {
  uint32_t now = millis();
  sorter.tick(now);  // tat xung het han TRUOC moi viec khac

  // Chot thu hai, doc lap voi sorter_core3.h: khong cuon nao duoc co dien qua PULSE_MAX_MS.
  // Phai doc lai dong ho: setOutput() (goi tu tick() o tren) ghi outputSince bang millis() MOI HON
  // `now`; so voi `now` cu thi phep tru khong dau thanh so rat lon va bao PULSE_LIMIT gia.
  const uint32_t guardNow = millis();
  for (uint8_t ch = 0; ch < CHANNELS; ++ch) {
    // Che do cua chan khi dang chay phien: co dien = CHAN, duoc phep keo dai (chu may: "dung tu ngat").
    if (sorter.gate && sorter.armed) continue;
    if (outputOn[ch] && SorterCore3::elapsed(guardNow, outputSince[ch], PULSE_MAX_MS + PULSE_GUARD_MS)) {
      for (uint8_t i = 0; i < CHANNELS; ++i) digitalWrite(MOSFET_PIN[i], MOSFET_OFF);
      sorter.trip("PULSE_LIMIT");
    }
  }
  if (sorter.armed && SorterCore3::elapsed(now, lastHost, HEARTBEAT_MS)) sorter.trip("HEARTBEAT_LOST");

  // Debounce khong chan loop: mot canh phat hien = mot hat.
  for (uint8_t ch = 0; ch < CHANNELS; ++ch) {
    SensorState& s = sensors[ch];
    bool active = digitalRead(SENSOR_PIN[ch]) == SENSOR_ACTIVE;
    if (active != s.candidate) { s.candidate = active; s.since = now; }
    if (s.candidate != s.stable &&
        SorterCore3::elapsed(now, s.since, s.candidate ? DETECT_DEBOUNCE_MS : CLEAR_DEBOUNCE_MS)) {
      s.stable = s.candidate;
      if (s.stable) {
        if (ACTUATION == 'G' && s.any && !SorterCore3::elapsed(now, s.lastDetect, SENSOR_REFIRE_MS)) {
          ++s.refires;  // bat lai ngay sau hat truoc: khong phai hat moi, khong doi trang thai cua
        } else {
          s.any = true;
          s.lastDetect = now;
          ++s.detections;
          sorter.sensor(ch, now);  // sensor() tu bo qua khi chua ARM
        }
      }
    }
    // Dang chay ma cam bien bao CO HAT lien tuc qua lau: hat ket / cam bien bi che / day long.
    if (SENSOR_STUCK_MS && sorter.armed && s.stable && s.candidate &&
        SorterCore3::elapsed(now, s.since, SENSOR_STUCK_MS)) {
      char why[24];
      snprintf(why, sizeof why, "SENSOR_STUCK_K%uL%u", unsigned(ch / LANES + 1), unsigned(ch % LANES + 1));
      sorter.trip(why);
    }
  }

  // Thoi gian hat di do duoc: moi khi mot hat khop lam min / max thay doi thi bao cho app (hien trong
  // nhat ky cua app), de dat FIRST_/SECOND_ MIN / MAX_AGE_MS. Khong in o lenh S vi mo Serial Monitor
  // thuong lam ESP32 reset. So dong nay khong bao gio nhieu hon so hat da khop.
  for (uint8_t k = 0; sorter.armed && k < 2; ++k) {
    if (!sorter.ageCount[k]) continue;
    if (ageSent[k] && sorter.ageMin[k] == ageSentMin[k] && sorter.ageMax[k] == ageSentMax[k]) continue;
    ageSent[k] = true;
    ageSentMin[k] = sorter.ageMin[k];
    ageSentMax[k] = sorter.ageMax[k];
    queueLine("<INFO:HAT_DI:K%u:min=%lu:max=%lu:n=%lu>", unsigned(k + 1), (unsigned long)sorter.ageMin[k],
      (unsigned long)sorter.ageMax[k], (unsigned long)sorter.ageCount[k]);
  }

  uint8_t budget = 128;
  while (budget-- && Serial.available()) {
    char c = char(Serial.read());
    if (c == '\r') continue;
    if (c == '\n') {
      rx[rxLen] = 0;
      if (rxLen && !rxDiscard) processCommand(rx, millis());
      rxLen = 0;
      rxDiscard = false;
    } else if (rxDiscard) {
      // phan con lai cua dong qua dai: bo, khong doc thanh lenh moi
    } else if (rxLen < sizeof(rx) - 1) {
      rx[rxLen++] = c;
    } else {
      rxLen = 0;
      rxDiscard = true;
      sorter.trip("RX_OVERFLOW");
    }
  }

  if (txOverflow) {
    const bool partial = txPos != 0;
    txHead = txCount = txPos = 0;
    txOverflow = false;
    if (partial) queueLine("%s", "");  // ket thuc dong dang gui do, de dong FAULT nam rieng mot dong
    sorter.trip("TX_OVERFLOW");
  }
  drainTx();
}
