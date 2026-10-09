// Kiem tra sorter_core3.h NGAY LUC BIEN DICH: trinh bien dich tu chay cac tinh huong duoi day
// (static_assert + constexpr). Khong can chay chuong trinh, khong can g++ cua may tinh:
// chi can trinh bien dich C++ nao cung duoc, ke ca trinh bien dich cheo cua ESP32:
//   xtensa-esp32-elf-g++ -std=gnu++2b -Wall -Wextra -fsyntax-only tests/test_core3_static.cpp
//   g++ -std=c++17 -Wall -Wextra -fsyntax-only tests/test_core3_static.cpp
// Bien dich KHONG LOI = moi tinh huong deu dung. Neu sai, trinh bien dich bao
// "static assertion failed ... (N == 0)" voi N la so dong cua CHECK bi sai.
// Khi trinh bien dich chay thu, moi lan doc/ghi ngoai mang hay doc bien chua gan deu thanh LOI
// bien dich, nen day cung la mot lan kiem tra chi so mang tren cac duong da chay.
// Han che: cac ham output/event/note/fault khong goi duoc luc bien dich, nen o day chi nhin
// TRANG THAI (phase == 1 nghia la solenoid dang co dien); ten loi va dong EVENT/NOTE duoc
// kiem tra trong tests/test_core3.cpp (can g++).
#include "../firmware/CoffeeSorter_ESP32_3Lan/sorter_core3.h"

#define CHECK(c) do { if (!(c)) return __LINE__; } while (0)

struct Sim {
  SorterCore3 s;
  long clock = -1;
  int pulses[CHANNELS] = {0, 0, 0, 0, 0, 0};
  constexpr Sim(bool strict = false, bool armed = true) {
    s.strict = strict;
    if (armed) s.arm();
  }
  constexpr bool on(int ch) const { return s.channels[ch].phase == 1; }
  constexpr bool allOff() const {
    for (int ch = 0; ch < CHANNELS; ++ch) if (on(ch)) return false;
    return true;
  }
  // Mot lan tick(); dem so lan ngo ra chuyen tu OFF sang ON.
  constexpr void tick(uint32_t now) {
    bool before[CHANNELS] = {false, false, false, false, false, false};
    for (int ch = 0; ch < CHANNELS; ++ch) before[ch] = on(ch);
    s.tick(now);
    for (int ch = 0; ch < CHANNELS; ++ch) if (on(ch) && !before[ch]) ++pulses[ch];
  }
  // Tien thoi gian toi t, moi mili giay mot lan tick() nhu loop().
  constexpr void go(long t) {
    while (clock < t) { ++clock; tick(uint32_t(clock)); }
  }
  // Nhay thang toi t (mot lan tick), dung cho cac khoang cho dai de trinh bien dich khong phai chay tung ms.
  constexpr void at(long t) { clock = t; tick(uint32_t(t)); }
  constexpr bool manual(uint8_t ch, uint32_t now) {
    const bool ok = s.manual(ch, now);
    if (ok) ++pulses[ch];
    return ok;
  }
  constexpr bool pulsesAre(int a, int b, int c, int d, int e, int f) const {
    return pulses[0] == a && pulses[1] == b && pulses[2] == c && pulses[3] == d && pulses[4] == e && pulses[5] == f;
  }
  constexpr int noteTotal() const {
    int n = 0;
    for (int k = 0; k < NOTE_KINDS; ++k) for (int ch = 0; ch < CHANNELS; ++ch) n += s.noteCount[k][ch];
    return n;
  }
};

constexpr int all_routes_all_lanes() {
  Sim m;
  uint32_t seq = 1, tm = 0;
  const char routes[4] = {'U', 'D', 'R', 'X'};
  for (uint8_t lane = 1; lane <= LANES; ++lane) {
    for (char r : routes) {
      CHECK(m.s.accept(seq, lane, r, tm));
      CHECK(m.s.accept(seq, lane, r, tm));           // ACK lap lai
      CHECK(m.s.first[lane - 1].count == 1);
      m.s.sensor(lane - 1, tm + 10);
      if (r != 'U') m.s.sensor(LANES + lane - 1, tm + 20);
      m.tick(tm + 120);
      m.tick(tm + 200);
      m.tick(tm + 501);
      CHECK(m.s.armed);
      ++seq;
      tm += 600;
    }
    CHECK(m.pulses[lane - 1] == 1);                  // khoi 1: chi U
    CHECK(m.pulses[LANES + lane - 1] == 2);          // khoi 2: D va X
  }
  CHECK(m.allOff() && m.noteTotal() == 0);
  for (int lane = 0; lane < LANES; ++lane) CHECK(m.s.first[lane].count == 0 && m.s.second[lane].count == 0);
  return 0;
}
static_assert(all_routes_all_lanes() == 0, "all_routes_all_lanes");

