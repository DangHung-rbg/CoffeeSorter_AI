// Kiem tra CA sketch CoffeeSorter_ESP32_3Lan.ino qua Arduino gia (tests/arduino/Arduino.h). CAN g++:
//   g++ -std=c++17 -Wall -Wextra -Itests/arduino "-DTEST_ACTUATION='P'" -DTEST_OLD_AGES -o test_firmware3 tests/test_firmware3.cpp && ./test_firmware3
// Cac kich ban o day viet cho CHE DO DANH ('P') va gioi han cu (MIN = 0, MAX 8000 / 15000): hai macro tren
// dat lai dung nhu vay. Ban nap tu 30/10/2026 (cua chan 'G', MIN 900 / 1300) co bai rieng: tests/test_firmware3_gate.cpp.
// Chay lan dau that su ngay 31/10/2026 (g++ 16.2 WinLibs); da sua 3 cho sai cua chinh bai kiem tra (dem FAULT,
// seq 64 bit tren may 32 bit, SENSOR_SILENT da tat) va dong huong dan bi cat o 96 ky tu.
#include <cassert>
#include <algorithm>
#include <cstdio>
#include <iostream>
#include <string>
#include <Arduino.h>

// Dong ho cua Arduino gia dung yen trong suot mot vong loop(); tren ESP32 that millis() van chay.
// millisStep > 0: moi lan SKETCH goi millis(), dong ho tu tien bay nhieu ms (dung o buoc 21).
uint32_t millisStep = 0;
inline uint32_t steppingMillis() { const uint32_t v = mockMillis; mockMillis += millisStep; return v; }
#define millis steppingMillis
#include "../firmware/CoffeeSorter_ESP32_3Lan/CoffeeSorter_ESP32_3Lan.ino"
#undef millis

void advance(unsigned ms) { while (ms--) { ++mockMillis; loop(); } }
void command(const std::string& s) { Serial.feed(s + "\n"); advance(5); }
// Cho ms mili giay ma van giu nhip tim nhu app (PING moi 200 ms).
void advanceAlive(unsigned ms) {
  while (ms--) {
    if (mockMillis % 200 == 0) Serial.feed("<PING>\n");
    ++mockMillis;
    loop();
  }
}
bool sent(const std::string& s) { return Serial.tx.find(s) != std::string::npos; }
int countSent(const std::string& s) {
  int n = 0;
  for (size_t at = Serial.tx.find(s); at != std::string::npos; at = Serial.tx.find(s, at + 1)) ++n;
  return n;
}
bool mosfetsOff() { for (uint8_t p : MOSFET_PIN) if (pins[p] != LOW) return false; return true; }
// Mot hat di qua cam bien cua kenh ch: che 4 ms roi trong 31 ms.
void fruit(uint8_t ch) { pins[SENSOR_PIN[ch]] = LOW; advance(4); pins[SENSOR_PIN[ch]] = HIGH; advance(31); }
std::string cfg(int row, int wait, int pulse, int rest) {
  char line[64];
  snprintf(line, sizeof line, "<CFG:%d:%d:%d:%d>", row, wait, pulse, rest);
  return line;
}

