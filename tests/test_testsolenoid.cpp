// Kiem tra sketch thu cam bien va solenoid CoffeeSorter_ESP32_TestSolenoid.ino qua Arduino gia. CAN g++:
//   g++ -std=c++17 -Wall -Wextra -Itests/arduino -o test_testsolenoid tests/test_testsolenoid.cpp && ./test_testsolenoid
// MOSFET HIGH = solenoid co dien = danh (lap binh thuong).
#include <cassert>
#include <algorithm>
#include <iostream>
#include <string>
#include <Arduino.h>
#include "../firmware/CoffeeSorter_ESP32_TestSolenoid/CoffeeSorter_ESP32_TestSolenoid.ino"

void advance(unsigned ms) { while (ms--) { ++mockMillis; loop(); } }
void command(const std::string& s) { Serial.feed(s + "\n"); advance(2); }
bool sent(const std::string& s) { return Serial.tx.find(s) != std::string::npos; }
bool allOff() { for (uint8_t p : MOSFET_PIN) if (pins[p] != LOW) return false; return true; }
uint8_t sol(uint8_t c) { return pins[MOSFET_PIN[c]]; }
// Mot vat qua cam bien kenh c: che 5 ms roi trong 35 ms (canh len duoc nhan o ms thu 4).
void fruit(uint8_t c) { pins[SENSOR_PIN[c]] = LOW; advance(5); pins[SENSOR_PIN[c]] = HIGH; advance(35); }

int main() {
  std::fill(std::begin(pins), std::end(pins), HIGH);  // cam bien trong (active LOW)
  setup();
  assert(allOff() && linked && sent("THU CAM BIEN VA SOLENOID") && sent("K2L3 | CB GPIO36"));
  fruit(0); assert(allOff() && sent("K1L1: CO VAT (lan 1)\n"));   // vua cap dien: chi dem, khong danh
  assert(sent("K1L1: trong (bi che"));
  advance(1000);

  // NOI: K1L1 Cho 180, Danh 80, Nghi 100. Vat toi luc ban -> bo qua.
  fruit(0);                                            // canh len o +4, danh o +184 .. +264
  advance(140); assert(sol(0) == LOW);                 // +180
  advance(10); assert(sol(0) == HIGH && ch[0].hits == 1);
  fruit(0); assert(ch[0].skipped == 1);                // dang danh -> bo qua
  advance(60); assert(sol(0) == LOW);                  // da tat (+290)
  advance(200);
  // K2L2 Cho 198.
  fruit(4); advance(155); assert(sol(4) == LOW); advance(10); assert(sol(4) == HIGH);
  advance(100); assert(sol(4) == LOW);

  // Danh thu bang tay va lenh t.
  advance(500);
  command("3"); assert(sol(2) == HIGH && sent("K1L3: DANH 80 ms")); advance(80); assert(sol(2) == LOW);
  advance(400);
  command("t");
  for (uint8_t i = 0; i < CHANNELS; ++i) {           // moi solenoid danh cach nhau 0,5 s, moi lan 80 ms
    unsigned k = 0; while (sol(i) == LOW && k < 600) { advance(1); ++k; }
    assert(sol(i) == HIGH && k <= 520); advance(81); assert(sol(i) == LOW);
  }
  assert(sweepNext == -1);

  // Tat NOI: cam bien van dem, khong danh.
  advance(1000);
  command("n"); assert(!linked);
  uint32_t seen = ch[5].seen; fruit(5); advance(300); assert(ch[5].seen == seen + 1 && sol(5) == LOW);
  command("n"); assert(linked);

  // Doi Cho / Danh ca 6 kenh; gia tri sai bi tu choi.
  command("c100"); assert(choMs[0] == 100 && choMs[5] == 100);
  command("d50"); assert(danhMs[3] == 50);
  command("d0"); assert(danhMs[3] == 50 && sent("Danh phai tu 1"));
  advance(500); fruit(3); advance(60); assert(sol(3) == LOW); advance(5); assert(sol(3) == HIGH); advance(50); assert(sol(3) == LOW);

  // x: dung het.
  advance(500); fruit(1); command("x"); advance(300); assert(allOff() && !linked);

  // "No line ending", s, r, lenh la.
  Serial.feed("n"); advance(200); assert(linked);
  command("s"); command("r"); assert(ch[0].seen == 0 && ch[0].hits == 0);
  command("zz"); assert(sent("Lenh: 1..6 = danh thu kenh"));

  std::cout << "test_testsolenoid: OK\n";
  return 0;
}