constexpr int timing_exact() {
  Sim m;
  CHECK(m.s.accept(1, 1, 'U', 0));
  m.s.sensor(0, 10);
  m.tick(109); CHECK(!m.on(0));
  m.tick(110); CHECK(m.on(0));
  m.tick(189); CHECK(m.on(0));
  m.tick(190); CHECK(!m.on(0) && m.s.channels[0].phase == 2);
  m.tick(489); CHECK(m.s.channels[0].phase == 2);
  m.tick(490); CHECK(m.s.channels[0].phase == 0);
  CHECK(m.pulsesAre(1, 0, 0, 0, 0, 0));
  return 0;
}
static_assert(timing_exact() == 0, "timing_exact");

constexpr int stop_turns_everything_off() {
  Sim m;
  CHECK(m.s.accept(1, 1, 'U', 0) && m.s.accept(2, 2, 'D', 0));
  m.s.sensor(0, 10); m.s.sensor(1, 10);
  m.tick(110); CHECK(m.on(0));
  m.s.stop();
  CHECK(m.allOff() && !m.s.armed);
  CHECK(!m.s.first[0].count && !m.s.second[1].count && !m.s.channels[0].shots.count);
  m.tick(5000); CHECK(m.allOff());
  m.s.sensor(0, 5000); m.tick(5200); CHECK(m.allOff() && m.pulses[0] == 1);   // chua ARM: cam bien khong kich gi
  CHECK(!m.s.accept(3, 1, 'U', 5200));
  Sim n;
  CHECK(n.s.accept(1, 3, 'U', 0)); n.s.sensor(2, 0); n.tick(100); CHECK(n.on(2));
  n.s.trip("TEST"); CHECK(n.allOff() && !n.s.armed);
  return 0;
}
static_assert(stop_turns_everything_off() == 0, "stop_turns_everything_off");

constexpr int policy_b_like_4_lanes() {
  { Sim m(true); m.s.sensor(3, 0); CHECK(!m.s.armed); }                      // UNMATCHED_SENSOR2
  { Sim m(true); m.s.sensor(0, 0); CHECK(!m.s.armed); }                      // UNMATCHED_SENSOR1
  { Sim m(true);
    CHECK(m.s.accept(1, 1, 'U', 0)); m.s.sensor(0, 0);
    CHECK(m.s.accept(2, 1, 'U', 0)); m.s.sensor(0, 0);
    m.tick(100); CHECK(m.s.armed && m.on(0));
    m.tick(101); CHECK(!m.s.armed && m.allOff()); }                          // PULSE_OVERLAP
  { Sim m(true); CHECK(m.s.accept(1, 1, 'D', 0)); m.tick(7999); CHECK(m.s.armed); m.tick(8000); CHECK(!m.s.armed); }  // STALE_QUEUE
  { Sim m(true); CHECK(m.s.accept(1, 1, 'D', 0)); m.s.sensor(0, 8000); CHECK(!m.s.armed); }   // STALE_ITEM
  { Sim m(true);                                                              // B van phan loai dung khi khop
    CHECK(m.s.accept(1, 2, 'D', 0)); m.s.sensor(1, 10); m.s.sensor(4, 20); m.tick(120); m.tick(200); m.tick(501);
    CHECK(m.s.armed && m.pulsesAre(0, 0, 0, 0, 1, 0) && m.noteTotal() == 0); }
  return 0;
}
static_assert(policy_b_like_4_lanes() == 0, "policy_b_like_4_lanes");

