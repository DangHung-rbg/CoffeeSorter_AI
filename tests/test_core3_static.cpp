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
// HAI KE HOACH PHAN LOAI: Sim(strict, armed, ripe). ripe = false (mac dinh cua Sim) = KE HOACH CU, khoi 2
// danh D / X: 17 tinh huong viet truoc 09/10/2026 chay o ke hoach nay va khong bi sua. ripe = true = KE HOACH
// MOI, khoi 2 chi danh R: cac ham ripe_* o cuoi file, va 11 ham khong phu thuoc ke hoach chay lai lan nua.
// Ba ham ripe_limit_* ghi lai cac GIOI HAN da biet cua ke hoach moi (hat khong chin bi danh vao thung hat chin
// khi thu tu trong lan bi lech), chay tren chinh file .h that.
#include "../firmware/CoffeeSorter_ESP32_3Lan/sorter_core3.h"

#define CHECK(c) do { if (!(c)) return __LINE__; } while (0)

// Mac dinh cua core (khi sketch khong gan gi) la KE HOACH MOI, chinh sach A.
static_assert(SorterCore3().block2HitsRipe && !SorterCore3().strict, "core defaults: new plan, policy A");

struct Sim {
  SorterCore3 s;
  long clock = -1;
  int pulses[CHANNELS] = {0, 0, 0, 0, 0, 0};
  constexpr Sim(bool strict = false, bool armed = true, bool ripe = false) {
    s.strict = strict;
    s.block2HitsRipe = ripe;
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

constexpr int timing_exact(bool ripe = false) {
  Sim m(false, true, ripe);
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

constexpr int stop_turns_everything_off(bool ripe = false) {
  Sim m(false, true, ripe);
  CHECK(m.s.accept(1, 1, 'U', 0) && m.s.accept(2, 2, 'D', 0));
  m.s.sensor(0, 10); m.s.sensor(1, 10);
  m.tick(110); CHECK(m.on(0));
  m.s.stop();
  CHECK(m.allOff() && !m.s.armed);
  CHECK(!m.s.first[0].count && !m.s.second[1].count && !m.s.channels[0].shots.count);
  m.tick(5000); CHECK(m.allOff());
  m.s.sensor(0, 5000); m.tick(5200); CHECK(m.allOff() && m.pulses[0] == 1);   // chua ARM: cam bien khong kich gi
  CHECK(!m.s.accept(3, 1, 'U', 5200));
  Sim n(false, true, ripe);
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

constexpr int rollover(bool ripe = false) {
  const uint32_t start = 0xFFFFFFF0U;
  { Sim m(false, true, ripe);
    CHECK(m.s.accept(1, 1, 'U', start));
    m.s.sensor(0, start);
    m.tick(start + 99U); CHECK(!m.on(0));
    m.tick(start + 100U); CHECK(m.on(0));
    m.tick(start + 180U); CHECK(!m.on(0)); }
  { Sim m(false, true, ripe); m.s.firstMinAge = 500;
    CHECK(m.s.accept(1, 1, 'R', start));
    m.s.sensor(0, start + 100U);                     // qua som -> hat la
    CHECK(m.s.first[0].count == 1 && m.s.second[0].count == 1 && m.s.second[0].front().seq == 0);
    m.s.sensor(0, start + 600U);                     // du tuoi -> khop
    CHECK(m.s.first[0].count == 0 && m.s.second[0].count == 2); }
  { Sim m(false, true, ripe);
    CHECK(m.s.accept(1, 1, 'R', start));
    m.tick(start + 7999U); CHECK(m.s.first[0].count == 1);
    m.tick(start + 8000U); CHECK(m.s.first[0].count == 0 && m.s.armed); }
  return 0;
}
static_assert(rollover() == 0, "rollover");

constexpr int queue_overflows_are_faults(bool ripe = false) {
  for (int strict = 0; strict < 2; ++strict) {
    Sim m(strict != 0, true, ripe);
    for (uint32_t i = 1; i <= 32; ++i) CHECK(m.s.accept(i, 1, 'R', 0));
    CHECK(!m.s.accept(33, 1, 'R', 0));
    CHECK(!m.s.armed && m.allOff());                 // QUEUE1_FULL
  }
  Sim m(false, true, ripe);                                             // cam bien khoi 1 nhay khi khong co ITEM
  for (int i = 0; i < 32; ++i) { m.go(i * 40); m.s.sensor(0, uint32_t(i * 40)); CHECK(m.s.armed); }
  m.go(32 * 40); m.s.sensor(0, 32 * 40);
  CHECK(!m.s.armed && m.allOff());                   // QUEUE2_FULL
  return 0;
}
static_assert(queue_overflows_are_faults() == 0, "queue_overflows_are_faults");

constexpr int lane4_and_bad_input_refused(bool ripe = false) {
  Sim m(false, true, ripe);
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

constexpr int expiry(bool ripe = false) {
  { Sim m(false, true, ripe);
    CHECK(m.s.accept(1, 1, 'D', 0));                 // ITEM ao
    m.at(7999); CHECK(m.s.first[0].count == 1);
    m.at(8000); CHECK(m.s.first[0].count == 0 && m.s.armed);
    m.at(9000); CHECK(m.s.accept(2, 1, 'U', 9000));
    m.at(9100); m.s.sensor(0, 9100);
    m.go(9700); CHECK(m.pulses[0] == 1 && m.s.armed); }
  { Sim m(false, true, ripe);
    CHECK(m.s.accept(1, 2, 'R', 0));
    m.go(100); m.s.sensor(1, 100);
    m.go(200); m.s.sensor(1, 200);                   // hat la o khoi 1
    CHECK(m.s.second[1].count == 2);
    m.at(15099); CHECK(m.s.second[1].count == 2);
    m.at(15100); CHECK(m.s.second[1].count == 1);
    m.at(15200); CHECK(m.s.second[1].count == 0 && m.s.armed);
    m.go(15800); CHECK(m.pulsesAre(0, 0, 0, 0, 0, 0)); }
  { Sim m(false, true, ripe); m.s.firstMaxAge = 2000;                   // hai hat dinh nhau: ITEM thua het han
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

constexpr int manual_test_only_when_disarmed(bool ripe = false) {
  Sim m(false, false, ripe);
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

constexpr int lanes_are_independent(bool ripe = false) {
  Sim m(false, true, ripe);
  CHECK(m.s.accept(1, 1, 'U', 0) && m.s.accept(2, 2, 'U', 0) && m.s.accept(3, 3, 'U', 0) && m.s.accept(4, 1, 'U', 0));
  m.go(10); m.s.sensor(0, 10); m.s.sensor(1, 10); m.s.sensor(2, 10);
  m.go(100); m.s.sensor(0, 100);                     // lan 1 ban; lan 2, 3 khong bi anh huong
  m.go(110); CHECK(m.on(0) && m.on(1) && m.on(2) && !m.on(3));
  m.go(600); CHECK(m.pulsesAre(1, 1, 1, 0, 0, 0) && m.s.armed);
  CHECK(m.s.second[0].count == 1 && m.s.second[1].count == 0 && m.s.second[2].count == 0);
  return 0;
}
static_assert(lanes_are_independent() == 0, "lanes_are_independent");

constexpr int silent_sensor_is_a_fault(bool ripe = false) {
  { Sim m(false, true, ripe);                                           // cam bien khoi 1 lan 1 khong bao gi
    for (uint32_t i = 0; i < 5; ++i) { m.at(long(i) * 10); CHECK(m.s.accept(i + 1, 1, 'D', i * 10)); }
    m.at(8039); CHECK(m.s.armed && m.s.silent[0] == 4 && m.s.first[0].count == 1);
    m.at(8040); CHECK(!m.s.armed && m.allOff() && m.s.silent[0] == 0); }      // SENSOR_SILENT_K1L1
  { Sim m(false, true, ripe);                                           // cam bien thay mot hat giua chung: dem lai tu 0
    for (uint32_t i = 0; i < 4; ++i) CHECK(m.s.accept(i + 1, 2, 'R', 0));
    m.at(8000); CHECK(m.s.armed && m.s.silent[1] == 4);
    m.at(8100); m.s.sensor(1, 8100);
    CHECK(m.s.silent[1] == 0);
    for (uint32_t i = 0; i < 4; ++i) CHECK(m.s.accept(i + 5, 2, 'R', 8100));
    m.at(16100); CHECK(m.s.armed && m.s.silent[1] == 4); }
  { Sim m(false, true, ripe);                                           // dem rieng tung cam bien
    for (uint32_t i = 0; i < 4; ++i) CHECK(m.s.accept(2 * i + 1, 1, 'R', 0) && m.s.accept(2 * i + 2, 3, 'R', 0));
    m.at(8001);
    CHECK(m.s.armed && m.s.silent[0] == 4 && m.s.silent[1] == 0 && m.s.silent[2] == 4 && m.s.silent[5] == 0); }
  { Sim m(false, true, ripe);                                           // cam bien khoi 2 lan 3 khong bao gi
    for (uint32_t i = 0; i < 5; ++i) {
      m.at(long(i) * 100); CHECK(m.s.accept(i + 1, 3, 'D', i * 100));
      m.at(long(i) * 100 + 50); m.s.sensor(2, i * 100 + 50);
    }
    CHECK(m.s.second[2].count == 5);
    m.at(15449); CHECK(m.s.armed && m.s.silent[5] == 4);
    m.at(15450); CHECK(!m.s.armed && m.allOff()); }                           // SENSOR_SILENT_K2L3
  { Sim m(false, true, ripe); m.s.silentLimit = 0;                      // 0 = tat gioi han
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
constexpr int matched_ages_are_recorded(bool ripe = false) {
  Sim m(false, true, ripe);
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
constexpr int random_stream_never_holds_a_coil(bool strict, uint32_t seed, int count, bool ripe = false) {
  Sim m(strict, true, ripe);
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

// =====================================================================================
// KE HOACH MOI (block2HitsRipe = true): khoi 2 CHI danh hat ma AI da bao la CHIN (R).
// Sim(strict, armed, true). Cac ham duoi day la ban "nhin trang thai" cua cac ham ripe_* trong
// tests/test_core3.cpp. Bat bien can giu: khoi 2 khong bao gio hen phat danh cho mot hat khong co
// lenh R cua AI.
// =====================================================================================
constexpr int ripe_all_routes_all_lanes() {
  Sim m(false, true, true);
  uint32_t seq = 1, tm = 0;
  const char routes[4] = {'U', 'D', 'R', 'X'};
  for (uint8_t lane = 1; lane <= LANES; ++lane) {
    for (char r : routes) {
      CHECK(m.s.accept(seq, lane, r, tm));
      CHECK(m.s.accept(seq, lane, r, tm));           // ACK lap lai
      CHECK(m.s.first[lane - 1].count == 1);
      m.s.sensor(lane - 1, tm + 10);
      if (r != 'U') m.s.sensor(LANES + lane - 1, tm + 20);
      // Ngay sau cam bien khoi 2: chi hat R moi co phat dang cho, va phat do mang dung seq cua no.
      const Ring<Shot, 8>& shots = m.s.channels[LANES + lane - 1].shots;
      CHECK(shots.count == (r == 'R' ? 1U : 0U));
      if (r == 'R') CHECK(shots.data[shots.head].seq == seq);
      m.tick(tm + 120);
      m.tick(tm + 200);
      m.tick(tm + 501);
      CHECK(m.s.armed);
      ++seq;
      tm += 600;
    }
    CHECK(m.pulses[lane - 1] == 1);                  // khoi 1: chi U
    CHECK(m.pulses[LANES + lane - 1] == 1);          // khoi 2: chi R
  }
  CHECK(m.allOff() && m.noteTotal() == 0);
  for (int lane = 0; lane < LANES; ++lane) CHECK(m.s.first[lane].count == 0 && m.s.second[lane].count == 0);
  return 0;
}
static_assert(ripe_all_routes_all_lanes() == 0, "ripe_all_routes_all_lanes");

constexpr int ripe_unknown_fruit() {
  { Sim m(false, true, true);                        // khoi 1, khong co ITEM
    m.go(100); m.s.sensor(0, 100);
    CHECK(m.s.armed && m.allOff() && m.s.noteCount[NOTE_NOITEM][0] == 1);
    CHECK(m.s.second[0].count == 1 && m.s.second[0].front().seq == 0 && m.s.second[0].front().route == 'X');
    m.go(400); CHECK(m.pulsesAre(0, 0, 0, 0, 0, 0)); // khoi 1 khong danh
    m.go(600); m.s.sensor(3, 600);                   // toi khoi 2: lay dung muc cua no, KHONG bi danh
    CHECK(m.noteTotal() == 0 && m.s.second[0].count == 0 && m.s.channels[3].shots.count == 0);
    m.go(1100);
    CHECK(m.pulsesAre(0, 0, 0, 0, 0, 0) && m.allOff() && m.s.armed); }
  { Sim m(false, true, true);                        // hat la A di truoc hat chin B: chi B bi danh
    m.go(100); m.s.sensor(0, 100);
    m.go(150); CHECK(m.s.accept(1, 1, 'R', 150));
    m.go(300); m.s.sensor(0, 300);
    CHECK(m.s.second[0].count == 2);
    m.go(700); m.s.sensor(3, 700);                   // A o khoi 2
    CHECK(m.s.channels[3].shots.count == 0);
    m.go(899); CHECK(m.pulsesAre(0, 0, 0, 0, 0, 0));
    m.go(900); m.s.sensor(3, 900);                   // B o khoi 2
    CHECK(m.s.channels[3].shots.count == 1 && m.s.channels[3].shots.front().seq == 1);
    m.go(999); CHECK(!m.on(3));
    m.go(1000); CHECK(m.on(3));
    m.go(1500); CHECK(m.pulsesAre(0, 0, 0, 1, 0, 0) && m.s.armed && m.allOff()); }
  { Sim m(false, true, true);                        // khoi 2, khong co gi dang cho: KHONG danh
    m.go(50); m.s.sensor(4, 50);
    CHECK(m.s.noteCount[NOTE_NOITEM][4] == 1 && m.s.channels[4].shots.count == 0);
    m.go(600); CHECK(m.pulsesAre(0, 0, 0, 0, 0, 0) && m.allOff() && m.s.armed); }
  { Sim m(false, true, true);                        // cam bien khoi 2 lan 3 nhay 40 lan: khong phat nao
    for (int i = 0; i < 40; ++i) { m.go(i * 5); m.s.sensor(5, uint32_t(i * 5)); CHECK(m.s.channels[5].shots.count == 0); }
    CHECK(m.s.noteCount[NOTE_NOITEM][5] == 39 && m.s.noteCount[NOTE_BUSY][5] == 0);
    m.go(1200); CHECK(m.s.armed && m.pulsesAre(0, 0, 0, 0, 0, 0) && m.noteTotal() == 0);
    CHECK(m.s.accept(1, 3, 'R', 1200));              // hat chin ke tiep van bi danh dung gio
    m.go(1300); m.s.sensor(2, 1300);
    m.go(2000); m.s.sensor(5, 2000);
    m.go(2099); CHECK(!m.on(5));
    m.go(2100); CHECK(m.on(5));
    m.go(2180); CHECK(!m.on(5) && m.pulsesAre(0, 0, 0, 0, 0, 1)); }
  { Sim m(false, true, true);                        // khoi 1 da danh ma hat U van toi khoi 2: KHONG danh
    CHECK(m.s.accept(1, 1, 'U', 0));
    m.go(10); m.s.sensor(0, 10);
    m.go(500); CHECK(m.pulses[0] == 1 && m.s.second[0].count == 0);
    m.go(900); m.s.sensor(3, 900);
    CHECK(m.s.noteCount[NOTE_NOITEM][3] == 1 && m.s.channels[3].shots.count == 0);
    m.go(1500); CHECK(m.pulsesAre(1, 0, 0, 0, 0, 0) && m.s.armed); }
  { Sim m(false, true, true); m.s.secondMinAge = 400; // hat xanh danh hut, hat chin B di ngay sau; da dat MIN
    CHECK(m.s.accept(1, 1, 'U', 0) && m.s.accept(2, 1, 'R', 0));
    m.go(10); m.s.sensor(0, 10);
    m.go(400); m.s.sensor(0, 400);                   // B qua khoi 1
    m.go(600); m.s.sensor(3, 600);                   // hat xanh o khoi 2: muc cua B moi 200 ms -> EARLY
    CHECK(m.s.second[0].count == 1 && m.s.channels[3].shots.count == 0 && m.s.noteCount[NOTE_EARLY][3] == 1);
    m.go(1000); m.s.sensor(3, 1000);                 // B o khoi 2: khop
    CHECK(m.s.channels[3].shots.count == 1 && m.s.channels[3].shots.front().seq == 2);
    m.go(1600); CHECK(m.pulsesAre(1, 0, 0, 1, 0, 0) && m.s.armed); }
  // (B o day di sau 390 ms tren doan 590 ms voi MIN = 400. B di sau GAN hon (thoi gian di - MIN) thi hat xanh van
  //  bi danh: xem ripe_limit_missed_green_with_close_ripe_follower() ben duoi.)
  return 0;
}
static_assert(ripe_unknown_fruit() == 0, "ripe_unknown_fruit");

constexpr int ripe_early_entry() {
  { Sim m(false, true, true); m.s.secondMinAge = 400; // B (R) da qua khoi 1; hat la A toi khoi 2 truoc
    CHECK(m.s.accept(1, 1, 'R', 0));
    m.go(100); m.s.sensor(0, 100);
    m.go(300); m.s.sensor(3, 300);
    CHECK(m.s.second[0].count == 1 && m.s.noteCount[NOTE_EARLY][3] == 1 && m.s.channels[3].shots.count == 0);
    m.go(699); CHECK(m.pulsesAre(0, 0, 0, 0, 0, 0)); // A KHONG bi danh
    m.go(700); m.s.sensor(3, 700);                   // B khop, R bi danh
    CHECK(m.s.channels[3].shots.count == 1 && m.s.channels[3].shots.front().seq == 1);
    m.go(1300); CHECK(m.pulsesAre(0, 0, 0, 1, 0, 0) && m.s.second[0].count == 0 && m.s.armed); }
  { Sim m(false, true, true);                        // GIOI HAN DA BIET, MinAge = 0: A lay nham muc R cua B
    CHECK(m.s.accept(1, 1, 'R', 0));
    m.go(100); m.s.sensor(0, 100);
    m.go(300); m.s.sensor(3, 300);
    CHECK(m.s.second[0].count == 0 && m.s.channels[3].shots.count == 1);   // A bi hen danh nhu hat chin
    m.go(700); m.s.sensor(3, 700);                   // B thanh hat la: khong danh
    CHECK(m.s.noteCount[NOTE_NOITEM][3] == 1);
    m.go(1300); CHECK(m.pulsesAre(0, 0, 0, 1, 0, 0)); }
  return 0;
}
static_assert(ripe_early_entry() == 0, "ripe_early_entry");

constexpr int ripe_expiry() {
  { Sim m(false, true, true);                        // lenh R ma hat khong toi khoi 1
    CHECK(m.s.accept(1, 1, 'R', 0));
    m.at(7999); CHECK(m.s.first[0].count == 1);
    m.at(8000); CHECK(m.s.first[0].count == 0 && m.s.armed);
    m.at(9000); CHECK(m.s.accept(2, 1, 'R', 9000));
    m.at(9100); m.s.sensor(0, 9100);
    m.at(9500); m.s.sensor(3, 9500);
    m.go(10100); CHECK(m.pulsesAre(0, 0, 0, 1, 0, 0) && m.s.armed && m.noteTotal() == 0); }
  { Sim m(false, true, true);                        // hat chin qua khoi 1 roi khong toi khoi 2
    CHECK(m.s.accept(1, 2, 'R', 0));
    m.go(100); m.s.sensor(1, 100);
    m.go(200); m.s.sensor(1, 200);                   // hat la o khoi 1
    CHECK(m.s.second[1].count == 2);
    m.at(15099); CHECK(m.s.second[1].count == 2);
    m.at(15100); CHECK(m.s.second[1].count == 1);
    m.at(15200); CHECK(m.s.second[1].count == 0 && m.s.armed);
    m.go(15800); CHECK(m.pulsesAre(0, 0, 0, 0, 0, 0)); }
  { Sim m(false, true, true);                        // cam bien khoi 2 lan 3 hong: 5 hat chin khong toi
    for (uint32_t i = 0; i < 5; ++i) {
      m.at(long(i) * 100); CHECK(m.s.accept(i + 1, 3, 'R', i * 100));
      m.at(long(i) * 100 + 50); m.s.sensor(2, i * 100 + 50);
    }
    CHECK(m.s.second[2].count == 5);
    m.at(15449); CHECK(m.s.armed && m.s.silent[5] == 4);
    m.at(15450); CHECK(!m.s.armed && m.allOff() && m.pulsesAre(0, 0, 0, 0, 0, 0)); }   // SENSOR_SILENT_K2L3
  { Sim m(false, true, true); m.s.firstMaxAge = 2000; // hai hat dinh nhau (U, R): ITEM thua cua R het han
    CHECK(m.s.accept(1, 1, 'U', 0) && m.s.accept(2, 1, 'R', 0));
    m.go(100); m.s.sensor(0, 100);
    m.at(1999); CHECK(m.s.first[0].count == 1);
    m.at(2000); CHECK(m.s.first[0].count == 0);
    m.at(3000); CHECK(m.s.accept(3, 1, 'D', 3000));
    m.at(3100); m.s.sensor(0, 3100);
    CHECK(m.s.second[0].count == 1 && m.s.second[0].front().seq == 3);
    m.at(3500); m.s.sensor(3, 3500);
    CHECK(m.s.channels[3].shots.count == 0);         // hat D khong bi danh
    m.go(4000); CHECK(m.pulsesAre(1, 0, 0, 0, 0, 0) && m.s.armed); }
  { Sim m(false, true, true);                        // GIOI HAN DA BIET, MAX mac dinh: hat D lay ITEM thua cua R
    CHECK(m.s.accept(1, 1, 'U', 0) && m.s.accept(2, 1, 'R', 0));
    m.go(100); m.s.sensor(0, 100);
    m.at(3000); CHECK(m.s.accept(3, 1, 'D', 3000));
    m.at(3100); m.s.sensor(0, 3100);
    CHECK(m.s.second[0].count == 1 && m.s.second[0].front().seq == 2);
    m.at(3500); m.s.sensor(3, 3500);
    m.go(4000); CHECK(m.pulsesAre(1, 0, 0, 1, 0, 0)); }                   // hat D bi danh vao hat chin
  return 0;
}
static_assert(ripe_expiry() == 0, "ripe_expiry");

constexpr int ripe_busy_solenoid() {
  { Sim m(false, true, true);                        // khoi 1 ban: hat U di tiep, khoi 2 KHONG danh no
    CHECK(m.s.accept(1, 1, 'U', 0) && m.s.accept(2, 1, 'U', 0));
    m.go(10); m.s.sensor(0, 10);
    m.go(200); m.s.sensor(0, 200);                   // 190 ms < 80 + 300
    CHECK(m.s.second[0].count == 1 && m.s.second[0].front().seq == 2 && m.s.second[0].front().route == 'U');
    m.go(900); CHECK(m.pulsesAre(1, 0, 0, 0, 0, 0) && m.s.armed);
    m.go(1000); m.s.sensor(3, 1000);
    CHECK(m.s.second[0].count == 0 && m.s.channels[3].shots.count == 0);
    m.go(1500); CHECK(m.pulsesAre(1, 0, 0, 0, 0, 0) && m.noteTotal() == 0); }
  { Sim m(false, true, true);                        // khoi 2 ban: hat chin thu hai chay toi cuoi bang
    CHECK(m.s.accept(1, 2, 'R', 0) && m.s.accept(2, 2, 'R', 0));
    m.go(10); m.s.sensor(1, 10);
    m.go(110); m.s.sensor(1, 110);
    m.go(500); m.s.sensor(4, 500);
    m.go(600); m.s.sensor(4, 600);                   // 100 ms sau: solenoid khoi 2 con ban
    CHECK(m.s.channels[4].shots.count == 0 && m.s.second[1].count == 0);
    m.go(1200); CHECK(m.pulsesAre(0, 0, 0, 0, 1, 0) && m.s.armed && m.noteTotal() == 0); }
  { Sim m(false, true, true);                        // dung nguong pulse + rest o khoi 2
    CHECK(m.s.accept(1, 2, 'R', 0) && m.s.accept(2, 2, 'R', 0) && m.s.accept(3, 2, 'R', 0));
    m.go(10); m.s.sensor(1, 10);
    m.go(60); m.s.sensor(1, 60);
    m.go(110); m.s.sensor(1, 110);
    m.go(500); m.s.sensor(4, 500);
    m.go(879); m.s.sensor(4, 879);                   // 379 ms -> bo
    CHECK(m.s.channels[4].shots.count == 0);
    m.go(880); m.s.sensor(4, 880);                   // 380 ms -> nhan
    CHECK(m.s.channels[4].shots.count == 1 && m.s.channels[4].shots.front().seq == 3);
    m.go(1500); CHECK(m.pulsesAre(0, 0, 0, 0, 2, 0) && m.s.armed && m.allOff()); }
  { Sim m(false, true, true);                        // D va X di qua khoi 2 luc solenoid dang danh hat chin
    CHECK(m.s.accept(1, 1, 'R', 0) && m.s.accept(2, 1, 'D', 0) && m.s.accept(3, 1, 'X', 0));
    m.go(10); m.s.sensor(0, 10);
    m.go(60); m.s.sensor(0, 60);
    m.go(110); m.s.sensor(0, 110);
    m.go(500); m.s.sensor(3, 500);
    m.go(550); m.s.sensor(3, 550);
    m.go(600); m.s.sensor(3, 600);
    CHECK(m.s.second[0].count == 0 && m.s.channels[3].shots.count == 0 && m.on(3));
    m.go(1200); CHECK(m.pulsesAre(0, 0, 0, 1, 0, 0) && m.noteTotal() == 0 && m.s.armed); }
  return 0;
}
static_assert(ripe_busy_solenoid() == 0, "ripe_busy_solenoid");

constexpr int ripe_policy_b() {
  { Sim m(true, true, true); m.s.sensor(3, 0); CHECK(!m.s.armed && m.s.channels[3].shots.count == 0); }   // UNMATCHED_SENSOR2
  { Sim m(true, true, true); m.s.sensor(0, 0); CHECK(!m.s.armed); }                                      // UNMATCHED_SENSOR1
  { Sim m(true, true, true);                                                                              // PULSE_OVERLAP o khoi 2
    CHECK(m.s.accept(1, 1, 'R', 0) && m.s.accept(2, 1, 'R', 0));
    m.s.sensor(0, 0); m.s.sensor(0, 0); m.s.sensor(3, 0); m.s.sensor(3, 0);
    m.tick(100); CHECK(m.s.armed && m.on(3));
    m.tick(101); CHECK(!m.s.armed && m.allOff()); }
  { Sim m(true, true, true); CHECK(m.s.accept(1, 1, 'R', 0)); m.tick(7999); CHECK(m.s.armed); m.tick(8000); CHECK(!m.s.armed); }   // STALE_QUEUE
  { Sim m(true, true, true); CHECK(m.s.accept(1, 1, 'R', 0)); m.s.sensor(0, 8000); CHECK(!m.s.armed); }  // STALE_ITEM
  { Sim m(true, true, true);                                                                              // moi thu khop: khoi 2 chi danh R
    uint32_t seq = 1, tm = 0;
    const char routes[4] = {'U', 'D', 'R', 'X'};
    for (char r : routes) {
      CHECK(m.s.accept(seq, 2, r, tm));
      m.s.sensor(1, tm + 10);
      if (r != 'U') m.s.sensor(4, tm + 20);
      CHECK(m.s.channels[4].shots.count == (r == 'R' ? 1U : 0U));
      m.tick(tm + 120); m.tick(tm + 200); m.tick(tm + 501);
      ++seq;
      tm += 600;
    }
    CHECK(m.s.armed && m.pulsesAre(0, 1, 0, 0, 1, 0) && m.noteTotal() == 0); }
  return 0;
}
static_assert(ripe_policy_b() == 0, "ripe_policy_b");

// Hat xanh ma khoi 1 da bo phat (muc 'U' con sot) di qua khoi 2: KHONG bi danh va KHONG co dong EVENT nao cua khoi 2
// (ke ca PASS), de trong app lenh do dung o "block1_SKIP" chu khong bi tinh la da giao dung cho.
// Ham event duoi day chay duoc luc bien dich vi no khong ghi gi ra ngoai: no chi lam HONG phep tinh (goi mot ham
// khong constexpr -> loi bien dich mang ten ham do) khi core bao mot dong EVENT cua khoi 2.
void EVENT_cua_khoi_2_khong_duoc_co_o_day();
constexpr void noEventAtBlock2(uint32_t, uint8_t stage, const char*) {
  if (stage == 2) EVENT_cua_khoi_2_khong_duoc_co_o_day();
}
constexpr int ripe_leftover_green_reports_nothing_at_block2() {
  Sim m(false, true, true);
  m.s.event = noEventAtBlock2;
  CHECK(m.s.accept(1, 1, 'U', 0) && m.s.accept(2, 1, 'U', 0));
  m.go(10); m.s.sensor(0, 10);                       // phat 1 (EVENT khoi 1: duoc phep)
  m.go(200); m.s.sensor(0, 200);                     // khoi 1 bo phat thu hai: hat xanh 2 di tiep voi nhom 'U'
  CHECK(m.s.second[0].count == 1 && m.s.second[0].front().seq == 2 && m.s.second[0].front().route == 'U');
  m.go(1000); m.s.sensor(3, 1000);                   // toi khoi 2: khong phat, khong EVENT
  CHECK(m.s.second[0].count == 0 && m.s.channels[3].shots.count == 0);
  m.go(1500); CHECK(m.pulsesAre(1, 0, 0, 0, 0, 0) && m.s.armed && m.noteTotal() == 0);
  return 0;
}
static_assert(ripe_leftover_green_reports_nothing_at_block2() == 0, "ripe_leftover_green_reports_nothing_at_block2");

// Doi chung cua "bay" tren: hat LOAI (D) va hat CHUA CHAC (X) di qua khoi 2 thi core PHAI bao PASS, tuc la voi
// noEventAtBlock2 phep tinh phai HONG. Chi im lang voi muc 'U' con sot, khong im lang voi nhom khac.
constexpr int reject_passing_block2_with_the_event_trap(char route) {
  Sim m(false, true, true);
  m.s.event = noEventAtBlock2;
  CHECK(m.s.accept(1, 1, route, 0));
  m.go(10); m.s.sensor(0, 10);                       // khoi 1: PASS (duoc phep)
  m.go(1000); m.s.sensor(3, 1000);                   // khoi 2: PASS -> bay sap
  return 0;
}
constexpr int reject_D_passing_block2_with_the_event_trap() { return reject_passing_block2_with_the_event_trap('D'); }
constexpr int reject_X_passing_block2_with_the_event_trap() { return reject_passing_block2_with_the_event_trap('X'); }
#if __cplusplus >= 202002L
// runsToTheEnd<f> = "f() chay het duoc luc bien dich" (can C++20: lenh -std=gnu++2b o dau file; voi -std=c++17
// phan doi chung nay bi bo qua, cac static_assert khac van chay).
template<int> struct ConstantProbe {};
template<int (*F)()> constexpr bool runsToTheEnd = requires { typename ConstantProbe<F()>; };
static_assert(runsToTheEnd<ripe_leftover_green_reports_nothing_at_block2>, "the trap itself must not fire for a leftover U");
static_assert(!runsToTheEnd<reject_D_passing_block2_with_the_event_trap>, "a D entry passing block 2 must report PASS");
static_assert(!runsToTheEnd<reject_X_passing_block2_with_the_event_trap>, "an X entry passing block 2 must report PASS");
#endif

// ---- GIOI HAN DA BIET cua ke hoach moi (review 09/10/2026), chay tren file .h THAT. Core chi bao dam "moi phat o
// khoi 2 thuoc ve mot LENH R"; hat va lenh duoc ghep theo THU TU trong lan. Ba ham duoi day ghi lai dung dau vao lam
// mot hat KHONG chin bi danh vao thung hat chin, va MIN / MAX giup duoc toi dau (ban co dong EVENT / NOTE nam trong
// tests/test_core3.cpp, cung ten).
constexpr int ripe_limit_stranger_ahead_of_ripe() {
  { Sim m(false, true, true);                        // MIN / MAX mac dinh: hat la di truoc hat chin 300 ms
    CHECK(m.s.accept(1, 1, 'R', 0));
    m.at(2700); m.s.sensor(0, 2700);                 // hat la o khoi 1: lay ITEM R
    CHECK(m.s.second[0].count == 1 && m.s.second[0].front().seq == 1 && m.s.second[0].front().route == 'R');
    m.at(3000); m.s.sensor(0, 3000);                 // hat chin o khoi 1: khong con ITEM -> muc khong seq
    CHECK(m.s.second[0].count == 2 && m.s.noteCount[NOTE_NOITEM][0] == 1);
    m.at(4700); m.s.sensor(3, 4700);                 // hat la o khoi 2
    CHECK(m.s.channels[3].shots.count == 1 && m.s.channels[3].shots.front().seq == 1);
    m.go(4799); CHECK(!m.on(3));
    m.go(4800); CHECK(m.on(3));                      // solenoid K2L1 danh HAT LA
    m.go(5000); m.s.sensor(3, 5000);                 // hat chin o khoi 2: muc khong seq, khong danh
    CHECK(m.s.channels[3].shots.count == 0 && m.s.second[0].count == 0);
    m.go(6000); CHECK(m.pulsesAre(0, 0, 0, 1, 0, 0) && m.s.armed && m.allOff()); }
  { Sim m(false, true, true);                        // da dat MIN / MAX; hat la di truoc 1000 ms -> EARLY
    m.s.firstMinAge = 2100; m.s.firstMaxAge = 3900; m.s.secondMinAge = 1400; m.s.secondMaxAge = 2600;
    CHECK(m.s.accept(1, 1, 'R', 0));
    m.at(2000); m.s.sensor(0, 2000);
    CHECK(m.s.first[0].count == 1 && m.s.noteCount[NOTE_EARLY][0] == 1 && m.s.second[0].front().seq == 0);
    m.at(3000); m.s.sensor(0, 3000);                 // hat chin lay dung ITEM cua no
    CHECK(m.s.first[0].count == 0 && m.s.second[0].count == 2);
    m.at(4000); m.s.sensor(3, 4000);                 // hat la o khoi 2: khong danh
    CHECK(m.s.channels[3].shots.count == 0 && m.s.second[0].count == 1);
    m.at(5000); CHECK(m.pulsesAre(0, 0, 0, 0, 0, 0));
    m.s.sensor(3, 5000);                             // hat chin o khoi 2
    CHECK(m.s.channels[3].shots.count == 1 && m.s.channels[3].shots.front().seq == 1);
    m.go(5099); CHECK(!m.on(3));
    m.go(5100); CHECK(m.on(3));
    m.go(6000); CHECK(m.pulsesAre(0, 0, 0, 1, 0, 0) && m.s.armed); }
  { Sim m(false, true, true);                        // da dat MIN / MAX; hat la di truoc 300 ms: VAN lay nham
    m.s.firstMinAge = 2100; m.s.firstMaxAge = 3900; m.s.secondMinAge = 1400; m.s.secondMaxAge = 2600;
    CHECK(m.s.accept(1, 1, 'R', 0));
    m.at(2700); m.s.sensor(0, 2700);
    m.at(3000); m.s.sensor(0, 3000);
    m.at(4700); m.s.sensor(3, 4700);
    CHECK(m.s.channels[3].shots.count == 1 && m.s.channels[3].shots.front().seq == 1);
    m.go(4800); CHECK(m.on(3));                      // hat la bi danh nhu hat chin
    m.go(5000); m.s.sensor(3, 5000);
    m.go(6000); CHECK(m.pulsesAre(0, 0, 0, 1, 0, 0) && m.s.armed); }
  { Sim m(true, true, true);                         // chinh sach B: hat la gap ITEM dang cho = khop, KHONG loi
    CHECK(m.s.accept(1, 1, 'R', 0));
    m.at(2500); CHECK(m.s.accept(2, 1, 'D', 2500));
    m.at(2700); m.s.sensor(0, 2700);
    m.at(3000); m.s.sensor(0, 3000);
    CHECK(m.s.armed);
    m.at(4700); m.s.sensor(3, 4700);
    m.go(4800); CHECK(m.on(3) && m.s.armed);         // hat la bi danh nhu hat chin
    m.go(5000); m.s.sensor(3, 5000);                 // hat chin: muc D -> di qua
    CHECK(m.s.armed && m.s.channels[3].shots.count == 0);
    m.go(5500); m.s.sensor(0, 5500);                 // hat loai toi khoi 1: hang doi trong -> UNMATCHED_SENSOR1
    CHECK(!m.s.armed && m.allOff() && m.pulsesAre(0, 0, 0, 1, 0, 0)); }
  return 0;
}
static_assert(ripe_limit_stranger_ahead_of_ripe() == 0, "ripe_limit_stranger_ahead_of_ripe");

constexpr int ripe_limit_missed_green_with_close_ripe_follower() {
  { Sim m(false, true, true); m.s.secondMinAge = 1400; m.s.secondMaxAge = 2600;   // hat chin di sau 300 ms
    CHECK(m.s.accept(1, 1, 'U', 0));
    m.at(300); CHECK(m.s.accept(2, 1, 'R', 300));
    m.at(3000); m.s.sensor(0, 3000);                 // hat xanh: khoi 1 hen phat (va danh hut)
    CHECK(m.s.channels[0].shots.count == 1 && m.s.second[0].count == 0);
    m.go(3300); m.s.sensor(0, 3300);                 // hat chin qua khoi 1
    CHECK(m.pulses[0] == 1 && m.s.second[0].count == 1);
    m.at(5000); m.s.sensor(3, 5000);                 // HAT XANH toi khoi 2: muc cua hat chin da 1700 ms >= 1400
    CHECK(m.s.channels[3].shots.count == 1 && m.s.channels[3].shots.front().seq == 2);
    m.go(5099); CHECK(!m.on(3));
    m.go(5100); CHECK(m.on(3));                      // solenoid K2L1 danh hat xanh
    m.go(5300); m.s.sensor(3, 5300);                 // hat chin: khong con gi dang cho -> khong danh
    CHECK(m.s.channels[3].shots.count == 0 && m.s.noteCount[NOTE_NOITEM][3] == 1);
    m.go(6500); CHECK(m.pulsesAre(1, 0, 0, 1, 0, 0) && m.s.armed); }
  { Sim m(false, true, true); m.s.secondMinAge = 1400; m.s.secondMaxAge = 2600;   // hat chin di sau 800 ms
    CHECK(m.s.accept(1, 1, 'U', 0));
    m.at(800); CHECK(m.s.accept(2, 1, 'R', 800));
    m.at(3000); m.s.sensor(0, 3000);
    m.go(3800); m.s.sensor(0, 3800);
    m.at(5000); m.s.sensor(3, 5000);                 // hat xanh o khoi 2: muc moi 1200 ms -> EARLY, khong danh
    CHECK(m.s.channels[3].shots.count == 0 && m.s.second[0].count == 1 && m.s.noteCount[NOTE_EARLY][3] == 1);
    m.at(5800); m.s.sensor(3, 5800);                 // hat chin o khoi 2
    CHECK(m.s.channels[3].shots.count == 1 && m.s.channels[3].shots.front().seq == 2);
    m.go(5899); CHECK(!m.on(3));
    m.go(5900); CHECK(m.on(3));
    m.go(7000); CHECK(m.pulsesAre(1, 0, 0, 1, 0, 0) && m.s.armed); }
  return 0;
}
static_assert(ripe_limit_missed_green_with_close_ripe_follower() == 0, "ripe_limit_missed_green_with_close_ripe_follower");

constexpr int ripe_limit_extra_edge_at_block2() {
  { Sim m(false, true, true);                        // MIN / MAX mac dinh: mot canh thua o cam bien khoi 2
    CHECK(m.s.accept(1, 1, 'R', 0));
    m.at(1500); CHECK(m.s.accept(2, 1, 'D', 1500));
    m.at(3000); m.s.sensor(0, 3000);                 // hat chin qua khoi 1
    m.at(4000); m.s.sensor(3, 4000);                 // CANH THUA: lay muc cua hat chin
    CHECK(m.s.channels[3].shots.count == 1 && m.s.channels[3].shots.front().seq == 1);
    m.go(4099); CHECK(!m.on(3));
    m.go(4100); CHECK(m.on(3));                      // danh vao cho trong
    m.go(4500); m.s.sensor(0, 4500);                 // hat loai qua khoi 1
    m.go(5000); m.s.sensor(3, 5000);                 // hat chin: lay muc cua hat loai -> khong danh
    CHECK(m.s.channels[3].shots.count == 0 && m.s.second[0].count == 0);
    m.at(6500); m.s.sensor(3, 6500);                 // hat loai: khong con muc nao
    CHECK(m.s.noteCount[NOTE_NOITEM][3] == 1);
    m.go(7000); CHECK(m.pulsesAre(0, 0, 0, 1, 0, 0) && m.s.armed); }
  { Sim m(false, true, true); m.s.secondMinAge = 1400; m.s.secondMaxAge = 2600;   // da dat MIN / MAX: chi la EARLY
    CHECK(m.s.accept(1, 1, 'R', 0));
    m.at(1500); CHECK(m.s.accept(2, 1, 'D', 1500));
    m.at(3000); m.s.sensor(0, 3000);
    m.at(4000); m.s.sensor(3, 4000);                 // canh thua: muc moi 1000 ms < 1400
    CHECK(m.s.channels[3].shots.count == 0 && m.s.second[0].count == 1 && m.s.noteCount[NOTE_EARLY][3] == 1);
    m.at(4500); m.s.sensor(0, 4500);
    m.at(5000); CHECK(m.pulsesAre(0, 0, 0, 0, 0, 0));
    m.s.sensor(3, 5000);                             // hat chin: 2000 ms -> danh
    CHECK(m.s.channels[3].shots.count == 1 && m.s.channels[3].shots.front().seq == 1);
    m.go(5100); CHECK(m.on(3));
    m.go(5180); CHECK(!m.on(3));
    m.at(6500); m.s.sensor(3, 6500);                 // hat loai: 2000 ms -> di qua, khong danh
    CHECK(m.s.channels[3].shots.count == 0 && m.s.second[0].count == 0);
    m.go(7000); CHECK(m.pulsesAre(0, 0, 0, 1, 0, 0) && m.s.armed); }
  return 0;
}
static_assert(ripe_limit_extra_edge_at_block2() == 0, "ripe_limit_extra_edge_at_block2");

// Chuoi su kien ngau nhien o ke hoach moi. BAT BIEN CHINH:
//   - moi phat danh dang cho o khoi 2 deu co seq, va seq do la mot ITEM ma AI gui nhom R;
//   - ngo ra khoi 2 chi bat len tu mot phat da hen nhu vay (dang ARM, co phat dang cho);
//   - khong ghi chu BUSY nao (khoi 2 khong bao gio hen phat cho hat khong co lenh).
constexpr int ripe_block2_fires_only_for_ripe_items(bool strict, uint32_t seed, int count) {
  Sim m(strict, true, true);
  if (!strict) { m.s.firstMinAge = (seed & 2) ? 150 : 0; m.s.secondMinAge = (seed & 1) ? 150 : 0; }
  uint32_t rnd = seed, seq = 0;
  long t = 0;
  int hits2 = 0;
  char routeOf[4001] = {};
  const int steps[6] = {1, 1, 1, 2, 5, 17};
  const char routes[4] = {'U', 'D', 'R', 'X'};
  for (int step = 0; step < count && step < 4000; ++step) {
    rnd = rnd * 1664525U + 1013904223U; t += steps[(rnd >> 16) % 6];
    bool before[CHANNELS] = {false, false, false, false, false, false};
    size_t waiting[CHANNELS] = {0, 0, 0, 0, 0, 0};
    for (int ch = 0; ch < CHANNELS; ++ch) { before[ch] = m.on(ch); waiting[ch] = m.s.channels[ch].shots.count; }
    const bool wasArmed = m.s.armed;
    m.tick(uint32_t(t));
    for (int ch = LANES; ch < CHANNELS; ++ch) {
      if (m.on(ch) && !before[ch]) { CHECK(wasArmed && waiting[ch] > 0); ++hits2; }
    }
    rnd = rnd * 1664525U + 1013904223U; const uint32_t what = (rnd >> 16) % 100;
    rnd = rnd * 1664525U + 1013904223U; const uint32_t arg = rnd >> 16;
    if (what < 30 && m.s.armed) {
      ++seq;
      routeOf[seq] = routes[(arg >> 4) % 4];
      m.s.accept(seq, uint8_t(arg % 3 + 1), routeOf[seq], uint32_t(t));
    } else if (what < 80) {
      m.s.sensor(uint8_t(arg % 6), uint32_t(t));
    } else if (what < 82) {
      m.s.stop();
    } else if (what < 87) {
      if (!m.s.armed) m.s.arm();
    }
    for (int ch = LANES; ch < CHANNELS; ++ch) {
      const Ring<Shot, 8>& q = m.s.channels[ch].shots;
      for (size_t i = 0; i < q.count; ++i) {
        const Shot& shot = q.data[(q.head + i) % 8];
        CHECK(shot.seq != 0 && shot.seq <= seq && routeOf[shot.seq] == 'R');
      }
      CHECK(m.s.noteCount[NOTE_BUSY][ch] == 0);
    }
  }
  if (!strict) CHECK(hits2 > 5);                     // chuoi ngau nhien co thuc su ban hat chin
  m.s.stop();
  CHECK(m.allOff());
  return 0;
}
static_assert(ripe_block2_fires_only_for_ripe_items(false, 20261010U, 4000) == 0, "ripe random stream, policy A");
static_assert(ripe_block2_fires_only_for_ripe_items(false, 777U, 4000) == 0, "ripe random stream, policy A, seed 2");
static_assert(ripe_block2_fires_only_for_ripe_items(true, 20261010U, 4000) == 0, "ripe random stream, policy B");

// 10 tinh huong khong phu thuoc ke hoach, chay lai nguyen van o KE HOACH MOI.
static_assert(timing_exact(true) == 0, "timing_exact, new plan");
static_assert(stop_turns_everything_off(true) == 0, "stop_turns_everything_off, new plan");
static_assert(rollover(true) == 0, "rollover, new plan");
static_assert(queue_overflows_are_faults(true) == 0, "queue_overflows_are_faults, new plan");
static_assert(lane4_and_bad_input_refused(true) == 0, "lane4_and_bad_input_refused, new plan");
static_assert(expiry(true) == 0, "expiry, new plan");
static_assert(manual_test_only_when_disarmed(true) == 0, "manual_test_only_when_disarmed, new plan");
static_assert(lanes_are_independent(true) == 0, "lanes_are_independent, new plan");
static_assert(silent_sensor_is_a_fault(true) == 0, "silent_sensor_is_a_fault, new plan");
static_assert(matched_ages_are_recorded(true) == 0, "matched_ages_are_recorded, new plan");
static_assert(random_stream_never_holds_a_coil(false, 20261009U, 4000, true) == 0, "random stream, policy A, new plan");
static_assert(random_stream_never_holds_a_coil(true, 20261009U, 4000, true) == 0, "random stream, policy B, new plan");

int main() { return 0; }