int main() {
  // 1. Khoi dong: 6 MOSFET ve OFF; chan cua lan 4 (ban 4 lan: MOSFET 23, 17; cam bien 25, 39) khong bi dong toi.
  std::fill(std::begin(pins), std::end(pins), HIGH);
  setup();
  assert(mosfetsOff());
  assert(pins[23] == HIGH && pins[17] == HIGH && pins[25] == HIGH && pins[39] == HIGH);
  advance(1001);
  assert(!sorter.armed && !sorter.strict && sorter.silentLimit == 0 && sent("<READY:COFFEE3>") && sent("<INFO:3LAN:A"));
  //    Ke hoach mac dinh la 'D' (SORT_PLAN = 'D'): khoi 2 danh hat KHONG DAT + chua chac; dong khoi dong noi ro dieu do.
  assert(SORT_PLAN == 'D' && !sorter.block2HitsAll && !sorter.block2HitsRipe &&
         sent("<INFO:3LAN:A:KHOI2_DANH_LOAI:go H de xem lenh thu tay>"));
  //    Cac buoc 2-21 va 23 viet cho ke hoach 'R' (khoi 2 chi danh hat chin): chuyen core sang ke hoach do (tren may
  //    that la hang so SORT_PLAN = 'R'). Cac dong INFO / S / H van in ten ke hoach cua BAN BUILD nay ('D').
  //    Ke hoach mac dinh 'D' duoc chay o buoc 22, ke hoach 'T' o buoc 24.
  sorter.block2HitsAll = false;
  sorter.block2HitsRipe = true;

  // 2. Bat tay va 6 hang thoi gian (3 lan x 2 khoi), dung nhu app gui. Ca 6 hang deu duoc ACK.
  Serial.tx.clear();
  command("<HELLO:3>"); assert(sent("<READY:COFFEE3>"));
  for (int row = 1; row <= 6; ++row) {
    command(cfg(row, 20 + row, 10, 5));
    assert(sent("<ACK_CFG:" + std::to_string(row) + ">"));
  }
  // hang 1..6 -> kenh 0..5 (K1L1, K1L2, K1L3, K2L1, K2L2, K2L3).
  assert(sorter.timing[0].wait == 21 && sorter.timing[1].wait == 22 && sorter.timing[2].wait == 23);
  assert(sorter.timing[3].wait == 24 && sorter.timing[4].wait == 25 && sorter.timing[5].wait == 26);
  for (const Timing& t : sorter.timing) assert(t.pulse == 10 && t.rest == 5);
  assert(!sent("<FAULT") && !sorter.armed);
  for (int row = 1; row <= 6; ++row) command(cfg(row, 20, 10, 5));

  // 3. Thu tay khi chua ARM. App vua gui dong '<...>' (chua qua 2000 ms): lenh thu tay bi bo qua.
  Serial.tx.clear();
  command("1"); assert(mosfetsOff() && sent("App dang ket noi") && !sent("SOL1 ON"));
  advance(1980);
  command("1"); assert(mosfetsOff() && countSent("App dang ket noi") == 2);   // 1990 ms: van con khoa
  advance(10);
  //    Het khoa: 1..6 danh dung mot xung, S, H, lenh sai, X.
  Serial.tx.clear();
  command("1"); assert(pins[MOSFET_PIN[0]] == HIGH && sent("SOL1 ON | GPIO26 | 10 ms"));
  advance(5); assert(pins[MOSFET_PIN[0]] == HIGH);
  advance(1); assert(pins[MOSFET_PIN[0]] == LOW);            // tat sau dung 10 ms
  command("1"); assert(pins[MOSFET_PIN[0]] == LOW && sent("SOL1 BUSY"));   // dang nghi
  advance(10);
  command(" 6 "); assert(pins[MOSFET_PIN[5]] == HIGH && sent("SOL6 ON | GPIO16 | 10 ms"));
  advance(10); assert(mosfetsOff());
  command("s"); advance(20);   // 8 dong: mock chi gui 64 byte moi vong loop
  assert(sent("1 K1L1: CB GPIO27 RAW=1 KHONG") && sent("6 K2L3: CB GPIO36") && sent("SOL GPIO16 IDLE x1"));
  assert(sent("3 LAN | che do A | chua ARM | moi dong: cam bien | solenoid | Cho/Danh/Nghi\n"
              "KE HOACH D: khoi 1 danh hat XANH | khoi 2 danh hat KHONG DAT + chua chac | cuoi bang: hat CHIN\n"
              "1 K1L1:"));
  command("H"); advance(20); assert(sent("THU TAY") && sent("kenh 4,5,6 = khoi 2 lan 1,2,3 (danh hat KHONG DAT)\n"));
  command("7"); assert(sent("Lenh sai"));
  command("x"); assert(sent("TAT:"));
  assert(!sorter.armed && !sent("<FAULT") && mosfetsOff());

  // 4. ARM bi tu choi khi con vat truoc cam bien; duoc nhan khi ca 6 cam bien trong.
  pins[SENSOR_PIN[2]] = LOW; advance(10);
  command("<ARM:42>"); assert(!sorter.armed && sent("<NACK:NOT_CLEAR:K1L3>\n"));  // ly do: cam bien khoi 1 lan 3
  pins[SENSOR_PIN[2]] = HIGH; advance(31);
  command("<ARM:42>"); advance(5); assert(sorter.armed && sent("<ARMED:42>"));
  //    Ngay sau <ARMED> cua mot phien MOI firmware noi lai ke hoach dang chay (bo khong reset khi app mo cong thi
  //    dong luc khoi dong khong toi duoc app) va, khi chua dat MIN, mot dong canh bao. App doc dong ke hoach nay.
  assert(std::string(MIN_AGE_WARNING) ==
         "<INFO:CANH_BAO:CHUA_DAT_MIN_MAX:hat khong dat co the lot vao thung hat chin o cuoi bang>");
  // ke hoach 'D': gioi han cua ca hai doan quyet dinh thung
  assert(MIN_AGE_NOT_SET == (FIRST_MIN_AGE_MS == 0 || SECOND_MIN_AGE_MS == 0));
  assert(sent(std::string("<ARMED:42>\n<INFO:3LAN:A:KHOI2_DANH_LOAI>\n") +
              (MIN_AGE_NOT_SET ? std::string(MIN_AGE_WARNING) + "\n" : std::string())));
  assert(sent("<INFO:CANH_BAO:CHUA_DAT_MIN_MAX:") == MIN_AGE_NOT_SET && !sent("<FAULT"));
  //    ARM lap lai cua CUNG phien (app gui lai khi chua thay ARMED): ARMED lan nua, khong in lai hai dong INFO.
  command("<ARM:42>"); advance(5);
  assert(sorter.armed && countSent("<ARMED:42>") == 2 && countSent("<INFO:3LAN:A:KHOI2_DANH_LOAI>") == 1);
  assert(countSent("<INFO:CANH_BAO:") == (MIN_AGE_NOT_SET ? 1 : 0));

  // 5. Dang ARM: lenh thu tay KHONG duoc nhan -> BAD_COMMAND, tat het, khong xung nao.
  //    Dong "1" thu hai toi ngay sau loi (may da het ARM) cung KHONG duoc kich solenoid.
  Serial.tx.clear();
  command("1"); assert(!sorter.armed && sent("<FAULT:BAD_COMMAND>") && !sent("SOL1 ON") && mosfetsOff());
  command("1"); assert(sent("App dang ket noi") && !sent("SOL1 ON") && mosfetsOff() && outputPulses[0] == 1);
  command("<ARM:43>"); assert(sorter.armed);

  // 6. Hat U o lan 1: khoi 1 danh, khong vao hang doi khoi 2.
  command("<ITEM:43:1:1:U>"); command("<ITEM:43:1:1:U>");
  assert(sorter.first[0].count == 1 && sent("<ACK_ITEM:43:1>"));
  pins[SENSOR_PIN[0]] = LOW; advance(3); assert(!pins[MOSFET_PIN[0]]);
  advance(21); assert(pins[MOSFET_PIN[0]]);
  advance(10); assert(!pins[MOSFET_PIN[0]]);
  assert(!sorter.second[0].count);
  pins[SENSOR_PIN[0]] = HIGH; advance(31);
  assert(sent("<EVENT:43:1:1:WAIT>") && sent("<EVENT:43:1:1:ACT>"));

  // 7. Hat D (hat khong dat) o lan 3: KHONG khoi nao danh, chay toi cuoi bang.
  uint32_t block2Shots = outputPulses[3] + outputPulses[4] + outputPulses[5];
  command("<ITEM:43:2:3:D>");
  fruit(2);
  assert(sorter.second[2].count == 1 && mosfetsOff());
  fruit(5);
  advance(40);
  assert(mosfetsOff() && sorter.second[2].count == 0 && sorter.armed);
  assert(sent("<EVENT:43:2:1:PASS>") && sent("<EVENT:43:2:2:PASS>") && !sent("<EVENT:43:2:2:WAIT>"));
  assert(outputPulses[3] + outputPulses[4] + outputPulses[5] == block2Shots);

  // 8. Hat R (hat chin) o lan 2: di qua khoi 1, khoi 2 danh.
  command("<ITEM:43:3:2:R>");
  fruit(1);
  assert(sorter.second[1].count == 1 && mosfetsOff());
  pins[SENSOR_PIN[4]] = LOW; advance(24); assert(pins[MOSFET_PIN[4]]);
  advance(10); assert(!pins[MOSFET_PIN[4]]);
  pins[SENSOR_PIN[4]] = HIGH; advance(31);
  assert(sent("<EVENT:43:3:1:PASS>") && sent("<EVENT:43:3:2:WAIT>") && sent("<EVENT:43:3:2:ACT>") && sorter.armed);
  assert(outputPulses[3] + outputPulses[4] + outputPulses[5] == block2Shots + 1);

  // 9. Chinh sach A: hat khong co ITEM o khoi 1 lan 2 -> khong danh, may chay tiep, mot dong NOTE;
  //    toi khoi 2 no lay dung muc cua no va KHONG bi danh (chay toi cuoi bang cung hat khong dat).
  Serial.tx.clear();
  block2Shots = outputPulses[3] + outputPulses[4] + outputPulses[5];
  command("<PING>");
  fruit(1);
  assert(sorter.armed && mosfetsOff() && sorter.second[1].count == 1);
  assert(sent("<NOTE:NOITEM:1:2:1>") && !sent("<FAULT"));
  fruit(4);
  advance(40);
  assert(sorter.armed && mosfetsOff() && sorter.second[1].count == 0 && !sent("<EVENT:43:0:"));
  //    Hat khong co gi dang cho o khoi 2 lan 1 -> KHONG danh, mot dong NOTE (cach dong truoc it nhat 250 ms).
  command("<PING>");
  fruit(3);
  advance(40);
  advanceAlive(300);
  assert(sorter.armed && mosfetsOff() && sent("<NOTE:NOITEM:2:1:1>") && !sent("<FAULT"));
  assert(outputPulses[3] + outputPulses[4] + outputPulses[5] == block2Shots);   // khoi 2 khong danh phat nao

  // 10. ITEM cho lan ngoai 1..3 (lan 4 khong con): ITEM_REJECTED, tat het.
  Serial.tx.clear();
  command("<ITEM:43:4:4:U>"); assert(!sorter.armed && sent("<FAULT:ITEM_REJECTED>") && mosfetsOff());
  command("<ARM:143>"); assert(sorter.armed);
  command("<ITEM:143:1:5:U>"); assert(!sorter.armed && sent("<FAULT:ITEM_REJECTED>") && mosfetsOff());
  command("<ARM:144>"); assert(sorter.armed);
  command("<ITEM:999:1:4:U>"); assert(!sorter.armed && countSent("<FAULT:ITEM_REJECTED>") == 3);   // sai phien (ca ba lenh tren deu bi tu choi)

  // 11. Thoi gian hat di: firmware bao cho app bang dong <INFO:HAT_DI:...> moi khi min / max thay doi.
  //     ARM xoa so lieu cua phien truoc.
  assert(sorter.ageCount[0] == 0 && sorter.ageCount[1] == 0);   // ARM:143 / 144 da xoa so lieu phien 43
  command("<ARM:145>"); assert(sorter.armed);
  Serial.tx.clear();
  command("<ITEM:145:1:2:R>");
  advanceAlive(300); fruit(1);             // ITEM -> cam bien khoi 1: khoang 308 ms
  advanceAlive(500); fruit(4);             // khoi 1 -> khoi 2: khoang 535 ms
  assert(sorter.ageCount[0] == 1 && sorter.ageCount[1] == 1);
  assert(sorter.ageMin[0] == sorter.ageMax[0] && sorter.ageMin[0] >= 300 && sorter.ageMin[0] <= 310);
  assert(sorter.ageMin[1] == sorter.ageMax[1] && sorter.ageMin[1] >= 530 && sorter.ageMin[1] <= 540);
  const unsigned long first1 = sorter.ageMin[0], first2 = sorter.ageMin[1];
  char want[96];
  snprintf(want, sizeof want, "<INFO:HAT_DI:K1:min=%lu:max=%lu:n=1>", first1, first1);
  assert(sent(want));
  snprintf(want, sizeof want, "<INFO:HAT_DI:K2:min=%lu:max=%lu:n=1>", first2, first2);
  assert(sent(want));
  command("<ITEM:145:2:2:R>");
  advanceAlive(400); fruit(1);             // hat thu hai cham hon 100 ms: max moi
  assert(sorter.ageCount[0] == 2 && sorter.ageMin[0] == first1 && sorter.ageMax[0] == first1 + 100);
  snprintf(want, sizeof want, "<INFO:HAT_DI:K1:min=%lu:max=%lu:n=2>", first1, first1 + 100);
  assert(sent(want) && countSent("<INFO:HAT_DI:K1") == 2 && countSent("<INFO:HAT_DI:K2") == 1 && !sent("<FAULT"));
  assert(sent("<EVENT:145:1:2:ACT>"));       // hat chin dau tien da toi khoi 2 va bi danh o do
  command("<ESTOP>"); assert(!sorter.armed);

  // 12. ESTOP giua xung: tat ngay.
  command("<ARM:44>"); assert(sorter.armed);
  command("<ITEM:44:1:1:U>");
  pins[SENSOR_PIN[0]] = LOW; advance(24); assert(pins[MOSFET_PIN[0]]);
  command("<ESTOP>"); assert(!sorter.armed && mosfetsOff() && sent("<ESTOP_ACK>"));
  pins[SENSOR_PIN[0]] = HIGH; advance(31);

  // 13. Mat nhip tim cua laptop: tat het.
  command("<ARM:45>"); assert(sorter.armed);
  advance(1201); assert(!sorter.armed && sent("<FAULT:HEARTBEAT_LOST>") && mosfetsOff());

  // 14. Lenh la, seq qua lon, CFG khi dang ARM, ARM voi ma khac: deu la loi va tat het.
  command("<ARM:46>"); command("<LANE:1>"); assert(!sorter.armed);
  // seq qua 32 bit: chi kiem duoc khi unsigned long rong hon 32 bit (Linux 64 bit). Tren Windows va ESP32
  // %lu chi co 32 bit nen so nay bi sscanf cat ve, khong phan biet duoc.
  if (sizeof(unsigned long) > 4) { command("<ARM:47>"); command("<ITEM:47:4294967297:1:U>"); assert(!sorter.armed); }
  command("<ARM:48>"); Serial.tx.clear(); command(cfg(1, 20, 10, 5)); assert(!sorter.armed && sent("<FAULT:BAD_CONFIG>"));
  command("<ARM:49>"); Serial.tx.clear(); command("<ARM:50>"); assert(!sorter.armed && sent("<FAULT:SESSION_CONFLICT>"));

  // 15. Chinh sach B (o day bat thang trong core; tren may that la hang so MISMATCH_POLICY = 'B').
  sorter.strict = true;
  command("<ARM:51>"); assert(sorter.armed);
  Serial.tx.clear();
  pins[SENSOR_PIN[0]] = LOW; advance(5);
  assert(!sorter.armed && sent("<FAULT:UNMATCHED_SENSOR1>") && mosfetsOff());
  pins[SENSOR_PIN[0]] = HIGH; advance(31);
  sorter.strict = false;

  // 16. Chot thu hai: gia lap loi logic lam xung khong tat -> PULSE_LIMIT sau 3000 + 100 ms.
  advance(2000);                           // het khoa lenh thu tay
  sorter.timing[0].pulse = 100000;
  Serial.tx.clear();
  command("1"); assert(pins[MOSFET_PIN[0]] == HIGH);
  advance(3090); assert(pins[MOSFET_PIN[0]] == HIGH);
  advance(10); assert(pins[MOSFET_PIN[0]] == LOW && sent("<FAULT:PULSE_LIMIT>") && mosfetsOff());

  // 17. CFG toi giua mot xung thu tay: tat xung truoc khi doi thoi gian.
  sorter.timing[0].pulse = 1000;
  command("1"); assert(pins[MOSFET_PIN[0]] == HIGH);
  command(cfg(1, 20, 1000, 5)); assert(pins[MOSFET_PIN[0]] == LOW);
  command(cfg(1, 20, 10, 5));

  // 18. Dong qua dai: RX_OVERFLOW dung MOT lan; phan con lai cua dong bi BO, khong thanh lenh moi.
  //     Chua ARM va khoa lenh thu tay da het (khong co app): chu "1" o cuoi dong rac KHONG kich solenoid.
  advance(2000);
  Serial.tx.clear();
  uint32_t pulsesBefore = outputPulses[0];
  Serial.feed(std::string(128, 'A') + "1\n"); advance(5);
  assert(countSent("<FAULT:RX_OVERFLOW>") == 1 && !sent("SOL1 ON") && !sent("Lenh sai") && mosfetsOff());
  assert(outputPulses[0] == pulsesBefore);
  command("<HELLO:3>"); assert(sent("<READY:COFFEE3>"));   // dong sau van doc binh thuong
  //     Dang ARM: 128 ky tu rac roi "1", roi them mot dong "1": loi, het ARM, khong xung nao.
  command("<ARM:52>"); assert(sorter.armed);
  Serial.tx.clear();
  pulsesBefore = outputPulses[0];
  Serial.feed(std::string(128, 'A') + "1\n1\n"); advance(10);
  assert(!sorter.armed && countSent("<FAULT:RX_OVERFLOW>") == 1 && mosfetsOff() && outputPulses[0] == pulsesBefore);
  assert(!sent("SOL1 ON") && sent("App dang ket noi"));    // dong "1" thu hai: app dang noi -> bo qua

  // 19. Cam bien bi che lien tuc khi phien dang chay (hat ket, day long): SENSOR_STUCK sau 3000 ms.
  command("<ARM:53>"); assert(sorter.armed);
  Serial.tx.clear();
  pins[SENSOR_PIN[4]] = LOW;
  advanceAlive(2990); assert(sorter.armed && !sent("<FAULT"));
  advanceAlive(20); assert(!sorter.armed && sent("<FAULT:SENSOR_STUCK_K2L2>") && mosfetsOff());
  pins[SENSOR_PIN[4]] = HIGH; advance(31);

  // 20. Cam bien khoi 1 lan 3 "im lang": 5 lenh lien tiep het han ma cam bien khong thay hat nao.
  //     SENSOR_SILENT_LIMIT = 5: 4 lenh dau chi la dong EXPIRED, may chay tiep; lenh thu 5 -> SENSOR_SILENT, tat het.
  //     Tu 30/10/2026 SENSOR_SILENT_LIMIT = 0 (chu may: "bo cai tu dung"): ca 5 lenh chi la EXPIRED, may chay tiep.
  command("<ARM:54>"); assert(sorter.armed);
  Serial.tx.clear();
  for (int seq = 1; seq <= 5; ++seq) command("<ITEM:54:" + std::to_string(seq) + ":3:D>");
  advanceAlive(7960); assert(sorter.armed && !sent("EXPIRED"));
  advanceAlive(60);
  assert(sent("<EVENT:54:4:1:EXPIRED>") && sent("<EVENT:54:5:1:EXPIRED>"));
  if (SENSOR_SILENT_LIMIT) {
    assert(!sorter.armed && sent("<FAULT:SENSOR_SILENT_K1L3>") && mosfetsOff());
  } else {
    assert(sorter.armed && !sent("<FAULT") && mosfetsOff());
    command("<ESTOP>"); assert(!sorter.armed && sent("<ESTOP_ACK>"));
  }

  // 21. Dong ho CHAY trong luc loop() dang chay, nhu tren ESP32 that: moi lan sketch goi millis() tien 1 ms.
  //     Luc bat solenoid, setOutput() ghi outputSince bang millis() moi hon `now` cua vong loop do.
  //     Chot PULSE_LIMIT phai so voi dong ho doc lai; so voi `now` cu thi bao loi gia va cat phat danh.
  command("<ARM:55>"); assert(sorter.armed);
  Serial.tx.clear();
  millisStep = 1;
  command("<ITEM:55:1:1:U>");
  const uint32_t shotsBefore = outputPulses[0];
  pins[SENSOR_PIN[0]] = LOW;
  for (int i = 0; i < 200 && outputPulses[0] == shotsBefore; ++i) advance(1);
  assert(outputPulses[0] == shotsBefore + 1 && pins[MOSFET_PIN[0]] == HIGH && sorter.armed);
  pins[SENSOR_PIN[0]] = HIGH;
  advance(30);
  assert(pins[MOSFET_PIN[0]] == LOW && sorter.armed && sent("<EVENT:55:1:1:ACT>") && !sent("<FAULT"));
  millisStep = 0;
  command("<ESTOP>"); assert(!sorter.armed && mosfetsOff());

  // 22. KE HOACH 'D' (mac dinh cua ban build nay; o day bat lai trong core vi cac buoc truoc chay 'R'):
  //     khoi 2 danh hat D, hat R di qua khong bi danh, hat khong co lenh o khoi 2 bi danh.
  sorter.block2HitsRipe = false;
  command("<ARM:56>"); assert(sorter.armed);
  Serial.tx.clear();
  command("<ITEM:56:1:3:D>");
  fruit(2);
  assert(sorter.second[2].count == 1 && mosfetsOff());
  pins[SENSOR_PIN[5]] = LOW; advance(24); assert(pins[MOSFET_PIN[5]]);
  advance(10); assert(!pins[MOSFET_PIN[5]]);
  pins[SENSOR_PIN[5]] = HIGH; advance(31);
  assert(sent("<EVENT:56:1:1:PASS>") && sent("<EVENT:56:1:2:WAIT>") && sent("<EVENT:56:1:2:ACT>"));
  command("<ITEM:56:2:2:R>");
  fruit(1); fruit(4);
  advance(40);
  assert(mosfetsOff() && sent("<EVENT:56:2:1:PASS>") && sent("<EVENT:56:2:2:PASS>") && sorter.armed);
  command("<PING>");
  pins[SENSOR_PIN[3]] = LOW; advance(24); assert(pins[MOSFET_PIN[3]]);
  advance(10); assert(!pins[MOSFET_PIN[3]]);
  pins[SENSOR_PIN[3]] = HIGH; advance(31);
  advanceAlive(300);
  assert(sorter.armed && sent("<NOTE:NOITEM:2:1:1>") && !sent("<FAULT"));
  command("<ESTOP>"); assert(!sorter.armed && mosfetsOff());
  sorter.block2HitsRipe = true;

  // 23. Ke hoach 'R': hat xanh thu hai bi khoi 1 BO PHAT (solenoid con ban) di tiep toi khoi 2. Khoi 2 biet no la
  //     hat xanh: KHONG danh va KHONG bao dong EVENT nao (lenh do dung lai o SKIP; app ghi "unconfirmed").
  //     Moi phien moi lai co dong ke hoach sau ARMED.
  sorter.timing[0].rest = 300;             // Danh 10 + Nghi 300: hai hat cach nhau 35 ms thi phat thu hai bi bo
  Serial.tx.clear();
  command("<ARM:57>"); advance(5); assert(sorter.armed && sent("<ARMED:57>\n<INFO:3LAN:A:KHOI2_DANH_LOAI>\n"));
  block2Shots = outputPulses[3] + outputPulses[4] + outputPulses[5];
  command("<ITEM:57:1:1:U>"); command("<ITEM:57:2:1:U>");
  fruit(0); fruit(0);
  assert(sent("<EVENT:57:1:1:ACT>") && sent("<EVENT:57:2:1:SKIP>") && sorter.second[0].count == 1);
  fruit(3);
  advance(40);
  assert(sorter.second[0].count == 0 && sorter.armed && mosfetsOff() && !sent("<EVENT:57:2:2:") && !sent("<NOTE"));
  assert(outputPulses[3] + outputPulses[4] + outputPulses[5] == block2Shots);
  command("<ESTOP>"); assert(!sorter.armed && mosfetsOff());
  sorter.timing[0].rest = 5;

  // 24. KE HOACH 'T' (o day bat thang trong core; tren may that la hang so SORT_PLAN = 'T': khoi 2 danh TAT CA).
  //     Hat xanh: khoi 1 danh. Hat D, R, X: khoi 2
  //     danh, co du dong EVENT PASS / WAIT / ACT. Vat khong co lenh (ban tay, hat la) o khoi 2: VAN danh, mot dong
  //     NOTE. Hat xanh bi khoi 1 bo phat: khoi 2 danh, dong EVENT mang dung seq cua no. Khong co dong ...:2:PASS nao.
  sorter.block2HitsAll = true;
  Serial.tx.clear();
  command("<ARM:58>"); advance(5); assert(sorter.armed && sent("<ARMED:58>\n<INFO:3LAN:A:KHOI2_DANH_LOAI>\n"));
  uint32_t before[CHANNELS];
  std::copy(outputPulses, outputPulses + CHANNELS, before);
  command("<ITEM:58:1:1:U>");
  pins[SENSOR_PIN[0]] = LOW; advance(24); assert(pins[MOSFET_PIN[0]]);
  advance(10); assert(!pins[MOSFET_PIN[0]]);
  pins[SENSOR_PIN[0]] = HIGH; advance(31);
  assert(sent("<EVENT:58:1:1:ACT>") && sorter.second[0].count == 0);
  const struct { int seq, lane; char route; } others[] = {{2, 3, 'D'}, {3, 2, 'R'}, {4, 1, 'X'}};
  for (const auto& o : others) {
    const uint8_t ch = uint8_t(3 + o.lane - 1);
    const std::string id = "<EVENT:58:" + std::to_string(o.seq);
    command("<ITEM:58:" + std::to_string(o.seq) + ":" + std::to_string(o.lane) + ":" + o.route + ">");
    fruit(uint8_t(o.lane - 1));
    assert(sorter.second[o.lane - 1].count == 1 && mosfetsOff());
    pins[SENSOR_PIN[ch]] = LOW; advance(24); assert(pins[MOSFET_PIN[ch]]);
    advance(10); assert(!pins[MOSFET_PIN[ch]]);
    pins[SENSOR_PIN[ch]] = HIGH; advance(31);
    assert(sent(id + ":1:PASS>") && sent(id + ":2:WAIT>") && sent(id + ":2:ACT>") && sorter.second[o.lane - 1].count == 0);
  }
  command("<PING>");
  pins[SENSOR_PIN[4]] = LOW; advance(24); assert(pins[MOSFET_PIN[4]]);
  advance(10); assert(!pins[MOSFET_PIN[4]]);
  pins[SENSOR_PIN[4]] = HIGH; advance(31);
  advanceAlive(300);
  assert(sorter.armed && sent("<NOTE:NOITEM:2:2:1>") && !sent("<FAULT"));
  sorter.timing[0].rest = 300;
  command("<ITEM:58:5:1:U>"); command("<ITEM:58:6:1:U>");
  fruit(0); fruit(0);
  assert(sent("<EVENT:58:5:1:ACT>") && sent("<EVENT:58:6:1:SKIP>") && sorter.second[0].count == 1);
  pins[SENSOR_PIN[3]] = LOW; advance(24); assert(pins[MOSFET_PIN[3]]);
  advance(10); assert(!pins[MOSFET_PIN[3]]);
  pins[SENSOR_PIN[3]] = HIGH; advance(31);
  assert(sent("<EVENT:58:6:2:WAIT>") && sent("<EVENT:58:6:2:ACT>") && sorter.second[0].count == 0);
  const uint32_t wantMore[CHANNELS] = {2, 0, 0, 2, 2, 1};
  for (int ch = 0; ch < CHANNELS; ++ch) assert(outputPulses[ch] - before[ch] == wantMore[ch]);
  assert(sorter.armed && !sent("<FAULT") && !sent(":2:PASS>"));
  command("<ESTOP>"); assert(!sorter.armed && mosfetsOff());
  sorter.timing[0].rest = 5;

  std::cout << "PASS: 3-lane sketch GPIO init, lane-4 pins untouched, plan named at boot / S / H / after every ARM, "
               "warning line while MIN ages are 0, 6 CFG rows acked, "
               "manual test only when disarmed and no app talking, ARM refusal with its reason, plan R (core switch): U hit at block 1, "
               "D not hit, R hit at block 2, unknown fruit not hit; lane 4 rejected, travel-time INFO lines, ESTOP, "
               "watchdog, bad commands, policy B, pulse limit, RX overflow discard, stuck sensor, silent sensor, "
               "moving clock, plan D (the default), skipped green fruit silent at block 2 (plan R), "
               "plan T through the core switch: U at block 1, D / R / X / unknown / skipped green all hit at block 2\n";
}