constexpr int rollover() {
  const uint32_t start = 0xFFFFFFF0U;
  { Sim m;
    CHECK(m.s.accept(1, 1, 'U', start));
    m.s.sensor(0, start);
    m.tick(start + 99U); CHECK(!m.on(0));
    m.tick(start + 100U); CHECK(m.on(0));
    m.tick(start + 180U); CHECK(!m.on(0)); }
  { Sim m; m.s.firstMinAge = 500;
    CHECK(m.s.accept(1, 1, 'R', start));
    m.s.sensor(0, start + 100U);                     // qua som -> hat la
    CHECK(m.s.first[0].count == 1 && m.s.second[0].count == 1 && m.s.second[0].front().seq == 0);
    m.s.sensor(0, start + 600U);                     // du tuoi -> khop
    CHECK(m.s.first[0].count == 0 && m.s.second[0].count == 2); }
  { Sim m;
    CHECK(m.s.accept(1, 1, 'R', start));
    m.tick(start + 7999U); CHECK(m.s.first[0].count == 1);
    m.tick(start + 8000U); CHECK(m.s.first[0].count == 0 && m.s.armed); }
  return 0;
}
static_assert(rollover() == 0, "rollover");

constexpr int queue_overflows_are_faults() {
  for (int strict = 0; strict < 2; ++strict) {
    Sim m(strict != 0);
    for (uint32_t i = 1; i <= 32; ++i) CHECK(m.s.accept(i, 1, 'R', 0));
    CHECK(!m.s.accept(33, 1, 'R', 0));
    CHECK(!m.s.armed && m.allOff());                 // QUEUE1_FULL
  }
  Sim m;                                             // cam bien khoi 1 nhay khi khong co ITEM
  for (int i = 0; i < 32; ++i) { m.go(i * 40); m.s.sensor(0, uint32_t(i * 40)); CHECK(m.s.armed); }
  m.go(32 * 40); m.s.sensor(0, 32 * 40);
  CHECK(!m.s.armed && m.allOff());                   // QUEUE2_FULL
  return 0;
}
static_assert(queue_overflows_are_faults() == 0, "queue_overflows_are_faults");

constexpr int lane4_and_bad_input_refused() {
  Sim m;
  CHECK(!m.s.accept(1, 4, 'U', 0));      // lan 4 khong ton tai
  CHECK(!m.s.accept(1, 0, 'U', 0));
  CHECK(!m.s.accept(0, 1, 'U', 0));      // seq 0 danh cho hat la
  CHECK(!m.s.accept(1, 1, 'Z', 0));
  CHECK(m.s.armed);
  CHECK(m.s.accept(5, 1, 'U', 0));
  CHECK(m.s.accept(5, 1, 'U', 0));       // lap lai y het
  CHECK(!m.s.accept(5, 2, 'U', 0));      // cung seq khac lan
  CHECK(!m.s.accept(5, 1, 'D', 0));      // cung seq khac nhom
  CHECK(!m.s.accept(4, 1, 'U', 0));      // seq lui
  CHECK(m.s.first[0].count == 1);
  m.s.sensor(6, 0); m.s.sensor(255, 0);  // kenh ngoai 0..5: bo qua
  CHECK(m.s.first[0].count == 1 && m.s.armed);
  m.s.addNote(NOTE_KINDS, 0); m.s.addNote(0, CHANNELS);   // chi so sai: bo qua
  CHECK(m.noteTotal() == 0);
  m.s.stop();
  CHECK(!m.s.manual(6, 0) && !m.s.manual(255, 0) && m.allOff());
  return 0;
}
static_assert(lane4_and_bad_input_refused() == 0, "lane4_and_bad_input_refused");

constexpr int unknown_fruit() {
  { Sim m;                                           // khoi 1, khong co ITEM
    m.go(100); m.s.sensor(0, 100);
    CHECK(m.s.armed && m.allOff() && m.s.noteCount[NOTE_NOITEM][0] == 1);
    CHECK(m.s.second[0].count == 1 && m.s.second[0].front().seq == 0 && m.s.second[0].front().route == 'X');
    m.go(400); CHECK(m.pulsesAre(0, 0, 0, 0, 0, 0)); // khoi 1 khong danh
    m.go(600); m.s.sensor(3, 600);
    CHECK(m.noteTotal() == 0);                       // muc da biet: khong them ghi chu
    m.go(1100);
    CHECK(m.pulsesAre(0, 0, 0, 1, 0, 0) && m.allOff() && m.s.armed); }   // khoi 2 danh
  { Sim m;                                           // khoi 2, khong co gi dang cho
    m.go(50); m.s.sensor(4, 50);
    CHECK(m.s.noteCount[NOTE_NOITEM][4] == 1);
    m.go(149); CHECK(!m.on(4));
    m.go(150); CHECK(m.on(4));
    m.go(600); CHECK(m.pulsesAre(0, 0, 0, 0, 1, 0) && m.allOff() && m.s.armed); }
  { Sim m;                                           // khoi 1 da danh ma hat U van toi khoi 2
    CHECK(m.s.accept(1, 1, 'U', 0));
    m.go(10); m.s.sensor(0, 10);
    m.go(500); CHECK(m.pulses[0] == 1 && m.s.second[0].count == 0);
    m.go(900); m.s.sensor(3, 900);
    m.go(1500); CHECK(m.pulsesAre(1, 0, 0, 1, 0, 0) && m.s.armed); }
  return 0;
}
static_assert(unknown_fruit() == 0, "unknown_fruit");

