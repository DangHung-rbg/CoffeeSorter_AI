// Kiem tra CA sketch CoffeeSorter_ESP32_3Lan.ino o CHE DO CUA CHAN (ACTUATION = 'G'), voi dung cac hang so cua
// ban nap (MIN 900 / 1300 ms, MAX 4500 / 5000 ms), qua Arduino gia. CAN g++:
//   g++ -std=c++17 -Wall -Wextra -Itests/arduino -o test_firmware3_gate tests/test_firmware3_gate.cpp && ./test_firmware3_gate
// Chieu dien chu may chot 31/10/2026 ~09:30 (GATE_BLOCK_POWERED = true): MOSFET HIGH = solenoid CO DIEN = loi duoi ra
// CHAN hat; LOW = MAT DIEN = loi thut vo, CHO QUA. BAT DAU va dung phien: ca 6 MAT DIEN. GATE_IDLE_MS = 0 (11:45):
// da chan thi giu chan toi khi co hat can cho qua toi cam bien, khong tu mat dien khi khong co hat.
#include <cassert>
#include <algorithm>
#include <cstdio>
#include <iostream>
#include <string>
#include <Arduino.h>
#include "../firmware/CoffeeSorter_ESP32_3Lan/CoffeeSorter_ESP32_3Lan.ino"

void advance(unsigned ms) { while (ms--) { ++mockMillis; loop(); } }
void command(const std::string& s) { Serial.feed(s + "\n"); advance(5); }
void advanceAlive(unsigned ms) {
  while (ms--) {
    if (mockMillis % 200 == 0) Serial.feed("<PING>\n");
    ++mockMillis;
    loop();
  }
}
bool sent(const std::string& s) { return Serial.tx.find(s) != std::string::npos; }
bool mosfetsOff() { for (uint8_t p : MOSFET_PIN) if (pins[p] != LOW) return false; return true; }
// Mot hat qua cam bien kenh ch (che 4 ms, trong 31 ms), van giu nhip tim.
void fruit(uint8_t ch) { pins[SENSOR_PIN[ch]] = LOW; advanceAlive(4); pins[SENSOR_PIN[ch]] = HIGH; advanceAlive(31); }
std::string cfg(int row, int wait, int pulse, int rest) {
  char line[64];
  snprintf(line, sizeof line, "<CFG:%d:%d:%d:%d>", row, wait, pulse, rest);
  return line;
}