constexpr int early_item_and_entry() {
  { Sim m; m.s.firstMinAge = 500;                    // A (AI sot) di truoc B (U)
    m.go(1000); CHECK(m.s.accept(1, 1, 'U', 1000));
    m.go(1200); m.s.sensor(0, 1200);                 // A: ITEM moi 200 ms -> khong phai cua A
    CHECK(m.s.first[0].count == 1 && m.s.second[0].count == 1 && m.s.second[0].front().seq == 0);
    CHECK(m.s.noteCount[NOTE_EARLY][0] == 1);
    m.go(1600); m.s.sensor(0, 1600);                 // B: 600 ms -> khop
    CHECK(m.s.first[0].count == 0);
    m.go(2100); CHECK(m.pulsesAre(1, 0, 0, 0, 0, 0));
    m.go(2200); m.s.sensor(3, 2200);                 // A toi khoi 2 -> danh
    m.go(2700); CHECK(m.pulsesAre(1, 0, 0, 1, 0, 0) && m.s.armed); }
  { Sim m;                                           // TAT bao ve: A lay nham ITEM cua B
    m.go(1000); CHECK(m.s.accept(1, 1, 'U', 1000));
    m.go(1200); m.s.sensor(0, 1200);
    CHECK(m.s.first[0].count == 0 && m.s.channels[0].shots.count == 1);
    m.go(1600); m.s.sensor(0, 1600);
    CHECK(m.s.noteCount[NOTE_NOITEM][0] == 1 && m.s.second[0].count == 1);
    m.go(2100); CHECK(m.pulsesAre(1, 0, 0, 0, 0, 0)); }
  { Sim m; m.s.secondMinAge = 400;                   // B (R) da qua khoi 1; hat la A toi khoi 2 truoc
    CHECK(m.s.accept(1, 1, 'R', 0));
    m.go(100); m.s.sensor(0, 100);
    m.go(300); m.s.sensor(3, 300);
    CHECK(m.s.second[0].count == 1 && m.s.noteCount[NOTE_EARLY][3] == 1);
    m.go(699); CHECK(m.pulsesAre(0, 0, 0, 1, 0, 0)); // A bi danh
    m.go(700); m.s.sensor(3, 700);                   // B khop, R di qua
    m.go(1300); CHECK(m.pulsesAre(0, 0, 0, 1, 0, 0) && m.s.second[0].count == 0 && m.s.armed); }
  return 0;
}
static_assert(early_item_and_entry() == 0, "early_item_and_entry");

constexpr int expiry() {
  { Sim m;
    CHECK(m.s.accept(1, 1, 'D', 0));                 // ITEM ao
    m.at(7999); CHECK(m.s.first[0].count == 1);
    m.at(8000); CHECK(m.s.first[0].count == 0 && m.s.armed);
    m.at(9000); CHECK(m.s.accept(2, 1, 'U', 9000));
    m.at(9100); m.s.sensor(0, 9100);
    m.go(9700); CHECK(m.pulses[0] == 1 && m.s.armed); }
  { Sim m;
    CHECK(m.s.accept(1, 2, 'R', 0));
    m.go(100); m.s.sensor(1, 100);
    m.go(200); m.s.sensor(1, 200);                   // hat la o khoi 1
    CHECK(m.s.second[1].count == 2);
    m.at(15099); CHECK(m.s.second[1].count == 2);
    m.at(15100); CHECK(m.s.second[1].count == 1);
    m.at(15200); CHECK(m.s.second[1].count == 0 && m.s.armed);
    m.go(15800); CHECK(m.pulsesAre(0, 0, 0, 0, 0, 0)); }
  { Sim m; m.s.firstMaxAge = 2000;                   // hai hat dinh nhau: ITEM thua het han
    CHECK(m.s.accept(1, 1, 'U', 0) && m.s.accept(2, 1, 'R', 0));
    m.go(100); m.s.sensor(0, 100);
    m.at(1999); CHECK(m.s.first[0].count == 1);
    m.at(2000); CHECK(m.s.first[0].count == 0);
    m.at(3000); CHECK(m.s.accept(3, 1, 'D', 3000));
    m.at(3100); m.s.sensor(0, 3100);
    CHECK(m.s.first[0].count == 0 && m.s.second[0].count == 1 && m.s.second[0].front().seq == 3); }
  return 0;
}
static_assert(expiry() == 0, "expiry");

constexpr int busy_solenoid() {
  { Sim m;                                           // khoi 1 ban -> hat U sang khoi 2 va bi danh o do
    CHECK(m.s.accept(1, 1, 'U', 0) && m.s.accept(2, 1, 'U', 0));
    m.go(10); m.s.sensor(0, 10);
    m.go(200); m.s.sensor(0, 200);                   // 190 ms < 80 + 300
    CHECK(m.s.second[0].count == 1 && m.s.second[0].front().seq == 2 && m.s.second[0].front().route == 'U');
    m.go(900); CHECK(m.pulsesAre(1, 0, 0, 0, 0, 0) && m.s.armed);
    m.go(1000); m.s.sensor(3, 1000);
    m.go(1500); CHECK(m.pulsesAre(1, 0, 0, 1, 0, 0) && m.noteTotal() == 0); }
  { Sim m;                                           // dung nguong pulse + rest
    CHECK(m.s.accept(1, 1, 'U', 0) && m.s.accept(2, 1, 'U', 0) && m.s.accept(3, 1, 'U', 0));
    m.go(10); m.s.sensor(0, 10);
    m.go(389); m.s.sensor(0, 389);                   // 379 ms -> bo
    CHECK(m.s.channels[0].shots.count == 0 && m.s.second[0].count == 1);
    m.go(390); m.s.sensor(0, 390);                   // 380 ms -> nhan
    CHECK(m.s.channels[0].shots.count == 1 && m.s.second[0].count == 1);
    m.go(489); CHECK(m.pulses[0] == 1);
    m.go(490); CHECK(m.pulses[0] == 2 && m.on(0));
    m.go(1000); CHECK(m.pulses[0] == 2 && m.s.armed && m.allOff()); }
  { Sim m;                                           // khoi 2 ban -> hat chay toi cuoi bang
    CHECK(m.s.accept(1, 2, 'D', 0) && m.s.accept(2, 2, 'D', 0));
    m.go(10); m.s.sensor(1, 10);
    m.go(110); m.s.sensor(1, 110);
    m.go(500); m.s.sensor(4, 500);
    m.go(600); m.s.sensor(4, 600);
    m.go(1200); CHECK(m.pulsesAre(0, 0, 0, 0, 1, 0) && m.s.armed && m.s.second[1].count == 0); }
  { Sim m;                                           // hat la o khoi 2 khi solenoid ban
    m.go(0); m.s.sensor(4, 0);
    m.go(100); m.s.sensor(4, 100);
    CHECK(m.s.noteCount[NOTE_BUSY][4] == 1);
    m.go(700); CHECK(m.pulsesAre(0, 0, 0, 0, 1, 0)); }
  for (int strict = 0; strict < 2; ++strict) {       // vong lap tre 5 ms
    Sim m(strict != 0);
    CHECK(m.s.accept(1, 1, 'U', 0) && m.s.accept(2, 1, 'U', 0));
    m.s.sensor(0, 0);
    m.tick(105); CHECK(m.on(0));
    m.tick(185); CHECK(!m.on(0));
    m.s.sensor(0, 380);
    CHECK(m.s.channels[0].shots.count == 1);
    m.tick(480);
    if (strict) { CHECK(!m.s.armed && m.allOff()); continue; }   // B: PULSE_OVERLAP
    CHECK(m.s.armed && !m.on(0) && m.s.channels[0].shots.count == 1);
    m.tick(484); CHECK(!m.on(0));
    m.tick(485); CHECK(m.on(0));
    m.tick(565); CHECK(!m.on(0) && m.pulses[0] == 2);
  }
  return 0;
}
static_assert(busy_solenoid() == 0, "busy_solenoid");