int main() {
  std::fill(std::begin(pins), std::end(pins), HIGH);   // cam bien trong (active LOW)
  setup();
  assert(ACTUATION == 'G' && sorter.gate && sorter.gateIdle == 0 && sorter.gateRestPass && SORT_PLAN == 'D');
  assert(GATE_BLOCK_POWERED && !sorter.gatePassPowered);
  assert(mosfetsOff());                                // khoi dong (chua BAT DAU): ca 6 mat dien
  assert(FIRST_MIN_AGE_MS == 900 && SECOND_MIN_AGE_MS == 1300 && !MIN_AGE_NOT_SET);
  assert(FIRST_MAX_AGE_MS == 4500 && SECOND_MAX_AGE_MS == 5000 && SENSOR_SILENT_LIMIT == 0);

  // Cho = 0 o ca 6 hang (doi trang thai ngay khi cam bien bao), roi ARM.
  advance(1100);
  for (int row = 1; row <= 6; ++row) command(cfg(row, 0, 80, 300));
  command("<ARM:7>");
  assert(sorter.armed && sent("<ARMED:7>\n<INFO:3LAN:A:KHOI2_DANH_LOAI>\n") && !sent("CHUA_DAT_MIN_MAX"));
  assert(mosfetsOff());                                // BAT DAU: ca 6 KHONG co dien, thut vo, cho qua
  advanceAlive(4000);
  assert(mosfetsOff() && sorter.armed && !sent("<FAULT"));

  // Vi du cua chu may, lan 1: AI gui xanh, xanh, chin. Hat toi khoi 1 sau 1 s (> MIN 900 ms).
  command("<ITEM:7:1:1:U>"); command("<ITEM:7:2:1:U>"); command("<ITEM:7:3:1:R>");
  advanceAlive(1000);
  fruit(0); assert(pins[MOSFET_PIN[0]] == HIGH && sent("<EVENT:7:1:1:WAIT>") && sent("<EVENT:7:1:1:ACT>"));  // co dien, chan
  advanceAlive(200);
  fruit(0); assert(pins[MOSFET_PIN[0]] == HIGH && sent("<EVENT:7:2:1:ACT>"));    // giu chan
  advanceAlive(200);
  fruit(0); assert(pins[MOSFET_PIN[0]] == LOW && sent("<EVENT:7:3:1:PASS>"));    // mat dien ngay cho hat chin
  // Hat chin toi khoi 2 lan 1 sau 1,5 s (> MIN 1300 ms): ke hoach 'D' cho qua, khong co dien.
  advanceAlive(1500);
  fruit(3); assert(pins[MOSFET_PIN[3]] == LOW && sent("<EVENT:7:3:2:PASS>"));

  // Dong hat xanh lien tuc o lan 1 khoi 1 (moi ~1 s, 6 hat): cua chan (co dien) suot hon 3,1 s ma KHONG bi chot
  // PULSE_LIMIT cat (chu may: "dung tu ngat").
  advanceAlive(2500);
  const uint32_t blockedAt = mockMillis;
  for (int seq = 4; seq <= 9; ++seq) {
    command("<ITEM:7:" + std::to_string(seq) + ":1:U>");
    advanceAlive(1000);
    fruit(0);
    assert(pins[MOSFET_PIN[0]] == HIGH && sorter.armed);
  }
  assert(mockMillis - blockedAt > PULSE_MAX_MS + PULSE_GUARD_MS && !sent("<FAULT"));
  // 10 s khong co hat nao o kenh nay: VAN giu chan, khong bi cat; hat chin toi thi mat dien ngay.
  advanceAlive(10000); assert(pins[MOSFET_PIN[0]] == HIGH && sorter.armed && !sent("<FAULT"));
  command("<ITEM:7:10:1:R>");
  advanceAlive(1000); fruit(0); assert(pins[MOSFET_PIN[0]] == LOW && sent("<EVENT:7:10:1:PASS>"));

  // Hat D o lan 2: khoi 1 cho qua (khong dien), khoi 2 chan (co dien); hat la (khong ITEM) o khoi 2 lan 3: chan.
  command("<ITEM:7:11:2:D>");
  advanceAlive(1000); fruit(1); assert(pins[MOSFET_PIN[1]] == LOW && sent("<EVENT:7:11:1:PASS>"));
  advanceAlive(1500); fruit(4); assert(pins[MOSFET_PIN[4]] == HIGH && sent("<EVENT:7:11:2:ACT>"));
  fruit(5); assert(pins[MOSFET_PIN[5]] == HIGH && sorter.blocked[5] == 1);
  advanceAlive(5000); assert(pins[MOSFET_PIN[4]] == HIGH && pins[MOSFET_PIN[5]] == HIGH);   // van giu chan

  // Dung phien: so dem in TRUOC <ESTOP_ACK>, ca 6 mat dien.
  Serial.tx.clear();
  command("<ESTOP>");
  assert(!sorter.armed && mosfetsOff());
  //   khoi 1: lan 1 thay 10 hat (8 chan, 2 qua); lan 2 thay 1 (qua). khoi 2: lan 1 qua 1, lan 2 chan 1, lan 3 chan 1.
  assert(sent("<INFO:DEM:K1:thay=10,1,0:chan=8,0,0:qua=2,1,0>\n<INFO:DEM:K2:thay=1,1,1:chan=0,1,1:qua=1,0,0>\n<ESTOP_ACK>"));
  Serial.tx.clear(); command("<ESTOP>"); assert(!sent("<INFO:DEM"));   // mot lan duy nhat

  // Dang chan thi mat nhip tim: <FAULT> di truoc, so dem ngay sau, ca 6 mat dien.
  command("<ARM:8>"); assert(sorter.armed && mosfetsOff());
  command("<ITEM:8:1:3:U>");
  advanceAlive(1000); fruit(2); assert(pins[MOSFET_PIN[2]] == HIGH);
  Serial.tx.clear();
  advance(1300);
  assert(!sorter.armed && mosfetsOff() && sent("<FAULT:HEARTBEAT_LOST>\n<INFO:DEM:K1:"));

  // Hat xanh bat lai vao cam bien sau ~44 ms: KHONG tinh la hat moi (khong lay muc chin dang cho), cua van chan.
  // Hat la thuc su toi luc cua dang chan: van chan, khong ghi muc khoi 2 (chu may 31/10 ~12:00).
  advance(2100);
  command("<ARM:9>"); assert(sorter.armed && mosfetsOff());
  command("<ITEM:9:1:1:U>"); command("<ITEM:9:2:1:R>");
  advanceAlive(1000);                                  // muc R da qua MIN 900 ms: neu bi ghep nham thi cua se mo
  Serial.tx.clear();
  pins[SENSOR_PIN[0]] = LOW; advanceAlive(4); pins[SENSOR_PIN[0]] = HIGH; advanceAlive(40);   // hat xanh
  pins[SENSOR_PIN[0]] = LOW; advanceAlive(4); pins[SENSOR_PIN[0]] = HIGH; advanceAlive(40);   // bat lai
  assert(pins[MOSFET_PIN[0]] == HIGH && sent("<EVENT:9:1:1:ACT>") && !sent("<EVENT:9:2:") && !sent("<NOTE:"));
  assert(sensors[0].refires == 1 && sorter.seen[0] == 1);
  advanceAlive(300);
  fruit(0); assert(pins[MOSFET_PIN[0]] == LOW && sent("<EVENT:9:2:1:PASS>"));               // hat chin that: mo
  command("<ITEM:9:3:1:U>");
  advanceAlive(1000); fruit(0); assert(pins[MOSFET_PIN[0]] == HIGH && sent("<EVENT:9:3:1:ACT>"));
  const size_t q2 = sorter.second[0].count;
  advanceAlive(400); fruit(0);                                                              // hat la, khong ITEM
  assert(pins[MOSFET_PIN[0]] == HIGH && sent("<NOTE:NOITEM:1:1:") && sorter.second[0].count == q2);
  command("<ESTOP>"); assert(mosfetsOff());

  // Chua ARM: lenh thu tay "1" la mot xung Danh (co dien = duoi ra 80 ms) roi tu tat; chot PULSE_LIMIT van gac.
  advance(2100);                                        // het khoa lenh thu tay
  Serial.tx.clear();
  Serial.feed("H\n"); advance(40);
  assert(sent("CUA CHAN: nghi = mat dien, thut vo; chan hat = co dien, duoi ra; lenh 1..6 = duoi Danh ms"));
  Serial.feed("1\n"); advance(5);
  assert(pins[MOSFET_PIN[0]] == HIGH);
  advance(80); assert(pins[MOSFET_PIN[0]] == LOW);
  advance(310);                                         // het Nghi 300 ms cua xung truoc
  sorter.timing[0].pulse = 100000;                      // gia lap loi logic: xung khong tat
  Serial.feed("1\n"); advance(5); assert(pins[MOSFET_PIN[0]] == HIGH);
  advance(PULSE_MAX_MS + PULSE_GUARD_MS + 5);
  assert(mosfetsOff() && sent("<FAULT:PULSE_LIMIT>"));

  std::puts("PASS: sketch in gate mode, unpowered rest (owner 31/10 ~09:30): boot and ARM all off, green-green-ripe "
            "(powered block held, ripe = power off at once), ripe passes block 2 unpowered, green stream held > 3.1 s "
            "without PULSE_LIMIT, held 10 s with no fruit until a ripe one, D and stranger blocked at block 2, counts before ESTOP_ACK "
            "(once), heartbeat loss while blocking = all off, bounce < 150 ms ignored, stranger while blocking stays blocked, help line, manual pulse still guarded");
  return 0;
}