constexpr int notes_are_rate_limited() {
  Sim m;                                             // cam bien khoi 2 lan 3 nhay 40 lan trong 200 ms
  for (int i = 0; i < 40; ++i) { m.go(i * 5); m.s.sensor(5, uint32_t(i * 5)); }
  CHECK(m.s.noteAt == 1 && m.s.noteSent);            // dong dau gui o ms 1
  CHECK(m.s.noteCount[NOTE_BUSY][5] == 39);          // 39 lan con lai dang gop, chua gui
  m.go(250); CHECK(m.s.noteCount[NOTE_BUSY][5] == 39 && m.s.noteAt == 1);
  m.go(251); CHECK(m.s.noteCount[NOTE_BUSY][5] == 0 && m.s.noteAt == 251);   // gui 1 dong, so dem 39
  m.go(1200); CHECK(m.s.noteAt == 251 && m.noteTotal() == 0);
  CHECK(m.s.armed && m.pulsesAre(0, 0, 0, 0, 0, 1)); // chi phat dau
  CHECK(m.s.accept(1, 3, 'D', 1200));                // sau loat nhay van danh dung gio
  m.go(1300); m.s.sensor(2, 1300);
  m.go(2000); m.s.sensor(5, 2000);
  m.go(2099); CHECK(!m.on(5));
  m.go(2100); CHECK(m.on(5));
  m.go(2180); CHECK(!m.on(5) && m.pulses[5] == 2);
  Sim n;                                             // 6 ghi chu cung luc: moi 250 ms mot dong
  n.go(0);
  const uint8_t order[6] = {3, 4, 5, 0, 1, 2};
  for (uint8_t ch : order) n.s.sensor(ch, 0);
  CHECK(n.noteTotal() == 6);
  n.go(1); CHECK(n.noteTotal() == 5);
  n.go(250); CHECK(n.noteTotal() == 5);
  n.go(251); CHECK(n.noteTotal() == 4);
  n.go(1250); CHECK(n.noteTotal() == 1);
  n.go(1251); CHECK(n.noteTotal() == 0);
  return 0;
}
static_assert(notes_are_rate_limited() == 0, "notes_are_rate_limited");

constexpr int manual_test_only_when_disarmed() {
  Sim m(false, false);
  CHECK(m.manual(0, 0) && m.on(0));
  m.tick(79); CHECK(m.on(0));
  m.tick(80); CHECK(!m.on(0));                       // tu tat sau thoi gian Danh
  CHECK(!m.manual(0, 200));                          // dang nghi -> BUSY
  m.tick(379); CHECK(m.s.channels[0].phase == 2);
  m.tick(380); CHECK(m.s.channels[0].phase == 0);
  CHECK(m.manual(0, 400) && m.manual(5, 400) && m.on(0) && m.on(5));
  CHECK(!m.manual(0, 410));                          // dang danh -> khong keo dai xung
  m.tick(480); CHECK(m.allOff() && m.pulsesAre(2, 0, 0, 0, 0, 1));
  m.tick(1000); CHECK(m.manual(2, 1000) && m.on(2));
  m.s.arm(); CHECK(m.allOff() && m.s.channels[2].phase == 0);     // ARM giua xung thu tay: tat ngay
  CHECK(!m.manual(2, 1001) && m.allOff());           // dang ARM: khong nhan
  m.s.stop(); CHECK(m.manual(1, 2000) && m.on(1));
  m.s.stop(); CHECK(m.allOff() && m.s.channels[1].phase == 0);    // stop() giua xung thu tay: tat ngay
  return 0;
}
static_assert(manual_test_only_when_disarmed() == 0, "manual_test_only_when_disarmed");

constexpr int lanes_are_independent() {
  Sim m;
  CHECK(m.s.accept(1, 1, 'U', 0) && m.s.accept(2, 2, 'U', 0) && m.s.accept(3, 3, 'U', 0) && m.s.accept(4, 1, 'U', 0));
  m.go(10); m.s.sensor(0, 10); m.s.sensor(1, 10); m.s.sensor(2, 10);
  m.go(100); m.s.sensor(0, 100);                     // lan 1 ban; lan 2, 3 khong bi anh huong
  m.go(110); CHECK(m.on(0) && m.on(1) && m.on(2) && !m.on(3));
  m.go(600); CHECK(m.pulsesAre(1, 1, 1, 0, 0, 0) && m.s.armed);
  CHECK(m.s.second[0].count == 1 && m.s.second[1].count == 0 && m.s.second[2].count == 0);
  return 0;
}
static_assert(lanes_are_independent() == 0, "lanes_are_independent");

constexpr int silent_sensor_is_a_fault() {
  { Sim m;                                           // cam bien khoi 1 lan 1 khong bao gi
    for (uint32_t i = 0; i < 5; ++i) { m.at(long(i) * 10); CHECK(m.s.accept(i + 1, 1, 'D', i * 10)); }
    m.at(8039); CHECK(m.s.armed && m.s.silent[0] == 4 && m.s.first[0].count == 1);
    m.at(8040); CHECK(!m.s.armed && m.allOff() && m.s.silent[0] == 0); }      // SENSOR_SILENT_K1L1
  { Sim m;                                           // cam bien thay mot hat giua chung: dem lai tu 0
    for (uint32_t i = 0; i < 4; ++i) CHECK(m.s.accept(i + 1, 2, 'R', 0));
    m.at(8000); CHECK(m.s.armed && m.s.silent[1] == 4);
    m.at(8100); m.s.sensor(1, 8100);
    CHECK(m.s.silent[1] == 0);
    for (uint32_t i = 0; i < 4; ++i) CHECK(m.s.accept(i + 5, 2, 'R', 8100));
    m.at(16100); CHECK(m.s.armed && m.s.silent[1] == 4); }
  { Sim m;                                           // dem rieng tung cam bien
    for (uint32_t i = 0; i < 4; ++i) CHECK(m.s.accept(2 * i + 1, 1, 'R', 0) && m.s.accept(2 * i + 2, 3, 'R', 0));
    m.at(8001);
    CHECK(m.s.armed && m.s.silent[0] == 4 && m.s.silent[1] == 0 && m.s.silent[2] == 4 && m.s.silent[5] == 0); }
  { Sim m;                                           // cam bien khoi 2 lan 3 khong bao gi
    for (uint32_t i = 0; i < 5; ++i) {
      m.at(long(i) * 100); CHECK(m.s.accept(i + 1, 3, 'D', i * 100));
      m.at(long(i) * 100 + 50); m.s.sensor(2, i * 100 + 50);
    }
    CHECK(m.s.second[2].count == 5);
    m.at(15449); CHECK(m.s.armed && m.s.silent[5] == 4);
    m.at(15450); CHECK(!m.s.armed && m.allOff()); }                           // SENSOR_SILENT_K2L3
  { Sim m; m.s.silentLimit = 0;                      // 0 = tat gioi han
    for (uint32_t i = 0; i < 8; ++i) CHECK(m.s.accept(i + 1, 1, 'D', 0));
    m.at(8001); CHECK(m.s.armed && m.s.first[0].count == 0 && m.s.silent[0] == 8); }
  return 0;
}
static_assert(silent_sensor_is_a_fault() == 0, "silent_sensor_is_a_fault");

constexpr bool agesAre(const SorterCore3& s, uint32_t min0, uint32_t max0, uint32_t n0,
                       uint32_t min1, uint32_t max1, uint32_t n1) {
  return s.ageMin[0] == min0 && s.ageMax[0] == max0 && s.ageCount[0] == n0 &&
         s.ageMin[1] == min1 && s.ageMax[1] == max1 && s.ageCount[1] == n1;
}
constexpr int matched_ages_are_recorded() {
  Sim m;
  CHECK(agesAre(m.s, 0, 0, 0, 0, 0, 0));
  CHECK(m.s.accept(1, 1, 'R', 1000));
  m.s.sensor(0, 1300);                               // ITEM -> cam bien khoi 1: 300 ms
  m.s.sensor(3, 1800);                               // khoi 1 -> khoi 2: 500 ms
  CHECK(agesAre(m.s, 300, 300, 1, 500, 500, 1));
  CHECK(m.s.accept(2, 2, 'D', 2000));
  m.s.sensor(1, 2250); m.s.sensor(4, 2900);          // 250 ms va 650 ms
  CHECK(agesAre(m.s, 250, 300, 2, 500, 650, 2));
  m.s.sensor(2, 3000);                               // hat la o khoi 1: khong tinh
  CHECK(agesAre(m.s, 250, 300, 2, 500, 650, 2));
  m.s.sensor(5, 3400);                               // muc khong seq khop o khoi 2: 400 ms
  CHECK(agesAre(m.s, 250, 300, 2, 400, 650, 3));
  m.s.stop(); CHECK(agesAre(m.s, 250, 300, 2, 400, 650, 3));   // dung phien: giu nguyen
  m.s.arm(); CHECK(agesAre(m.s, 0, 0, 0, 0, 0, 0));            // phien moi: xoa
  CHECK(m.s.accept(1, 1, 'R', 0xFFFFFFF0U));                   // millis() quay vong
  m.s.sensor(0, 0x10);
  CHECK(m.s.ageMin[0] == 0x20 && m.s.ageMax[0] == 0x20 && m.s.ageCount[0] == 1);
  return 0;
}
static_assert(matched_ages_are_recorded() == 0, "matched_ages_are_recorded");

// Chuoi su kien ngau nhien (bo sinh so don gian, co dinh). Bat bien:
//   - khong cuon nao co dien qua thoi gian Danh (+ buoc thoi gian lon nhat);
//   - chua ARM thi khong con phat nao dang cho; sensor() khong bao gio tu bat ngo ra;
//   - sau stop() hay loi, ca 6 ngo ra deu OFF ngay.
constexpr int random_stream_never_holds_a_coil(bool strict, uint32_t seed, int count) {
  Sim m(strict);
  if (!strict) { m.s.firstMinAge = 150; m.s.secondMinAge = (seed & 1) ? 150 : 0; }
  uint32_t rnd = seed, seq = 0;
  long t = 0;
  long onSince[CHANNELS] = {0, 0, 0, 0, 0, 0};
  const int steps[6] = {1, 1, 1, 2, 5, 17};
  const char routes[4] = {'U', 'D', 'R', 'X'};
  for (int step = 0; step < count; ++step) {
    rnd = rnd * 1664525U + 1013904223U; t += steps[(rnd >> 16) % 6];
    bool before[CHANNELS] = {false, false, false, false, false, false};
    for (int ch = 0; ch < CHANNELS; ++ch) before[ch] = m.on(ch);
    const bool wasArmedTick = m.s.armed;
    m.tick(uint32_t(t));
    for (int ch = 0; ch < CHANNELS; ++ch) {
      if (m.on(ch) && !before[ch]) { onSince[ch] = t; CHECK(wasArmedTick); }   // tick() chi bat khi dang ARM
      if (m.on(ch)) CHECK(t - onSince[ch] < long(m.s.timing[ch].pulse) + 20);
    }
    rnd = rnd * 1664525U + 1013904223U; const uint32_t what = (rnd >> 16) % 100;
    rnd = rnd * 1664525U + 1013904223U; const uint32_t arg = rnd >> 16;
    if (what < 30 && m.s.armed) {
      m.s.accept(++seq, uint8_t(arg % 3 + 1), routes[(arg >> 4) % 4], uint32_t(t));
    } else if (what < 75) {
      const bool wasArmed = m.s.armed;
      for (int ch = 0; ch < CHANNELS; ++ch) before[ch] = m.on(ch);
      m.s.sensor(uint8_t(arg % 6), uint32_t(t));
      for (int ch = 0; ch < CHANNELS; ++ch) CHECK(before[ch] || !m.on(ch));
      if (wasArmed && !m.s.armed) CHECK(m.allOff());
    } else if (what < 78) {
      m.s.stop(); CHECK(m.allOff() && !m.s.armed);
    } else if (what < 83) {
      if (!m.s.armed) { m.s.arm(); CHECK(m.allOff()); }
    } else if (what < 88) {
      const int ch = int(arg % 6);
      const bool was = m.on(ch);
      const bool ok = m.manual(uint8_t(ch), uint32_t(t));
      CHECK(!(ok && m.s.armed));
      if (ok) { CHECK(!was); onSince[ch] = t; }
    }
    if (!m.s.armed) for (int ch = 0; ch < CHANNELS; ++ch) CHECK(m.s.channels[ch].shots.count == 0);
  }
  m.s.stop();
  CHECK(m.allOff());
  return 0;
}
static_assert(random_stream_never_holds_a_coil(false, 20261009U, 4000) == 0, "random stream, policy A");
static_assert(random_stream_never_holds_a_coil(false, 12345U, 4000) == 0, "random stream, policy A, seed 2");
static_assert(random_stream_never_holds_a_coil(true, 20261009U, 4000) == 0, "random stream, policy B");

int main() { return 0; }
