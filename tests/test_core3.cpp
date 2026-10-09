// Kiem tra sorter_core3.h (firmware 2 khoi x 3 lan) tren may tinh. CAN g++:
//   g++ -std=c++17 -Wall -Wextra -o test_core3 tests/test_core3.cpp && ./test_core3
// Tung ham duoi day co mot ban cung ten, cung cac buoc, viet bang Python de chay duoc tren may
// khong co g++ (mo hinh Python cua sorter_core3.h). Ban Python chi kiem tra LOGIC; file nay moi
// kiem tra chinh ma C++.
// BA KE HOACH PHAN LOAI: 24 tinh huong dau (viet truoc 09/10/2026) chay o KE HOACH 'D' (khoi 2 danh
// D / X) va khong bi sua; 14 tinh huong khong phu thuoc ke hoach chay lai o KE HOACH 'R' (khoi 2 danh
// R) va o KE HOACH 'T' (khoi 2 danh tat ca, mac dinh cua firmware); cac ham ripe_* la tinh huong rieng cua ke
// hoach 'R', trong do ba ham ripe_limit_* ghi lai cac GIOI HAN da biet (hat khong chin bi danh vao thung hat chin
// khi thu tu trong lan bi lech); cac ham t_* la tinh huong rieng cua ke hoach 'T'. Xem main().
#include <algorithm>
#include <cassert>
#include <initializer_list>
#include <iostream>
#include <random>
#include <string>
#include <vector>
#include "../firmware/CoffeeSorter_ESP32_3Lan/sorter_core3.h"

struct Ev {
  uint32_t seq; int stage; std::string action;
  bool operator==(const Ev& o) const { return seq == o.seq && stage == o.stage && action == o.action; }
};
struct Nt {
  int kind, stage, lane, count;
  bool operator==(const Nt& o) const { return kind == o.kind && stage == o.stage && lane == o.lane && count == o.count; }
};
typedef std::vector<Ev> Evs;
typedef std::vector<Nt> Nts;
typedef std::vector<long> Times;
typedef std::vector<std::string> Strs;

bool levels[CHANNELS];
int pulses[CHANNELS];
Evs events;
Nts notes;
Times noteTimes;
Strs faults;
long clockMs = -1;
// Ke hoach ma make() tao ra: false = ke hoach 'D' (khoi 2 danh D / X), true = ke hoach 'R' (khoi 2 danh R).
bool planRipe = false;
// true = ke hoach 'T' (khoi 2 danh tat ca; block2HitsAll thang block2HitsRipe).
bool planAll = false;

void output(uint8_t i, bool on) { if (on && !levels[i]) ++pulses[i]; levels[i] = on; }
void event(uint32_t seq, uint8_t stage, const char* action) { events.push_back({seq, stage, action}); }
void note(uint8_t kind, uint8_t stage, uint8_t lane, uint16_t count) {
  notes.push_back({kind, stage, lane, count});
  noteTimes.push_back(clockMs);
}
void fault(const char* why) { faults.push_back(why); }

SorterCore3 make(bool strict = false, bool armed = true) {
  for (int i = 0; i < CHANNELS; ++i) { levels[i] = false; pulses[i] = 0; }
  events.clear(); notes.clear(); noteTimes.clear(); faults.clear();
  clockMs = -1;
  SorterCore3 s;
  s.strict = strict;
  s.block2HitsAll = planAll;
  s.block2HitsRipe = planRipe;
  s.output = output; s.event = event; s.note = note; s.fault = fault;
  if (armed) s.arm();
  return s;
}
bool allOff() { for (bool on : levels) if (on) return false; return true; }
bool pulsesAre(std::initializer_list<int> want) { return std::equal(want.begin(), want.end(), pulses); }
bool has(const Ev& e) { return std::find(events.begin(), events.end(), e) != events.end(); }
bool eventsAre(const Evs& want) { return events == want; }
bool notesAre(const Nts& want) { return notes == want; }
// Tien thoi gian toi t: moi mili giay mot lan tick(), nhu loop(). Thoi gian khong bao gio lui.
void go(SorterCore3& s, long t) { while (clockMs < t) { ++clockMs; s.tick(uint32_t(clockMs)); } }

// ------------------------------------------------------------------ cac tinh huong
void all_routes_all_lanes() {
  auto s = make();
  uint32_t seq = 1, tm = 0;
  for (uint8_t lane = 1; lane <= LANES; ++lane) {
    for (char r : {'U', 'D', 'R', 'X'}) {
      assert(s.accept(seq, lane, r, tm));
      assert(s.accept(seq, lane, r, tm));            // ACK lap lai
      assert(s.first[lane - 1].count == 1);
      s.sensor(lane - 1, tm + 10);
      if (r != 'U') s.sensor(LANES + lane - 1, tm + 20);
      s.tick(tm + 120);
      s.tick(tm + 200);
      s.tick(tm + 501);
      assert(s.armed);
      ++seq;
      tm += 600;
    }
    assert(pulses[lane - 1] == 1);                   // khoi 1: chi U
    assert(pulses[LANES + lane - 1] == 2);           // khoi 2: D va X
  }
  assert(allOff() && faults.empty() && notes.empty());
  assert(Evs(events.begin(), events.begin() + 10) ==
         (Evs{{1, 1, "WAIT"}, {1, 1, "ACT"}, {2, 1, "PASS"}, {2, 2, "WAIT"}, {2, 2, "ACT"},
              {3, 1, "PASS"}, {3, 2, "PASS"}, {4, 1, "PASS"}, {4, 2, "WAIT"}, {4, 2, "ACT"}}));
}

void timing_exact() {
  auto s = make();
  assert(s.accept(1, 1, 'U', 0));
  s.sensor(0, 10);
  s.tick(109); assert(!levels[0]);
  s.tick(110); assert(levels[0]);
  s.tick(189); assert(levels[0]);
  s.tick(190); assert(!levels[0] && s.channels[0].phase == 2);
  s.tick(489); assert(s.channels[0].phase == 2);
  s.tick(490); assert(s.channels[0].phase == 0);
  assert(pulsesAre({1, 0, 0, 0, 0, 0}));
}

void stop_turns_everything_off() {
  auto s = make();
  assert(s.accept(1, 1, 'U', 0) && s.accept(2, 2, 'D', 0));
  s.sensor(0, 10); s.sensor(1, 10);
  s.tick(110); assert(levels[0]);
  s.stop();
  assert(allOff() && !s.armed);
  assert(!s.first[0].count && !s.second[1].count && !s.channels[0].shots.count);
  assert(s.channels[0].phase == 0);
  s.tick(5000); assert(allOff());
  s.sensor(0, 5000); s.tick(5200); assert(allOff() && pulses[0] == 1);  // chua ARM: cam bien khong kich gi
  assert(!s.accept(3, 1, 'U', 5200));
  // trip() cung tat het
  s = make();
  assert(s.accept(1, 3, 'U', 0)); s.sensor(2, 0); s.tick(100); assert(levels[2]);
  s.trip("TEST"); assert(allOff() && !s.armed && faults == Strs{"TEST"});
}

void policy_b_like_4_lanes() {
  auto s = make(true); s.sensor(3, 0); assert(!s.armed && faults == Strs{"UNMATCHED_SENSOR2"});
  s = make(true); s.sensor(0, 0); assert(!s.armed && faults == Strs{"UNMATCHED_SENSOR1"});
  s = make(true);
  assert(s.accept(1, 1, 'U', 0)); s.sensor(0, 0);
  assert(s.accept(2, 1, 'U', 0)); s.sensor(0, 0);
  s.tick(100); s.tick(101);
  assert(!s.armed && faults == Strs{"PULSE_OVERLAP"} && allOff());
  s = make(true); assert(s.accept(1, 1, 'D', 0)); s.tick(8000);
  assert(!s.armed && faults == Strs{"STALE_QUEUE"});
  s = make(true); assert(s.accept(1, 1, 'D', 0)); s.sensor(0, 8000);
  assert(!s.armed && faults == Strs{"STALE_ITEM"});
  // B van phan loai dung khi moi thu khop
  s = make(true);
  assert(s.accept(1, 2, 'D', 0)); s.sensor(1, 10); s.sensor(4, 20); s.tick(120); s.tick(200); s.tick(501);
  assert(s.armed && pulsesAre({0, 0, 0, 0, 1, 0}) && notes.empty());
}

void rollover() {
  auto s = make();
  const uint32_t start = 0xFFFFFFF0U;
  assert(s.accept(1, 1, 'U', start));
  s.sensor(0, start);
  s.tick(start + 99U); assert(!levels[0]);
  s.tick(start + 100U); assert(levels[0]);
  s.tick(start + 180U); assert(!levels[0]);
  // MinAge va het han cung dung khi millis() quay vong
  s = make(); s.firstMinAge = 500;
  assert(s.accept(1, 1, 'R', start));
  s.sensor(0, start + 100U);                         // qua som -> hat la
  assert(s.first[0].count == 1 && s.second[0].count == 1 && s.second[0].front().seq == 0);
  s.sensor(0, start + 600U);                         // du tuoi -> khop
  assert(s.first[0].count == 0 && s.second[0].count == 2);
  s = make();
  assert(s.accept(1, 1, 'R', start));
  s.tick(start + 7999U); assert(s.first[0].count == 1);
  s.tick(start + 8000U); assert(s.first[0].count == 0 && eventsAre({{1, 1, "EXPIRED"}}) && s.armed);
}

void queue1_overflow() {
  for (bool strict : {false, true}) {
    auto s = make(strict);
    for (uint32_t i = 1; i <= 32; ++i) assert(s.accept(i, 1, 'R', 0));
    assert(!s.accept(33, 1, 'R', 0));
    assert(!s.armed && faults == Strs{"QUEUE1_FULL"} && allOff());
  }
}

void lane4_and_bad_input_refused() {
  auto s = make();
  assert(!s.accept(1, 4, 'U', 0));       // lan 4 khong ton tai
  assert(!s.accept(1, 0, 'U', 0));
  assert(!s.accept(0, 1, 'U', 0));       // seq 0 danh cho hat la
  assert(!s.accept(1, 1, 'Z', 0));
  assert(s.armed && faults.empty());     // core chi tu choi; sketch moi bao ITEM_REJECTED
  assert(s.accept(5, 1, 'U', 0));
  assert(s.accept(5, 1, 'U', 0));        // lap lai y het
  assert(!s.accept(5, 2, 'U', 0));       // cung seq khac lan
  assert(!s.accept(5, 1, 'D', 0));       // cung seq khac nhom
  assert(!s.accept(4, 1, 'U', 0));       // seq lui
  assert(s.first[0].count == 1);
  s.sensor(6, 0); s.sensor(255, 0);      // kenh ngoai 0..5: bo qua
  assert(s.first[0].count == 1 && s.armed);
  s.stop();
  assert(!s.manual(6, 0) && !s.manual(255, 0) && allOff());
}

void unknown_at_block1() {
  auto s = make();
  go(s, 100); s.sensor(0, 100);          // khong co ITEM
  assert(s.armed && faults.empty() && allOff());
  assert(s.second[0].count == 1 && s.second[0].front().seq == 0 && s.second[0].front().route == 'X');
  go(s, 400);
  assert(notesAre({{NOTE_NOITEM, 1, 1, 1}}) && pulsesAre({0, 0, 0, 0, 0, 0}));   // khoi 1 khong danh
  go(s, 600); s.sensor(3, 600);          // hat do toi khoi 2
  go(s, 1100);
  assert(pulsesAre({0, 0, 0, 1, 0, 0}) && allOff());                                // khoi 2 danh
  assert(events.empty() && notesAre({{NOTE_NOITEM, 1, 1, 1}}) && s.armed);
}

void unknown_at_block2() {
  auto s = make();
  go(s, 50); s.sensor(4, 50);            // khoi 2 lan 2, khong co gi dang cho
  go(s, 149); assert(!levels[4]);
  go(s, 150); assert(levels[4]);
  go(s, 600);
  assert(pulsesAre({0, 0, 0, 0, 1, 0}) && allOff() && s.armed && faults.empty());
  assert(notesAre({{NOTE_NOITEM, 2, 2, 1}}) && events.empty());
}

void early_item_at_block1() {
  // Hat A bi AI sot di truoc hat B (U). ITEM cua B da toi khi A cham cam bien khoi 1.
  auto s = make(); s.firstMinAge = 500;
  go(s, 1000); assert(s.accept(1, 1, 'U', 1000));    // ITEM cua B
  go(s, 1200); s.sensor(0, 1200);                    // A: ITEM moi 200 ms < 500 -> khong phai cua A
  assert(s.first[0].count == 1 && s.second[0].count == 1 && s.second[0].front().seq == 0);
  go(s, 1600); s.sensor(0, 1600);                    // B: 600 ms -> khop
  assert(s.first[0].count == 0);
  go(s, 2100);
  assert(pulsesAre({1, 0, 0, 0, 0, 0}));             // chi B bi danh o khoi 1
  assert((events == Evs{{1, 1, "WAIT"}, {1, 1, "ACT"}}) && notesAre({{NOTE_EARLY, 1, 1, 1}}));
  go(s, 2200); s.sensor(3, 2200);                    // A toi khoi 2 -> danh
  go(s, 2700);
  assert(pulsesAre({1, 0, 0, 1, 0, 0}) && s.armed && faults.empty());
  // Cung chuoi do khi TAT bao ve (MinAge = 0): A lay nham ITEM cua B.
  s = make();
  go(s, 1000); assert(s.accept(1, 1, 'U', 1000));
  go(s, 1200); s.sensor(0, 1200);                    // A bi coi la B
  go(s, 1600); s.sensor(0, 1600);                    // B thanh hat la
  go(s, 2100);
  assert((events == Evs{{1, 1, "WAIT"}, {1, 1, "ACT"}}) && notesAre({{NOTE_NOITEM, 1, 1, 1}}));
  assert(pulsesAre({1, 0, 0, 0, 0, 0}) && s.second[0].count == 1);
}

void early_entry_at_block2() {
  // B (R) da qua khoi 1; mot hat la A (khoi 1 danh hut, hoac roi vao giua hai khoi) toi khoi 2 truoc B.
  auto s = make(); s.secondMinAge = 400;
  assert(s.accept(1, 1, 'R', 0));
  go(s, 100); s.sensor(0, 100);          // B qua khoi 1
  go(s, 300); s.sensor(3, 300);          // A o khoi 2: muc cua B moi 200 ms < 400
  assert(s.second[0].count == 1);        // muc cua B con nguyen
  go(s, 699);
  assert(pulsesAre({0, 0, 0, 1, 0, 0}));  // A bi danh nhu hat chua chac
  go(s, 700); s.sensor(3, 700);          // B: 600 ms -> khop, R di qua
  go(s, 1300);
  assert(pulsesAre({0, 0, 0, 1, 0, 0}) && s.second[0].count == 0);
  assert((events == Evs{{1, 1, "PASS"}, {1, 2, "PASS"}}) && notesAre({{NOTE_EARLY, 2, 1, 1}}));
  // TAT bao ve: A lay muc cua B (di qua nhu hat chin), B thanh hat la va bi danh.
  s = make();
  assert(s.accept(1, 1, 'R', 0));
  go(s, 100); s.sensor(0, 100);
  go(s, 300); s.sensor(3, 300);
  go(s, 700); s.sensor(3, 700);
  go(s, 1300);
  assert((events == Evs{{1, 1, "PASS"}, {1, 2, "PASS"}}) && notesAre({{NOTE_NOITEM, 2, 1, 1}}));
  assert(pulsesAre({0, 0, 0, 1, 0, 0}));
}

void expiry_first_queue() {
  auto s = make();
  assert(s.accept(1, 1, 'D', 0));        // ITEM ao: hat khong bao gio toi
  go(s, 7999); assert(s.first[0].count == 1 && events.empty());
  go(s, 8000);
  assert(s.first[0].count == 0 && eventsAre({{1, 1, "EXPIRED"}}) && s.armed && faults.empty());
  go(s, 9000); assert(s.accept(2, 1, 'U', 9000));
  go(s, 9100); s.sensor(0, 9100);        // hat sau van khop dung ITEM cua no
  go(s, 9700);
  assert((events == Evs{{1, 1, "EXPIRED"}, {2, 1, "WAIT"}, {2, 1, "ACT"}}) && pulses[0] == 1 && notes.empty());
}

void expiry_second_queue() {
  auto s = make();
  assert(s.accept(1, 2, 'R', 0));
  go(s, 100); s.sensor(1, 100);          // qua khoi 1 roi roi khoi bang
  go(s, 200); s.sensor(1, 200);          // mot hat la o khoi 1, cung khong toi khoi 2
  assert(s.second[1].count == 2);
  go(s, 15099); assert(s.second[1].count == 2);
  go(s, 15100); assert(s.second[1].count == 1);
  go(s, 15200); assert(s.second[1].count == 0 && s.armed && faults.empty());
  go(s, 15800);
  assert((events == Evs{{1, 1, "PASS"}, {1, 2, "EXPIRED"}}));
  assert((notes == Nts{{NOTE_NOITEM, 1, 2, 1}, {NOTE_EXPIRED, 2, 2, 1}}) && pulsesAre({0, 0, 0, 0, 0, 0}));
}

void busy_block1_goes_to_block2() {
  auto s = make();
  assert(s.accept(1, 1, 'U', 0) && s.accept(2, 1, 'U', 0));
  go(s, 10); s.sensor(0, 10);            // phat 1
  go(s, 200); s.sensor(0, 200);          // 190 ms < 80 + 300 -> solenoid se con ban
  assert((events == Evs{{1, 1, "WAIT"}, {1, 1, "ACT"}, {2, 1, "SKIP"}}));
  assert(s.second[0].count == 1 && s.second[0].front().seq == 2 && s.second[0].front().route == 'U');
  go(s, 900);
  assert(pulsesAre({1, 0, 0, 0, 0, 0}) && s.armed && faults.empty());
  go(s, 1000); s.sensor(3, 1000);        // hat U con sot toi khoi 2 -> danh
  go(s, 1500);
  assert(pulsesAre({1, 0, 0, 1, 0, 0}));
  assert((events == Evs{{1, 1, "WAIT"}, {1, 1, "ACT"}, {2, 1, "SKIP"}, {2, 2, "WAIT"}, {2, 2, "ACT"}}) && notes.empty());
  // Dung nguong: cach nhau dung pulse + rest thi KHONG bo.
  s = make();
  assert(s.accept(1, 1, 'U', 0) && s.accept(2, 1, 'U', 0) && s.accept(3, 1, 'U', 0));
  go(s, 10); s.sensor(0, 10);
  go(s, 389); s.sensor(0, 389);          // 379 ms -> bo
  go(s, 390); s.sensor(0, 390);          // 380 ms -> nhan
  go(s, 1000);
  assert(pulses[0] == 2 && s.armed && faults.empty());
  assert(has({2, 1, "SKIP"}) && has({3, 1, "ACT"}));
}

void busy_block2_runs_to_end() {
  auto s = make();
  assert(s.accept(1, 2, 'D', 0) && s.accept(2, 2, 'D', 0));
  go(s, 10); s.sensor(1, 10);
  go(s, 110); s.sensor(1, 110);          // ca hai qua khoi 1
  go(s, 500); s.sensor(4, 500);
  go(s, 600); s.sensor(4, 600);          // 100 ms sau: solenoid khoi 2 con ban
  go(s, 1200);
  assert(pulsesAre({0, 0, 0, 0, 1, 0}) && s.armed && faults.empty());
  assert((events == Evs{{1, 1, "PASS"}, {2, 1, "PASS"}, {1, 2, "WAIT"}, {1, 2, "ACT"}, {2, 2, "SKIP"}}));
  // Hat la o khoi 2 khi solenoid ban: mot dong NOTE BUSY, khong danh.
  s = make();
  go(s, 0); s.sensor(4, 0);
  go(s, 100); s.sensor(4, 100);
  go(s, 700);
  assert(pulsesAre({0, 0, 0, 0, 1, 0}) && (notes == Nts{{NOTE_NOITEM, 2, 2, 1}, {NOTE_BUSY, 2, 2, 1}}) && events.empty());
}

void late_tick_fires_when_idle() {
  for (bool strict : {false, true}) {
    auto s = make(strict);
    assert(s.accept(1, 1, 'U', 0) && s.accept(2, 1, 'U', 0));
    s.sensor(0, 0);
    s.tick(105);                         // vong lap tre 5 ms
    assert(levels[0]);
    s.tick(185); assert(!levels[0]);     // nghi toi 485
    s.sensor(0, 380);                    // dung nguong pulse + rest
    assert(s.channels[0].shots.count == 1);
    s.tick(480);                         // phat 2 den han, solenoid con nghi 5 ms
    if (strict) {
      assert(!s.armed && faults == Strs{"PULSE_OVERLAP"} && allOff());
      continue;
    }
    assert(s.armed && !levels[0] && s.channels[0].shots.count == 1);
    s.tick(484); assert(!levels[0]);
    s.tick(485); assert(levels[0]);      // het nghi -> danh
    s.tick(565); assert(!levels[0]);
    assert(pulses[0] == 2 && faults.empty());
  }
}

void touching_fruit_one_detection() {
  // Hai hat dinh nhau: cam bien chi thay MOT canh. ITEM thu hai nam lai.
  auto s = make();
  assert(s.accept(1, 1, 'U', 0) && s.accept(2, 1, 'R', 0));
  go(s, 100); s.sensor(0, 100);
  assert(s.first[0].count == 1);
  go(s, 3000); assert(s.accept(3, 1, 'D', 3000));
  go(s, 3100); s.sensor(0, 3100);        // hat 3 lay ITEM con thua cua hat 2 (lech 1)
  assert(has({2, 1, "PASS"}) && s.first[0].count == 1);
  // MAX dat sat thoi gian di that: ITEM thua het han truoc khi hat sau toi -> het lech.
  s = make(); s.firstMaxAge = 2000;
  assert(s.accept(1, 1, 'U', 0) && s.accept(2, 1, 'R', 0));
  go(s, 100); s.sensor(0, 100);
  go(s, 2000);
  assert(has({2, 1, "EXPIRED"}) && s.first[0].count == 0);
  go(s, 3000); assert(s.accept(3, 1, 'D', 3000));
  go(s, 3100); s.sensor(0, 3100);
  assert(has({3, 1, "PASS"}) && s.first[0].count == 0 && s.armed);
}

void notes_are_rate_limited() {
  // Cam bien khoi 2 lan 3 nhay 40 lan trong 200 ms.
  auto s = make();
  for (int i = 0; i < 40; ++i) { go(s, i * 5); s.sensor(5, uint32_t(i * 5)); }
  go(s, 1200);
  assert(s.armed && faults.empty() && events.empty());
  assert(pulsesAre({0, 0, 0, 0, 0, 1}));                 // chi phat dau; cac lan sau solenoid con ban
  assert((notes == Nts{{NOTE_NOITEM, 2, 3, 1}, {NOTE_BUSY, 2, 3, 39}}));   // 40 lan -> 2 dong, khong mat lan nao
  // Sau loat nhay, solenoid van danh dung gio cho hat ke tiep.
  assert(s.accept(1, 3, 'D', 1200));
  go(s, 1300); s.sensor(2, 1300);
  go(s, 2000); s.sensor(5, 2000);
  go(s, 2099); assert(!levels[5]);
  go(s, 2100); assert(levels[5]);
  go(s, 2180); assert(!levels[5] && pulses[5] == 2);
  // Sau ghi chu cung luc: van toi da 1 dong moi noteGap (250 ms).
  s = make();
  go(s, 0);
  for (uint8_t ch : {3, 4, 5, 0, 1, 2}) s.sensor(ch, 0);
  go(s, 2000);
  assert((notes == Nts{{NOTE_NOITEM, 1, 1, 1}, {NOTE_NOITEM, 1, 2, 1}, {NOTE_NOITEM, 1, 3, 1},
                       {NOTE_NOITEM, 2, 1, 1}, {NOTE_NOITEM, 2, 2, 1}, {NOTE_NOITEM, 2, 3, 1}}));
  assert((noteTimes == Times{1, 251, 501, 751, 1001, 1251}));
  // Cam bien khoi 1 nhay khi khong co ITEM: hang doi khoi 2 day -> loi, tat het.
  s = make();
  for (int i = 0; i < 32; ++i) { go(s, i * 40); s.sensor(0, uint32_t(i * 40)); assert(s.armed); }
  go(s, 32 * 40); s.sensor(0, 32 * 40);
  assert(!s.armed && faults == Strs{"QUEUE2_FULL"} && allOff());
}

void manual_test_only_when_disarmed() {
  auto s = make(false, false);
  assert(s.manual(0, 0) && levels[0]);
  s.tick(79); assert(levels[0]);
  s.tick(80); assert(!levels[0]);                        // tu tat sau thoi gian Danh
  assert(!s.manual(0, 200));                             // dang nghi -> BUSY
  s.tick(379); assert(s.channels[0].phase == 2);
  s.tick(380); assert(s.channels[0].phase == 0);
  assert(s.manual(0, 400) && s.manual(5, 400) && levels[0] && levels[5]);
  assert(!s.manual(0, 410));                             // dang danh -> khong keo dai xung
  s.tick(480); assert(allOff() && pulsesAre({2, 0, 0, 0, 0, 1}));
  // ARM giua xung thu tay: tat ngay.
  s.tick(1000); assert(s.manual(2, 1000) && levels[2]);
  s.arm(); assert(allOff() && s.channels[2].phase == 0);
  assert(!s.manual(2, 1001) && allOff());                // dang ARM: khong nhan
  // stop() giua xung thu tay: tat ngay.
  s.stop(); assert(s.manual(1, 2000) && levels[1]);
  s.stop(); assert(allOff() && s.channels[1].phase == 0);
  assert(events.empty() && notes.empty() && faults.empty());
}

void lanes_are_independent() {
  auto s = make();
  assert(s.accept(1, 1, 'U', 0) && s.accept(2, 2, 'U', 0) && s.accept(3, 3, 'U', 0) && s.accept(4, 1, 'U', 0));
  go(s, 10); s.sensor(0, 10); s.sensor(1, 10); s.sensor(2, 10);
  go(s, 100); s.sensor(0, 100);          // lan 1 ban; lan 2, 3 khong bi anh huong
  go(s, 110);
  assert(levels[0] && levels[1] && levels[2] && !levels[3]);
  go(s, 600);
  assert(pulsesAre({1, 1, 1, 0, 0, 0}) && has({4, 1, "SKIP"}) && s.armed);
  assert(s.second[0].count == 1 && s.second[1].count == 0 && s.second[2].count == 0);
}

void missed_by_block1_reaches_block2() {
  // Khoi 1 da danh (ACT) nhung hat U van con tren bang va toi cam bien khoi 2.
  auto s = make();
  assert(s.accept(1, 1, 'U', 0));
  go(s, 10); s.sensor(0, 10);
  go(s, 500);
  assert(pulses[0] == 1 && s.second[0].count == 0);
  go(s, 900); s.sensor(3, 900);          // khong co gi dang cho -> danh nhu hat chua chac
  go(s, 1500);
  assert(pulsesAre({1, 0, 0, 1, 0, 0}) && notesAre({{NOTE_NOITEM, 2, 1, 1}}) && s.armed);
}

void silent_sensor_is_a_fault() {
  // Cam bien khoi 1 lan 1 khong bao gi: 5 ITEM lien tiep het han -> loi, tat het.
  auto s = make();
  for (uint32_t i = 0; i < 5; ++i) { go(s, long(i) * 10); assert(s.accept(i + 1, 1, 'D', i * 10)); }
  go(s, 8039);
  assert(s.armed && faults.empty() && s.silent[0] == 4);
  assert((events == Evs{{1, 1, "EXPIRED"}, {2, 1, "EXPIRED"}, {3, 1, "EXPIRED"}, {4, 1, "EXPIRED"}}));
  go(s, 8040);
  assert(!s.armed && faults == Strs{"SENSOR_SILENT_K1L1"} && allOff());
  assert((events.back() == Ev{5, 1, "EXPIRED"}));
  for (uint8_t n : s.silent) assert(n == 0);
  // Cam bien thay mot hat giua chung: dem lai tu 0, may chay tiep.
  s = make();
  for (uint32_t i = 0; i < 4; ++i) assert(s.accept(i + 1, 2, 'R', 0));
  go(s, 8000); assert(s.armed && s.silent[1] == 4);
  go(s, 8100); s.sensor(1, 8100);        // hat la o cam bien khoi 1 lan 2: cam bien con song
  assert(s.silent[1] == 0);
  for (uint32_t i = 0; i < 4; ++i) assert(s.accept(i + 5, 2, 'R', 8100));
  go(s, 16100); assert(s.armed && s.silent[1] == 4 && faults.empty());
  // Dem rieng tung cam bien: 4 o lan 1 + 4 o lan 3 khong phai la 5.
  s = make();
  for (uint32_t i = 0; i < 4; ++i) assert(s.accept(2 * i + 1, 1, 'R', 0) && s.accept(2 * i + 2, 3, 'R', 0));
  go(s, 8001);
  assert(s.armed && faults.empty() && s.silent[0] == 4 && s.silent[1] == 0 && s.silent[2] == 4);
  assert(s.silent[3] == 0 && s.silent[4] == 0 && s.silent[5] == 0);
  // Cam bien khoi 2 lan 3 khong bao gi: 5 hat da qua khoi 1 ma khong toi khoi 2 -> loi.
  s = make();
  for (uint32_t i = 0; i < 5; ++i) {
    go(s, long(i) * 100); assert(s.accept(i + 1, 3, 'D', i * 100));
    go(s, long(i) * 100 + 50); s.sensor(2, i * 100 + 50);
  }
  assert(s.second[2].count == 5);
  go(s, 15449); assert(s.armed && s.silent[5] == 4);   // hat thu 5 qua khoi 1 luc 450
  go(s, 15450); assert(!s.armed && faults == Strs{"SENSOR_SILENT_K2L3"} && allOff());
  // silentLimit = 0: tat gioi han.
  s = make(); s.silentLimit = 0;
  for (uint32_t i = 0; i < 8; ++i) assert(s.accept(i + 1, 1, 'D', 0));
  go(s, 8001); assert(s.armed && faults.empty() && events.size() == 8);
  // Chinh sach B khong dung gioi han nay: muc dau tien qua han da la loi STALE_QUEUE.
  s = make(true);
  assert(s.accept(1, 1, 'D', 0));
  go(s, 8000); assert(!s.armed && faults == Strs{"STALE_QUEUE"});
}

void matched_ages_are_recorded() {
  auto s = make();
  auto ages = [&](uint32_t min0, uint32_t max0, uint32_t n0, uint32_t min1, uint32_t max1, uint32_t n1) {
    return s.ageMin[0] == min0 && s.ageMax[0] == max0 && s.ageCount[0] == n0 &&
           s.ageMin[1] == min1 && s.ageMax[1] == max1 && s.ageCount[1] == n1;
  };
  assert(ages(0, 0, 0, 0, 0, 0));
  assert(s.accept(1, 1, 'R', 1000));
  s.sensor(0, 1300);                     // ITEM -> cam bien khoi 1: 300 ms
  s.sensor(3, 1800);                     // khoi 1 -> khoi 2: 500 ms
  assert(ages(300, 300, 1, 500, 500, 1));
  assert(s.accept(2, 2, 'D', 2000));     // lan khac: so lieu chung cho ca 3 lan
  s.sensor(1, 2250); s.sensor(4, 2900);  // 250 ms va 650 ms
  assert(ages(250, 300, 2, 500, 650, 2));
  s.sensor(2, 3000);                     // hat la o khoi 1: khong khop gi -> khong tinh
  assert(ages(250, 300, 2, 500, 650, 2));
  s.sensor(5, 3400);                     // muc khong seq cua no khop o khoi 2: 400 ms -> co tinh
  assert(ages(250, 300, 2, 400, 650, 3));
  s.stop();                              // dung phien: so lieu con nguyen de lenh S doc
  assert(ages(250, 300, 2, 400, 650, 3));
  s.arm();                               // phien moi: xoa
  assert(ages(0, 0, 0, 0, 0, 0));
  assert(s.accept(1, 1, 'R', 0xFFFFFFF0U));   // millis() quay vong
  s.sensor(0, 0x10);
  assert(s.ageMin[0] == 0x20 && s.ageMax[0] == 0x20 && s.ageCount[0] == 1);
}

void random_stream_never_holds_a_coil() {
  // 20000 su kien ngau nhien (ITEM, cam bien, dung, ARM lai, thu tay), thoi gian tien tung buoc nho.
  // Bat bien: khong cuon nao co dien qua thoi gian Danh; chua ARM thi chi xung thu tay moi bat duoc;
  // sau stop()/trip() ca 6 ngo ra deu OFF ngay. (Chuoi ngau nhien khac ban Python; bat bien thi giong.)
  std::mt19937 rng(20261009);
  auto pick = [&](int lo, int hi) { return int(rng() % uint32_t(hi - lo + 1)) + lo; };
  const int steps[] = {1, 1, 1, 2, 5, 17};
  const char routes[] = {'U', 'D', 'R', 'X'};
  for (bool strict : {false, true}) {
    auto s = make(strict);
    if (!strict) { s.firstMinAge = pick(0, 1) ? 150 : 0; s.secondMinAge = pick(0, 1) ? 150 : 0; }
    long onSince[CHANNELS] = {}, manualAt[CHANNELS] = {-1, -1, -1, -1, -1, -1};
    uint32_t seq = 0;
    long t = 0;
    for (int step = 0; step < 20000; ++step) {
      t += steps[pick(0, 5)];
      bool before[CHANNELS];
      std::copy(levels, levels + CHANNELS, before);
      s.tick(uint32_t(t));
      for (int ch = 0; ch < CHANNELS; ++ch) {
        if (levels[ch] && !before[ch]) { onSince[ch] = t; assert(s.armed || manualAt[ch] >= t); }
        if (levels[ch]) assert(t - onSince[ch] < long(s.timing[ch].pulse) + 20);
        assert(levels[ch] == (s.channels[ch].phase == 1));
      }
      const int what = pick(0, 99);
      if (what < 30 && s.armed) {
        s.accept(++seq, uint8_t(pick(1, 3)), routes[pick(0, 3)], uint32_t(t));
      } else if (what < 75) {
        const bool wasArmed = s.armed;
        std::copy(levels, levels + CHANNELS, before);
        s.sensor(uint8_t(pick(0, 5)), uint32_t(t));
        for (int ch = 0; ch < CHANNELS; ++ch) assert(before[ch] || !levels[ch]);  // sensor() khong tu bat ngo ra
        if (wasArmed && !s.armed) assert(allOff());
      } else if (what < 78) {
        s.stop(); assert(allOff() && !s.armed);
      } else if (what < 83) {
        if (!s.armed) { s.arm(); assert(allOff()); }
      } else if (what < 88) {
        const int ch = pick(0, 5);
        const bool was = levels[ch];
        const bool ok = s.manual(uint8_t(ch), uint32_t(t));
        assert(!(ok && s.armed));
        if (ok) { assert(!was); onSince[ch] = t; manualAt[ch] = t; }
      }
      if (!s.armed) for (int ch = 0; ch < CHANNELS; ++ch) assert(s.channels[ch].shots.count == 0);
    }
    s.stop();
    assert(allOff());
  }
}

// ------------------------------------------------------------------ KE HOACH MOI (khoi 2 danh hat CHIN)
// Moi ham ripe_* tao may bang makeRipe(). Bat bien can giu: khoi 2 KHONG danh gi neu AI khong bao hat
// do la chin. Tung ham co ban cung ten trong mo hinh Python (fw4/model/run_scenarios.py).
SorterCore3 makeRipe(bool strict = false) {
  const bool keep = planRipe;
  planRipe = true;
  SorterCore3 s = make(strict);
  planRipe = keep;
  return s;
}
typedef std::vector<uint32_t> Seqs;
Seqs seqsWith(int stage, const char* action) {
  Seqs out;
  for (const Ev& e : events) if (e.stage == stage && e.action == action) out.push_back(e.seq);
  return out;
}

void ripe_all_routes_all_lanes() {
  auto s = makeRipe();
  uint32_t seq = 1, tm = 0;
  for (uint8_t lane = 1; lane <= LANES; ++lane) {
    for (char r : {'U', 'D', 'R', 'X'}) {
      assert(s.accept(seq, lane, r, tm));
      assert(s.accept(seq, lane, r, tm));            // ACK lap lai
      assert(s.first[lane - 1].count == 1);
      s.sensor(lane - 1, tm + 10);
      if (r != 'U') s.sensor(LANES + lane - 1, tm + 20);
      s.tick(tm + 120);
      s.tick(tm + 200);
      s.tick(tm + 501);
      assert(s.armed);
      ++seq;
      tm += 600;
    }
    assert(pulses[lane - 1] == 1);                   // khoi 1: chi U
    assert(pulses[LANES + lane - 1] == 1);           // khoi 2: chi R
    assert(s.first[lane - 1].count == 0 && s.second[lane - 1].count == 0);
  }
  assert(allOff() && faults.empty() && notes.empty());
  assert(Evs(events.begin(), events.begin() + 9) ==
         (Evs{{1, 1, "WAIT"}, {1, 1, "ACT"}, {2, 1, "PASS"}, {2, 2, "PASS"},
              {3, 1, "PASS"}, {3, 2, "WAIT"}, {3, 2, "ACT"}, {4, 1, "PASS"}, {4, 2, "PASS"}}));
  // Hat bi khoi 2 danh: dung cac seq ma AI gui R (3, 7, 11), khong hat nao khac.
  assert((seqsWith(2, "ACT") == Seqs{3, 7, 11}) && (seqsWith(1, "ACT") == Seqs{1, 5, 9}));
}

void ripe_unknown_at_block1() {
  auto s = makeRipe();
  go(s, 100); s.sensor(0, 100);          // khong co ITEM
  assert(s.armed && faults.empty() && allOff());
  assert(s.second[0].count == 1 && s.second[0].front().seq == 0 && s.second[0].front().route == 'X');
  go(s, 400);
  assert(notesAre({{NOTE_NOITEM, 1, 1, 1}}) && pulsesAre({0, 0, 0, 0, 0, 0}));   // khoi 1 khong danh
  go(s, 600); s.sensor(3, 600);          // hat do toi khoi 2: lay dung muc cua no, KHONG bi danh
  assert(s.second[0].count == 0 && s.channels[3].shots.count == 0);
  go(s, 1100);
  assert(pulsesAre({0, 0, 0, 0, 0, 0}) && allOff());                               // khoi 2 cung khong danh
  assert(events.empty() && notesAre({{NOTE_NOITEM, 1, 1, 1}}) && s.armed);
  // Hat la A di truoc hat chin B trong cung lan: A giu dung cho cua no, B moi la hat bi danh.
  s = makeRipe();
  go(s, 100); s.sensor(0, 100);          // A o khoi 1, khong co ITEM
  go(s, 150); assert(s.accept(1, 1, 'R', 150));
  go(s, 300); s.sensor(0, 300);          // B (R) qua khoi 1
  assert(s.second[0].count == 2);
  go(s, 700); s.sensor(3, 700);          // A o khoi 2
  go(s, 899); assert(pulsesAre({0, 0, 0, 0, 0, 0}));   // A khong bi danh
  go(s, 900); s.sensor(3, 900);          // B o khoi 2
  go(s, 999); assert(!levels[3]);
  go(s, 1000); assert(levels[3]);        // B bi danh sau Cho = 100 ms
  go(s, 1500);
  assert(pulsesAre({0, 0, 0, 1, 0, 0}) && s.armed && faults.empty());
  assert((events == Evs{{1, 1, "PASS"}, {1, 2, "WAIT"}, {1, 2, "ACT"}}) && notesAre({{NOTE_NOITEM, 1, 1, 1}}));
}

void ripe_unknown_at_block2() {
  auto s = makeRipe();
  go(s, 50); s.sensor(4, 50);            // khoi 2 lan 2, khong co gi dang cho
  assert(s.channels[4].shots.count == 0);   // khong hen phat nao
  go(s, 600);
  assert(pulsesAre({0, 0, 0, 0, 0, 0}) && allOff() && s.armed && faults.empty());
  assert(notesAre({{NOTE_NOITEM, 2, 2, 1}}) && events.empty());
  // Cam bien khoi 2 lan 3 nhay 40 lan: khong phat nao, 40 lan duoc gop thanh 2 dong ghi chu.
  s = makeRipe();
  for (int i = 0; i < 40; ++i) { go(s, i * 5); s.sensor(5, uint32_t(i * 5)); }
  go(s, 1200);
  assert(s.armed && faults.empty() && events.empty() && pulsesAre({0, 0, 0, 0, 0, 0}));
  assert((notes == Nts{{NOTE_NOITEM, 2, 3, 1}, {NOTE_NOITEM, 2, 3, 39}}));
  // Sau loat nhay, hat chin ke tiep van bi danh dung gio (solenoid khong he ban).
  assert(s.accept(1, 3, 'R', 1200));
  go(s, 1300); s.sensor(2, 1300);
  go(s, 2000); s.sensor(5, 2000);
  go(s, 2099); assert(!levels[5]);
  go(s, 2100); assert(levels[5]);
  go(s, 2180); assert(!levels[5] && pulsesAre({0, 0, 0, 0, 0, 1}));
}

void ripe_early_entry_at_block2() {
  // B (R) da qua khoi 1; mot hat la A (khoi 1 danh hut, hoac roi vao giua hai khoi) toi khoi 2 truoc B.
  auto s = makeRipe(); s.secondMinAge = 400;
  assert(s.accept(1, 1, 'R', 0));
  go(s, 100); s.sensor(0, 100);          // B qua khoi 1
  go(s, 300); s.sensor(3, 300);          // A o khoi 2: muc cua B moi 200 ms < 400 -> khong phai cua A
  assert(s.second[0].count == 1 && s.channels[3].shots.count == 0);   // muc cua B con nguyen, A khong bi danh
  go(s, 699);
  assert(pulsesAre({0, 0, 0, 0, 0, 0}));
  go(s, 700); s.sensor(3, 700);          // B: 600 ms -> khop, R bi danh
  go(s, 1300);
  assert(pulsesAre({0, 0, 0, 1, 0, 0}) && s.second[0].count == 0);
  assert((events == Evs{{1, 1, "PASS"}, {1, 2, "WAIT"}, {1, 2, "ACT"}}) && notesAre({{NOTE_EARLY, 2, 1, 1}}));
  // GIOI HAN DA BIET khi TAT bao ve (MinAge = 0): A lay nham muc R cua B va bi danh vao hat chin; B toi sau
  // thanh hat la, khong bi danh, chay toi cuoi bang. Day la ly do phai dat MIN / MAX truoc khi chay hat that.
  s = makeRipe();
  assert(s.accept(1, 1, 'R', 0));
  go(s, 100); s.sensor(0, 100);
  go(s, 300); s.sensor(3, 300);
  go(s, 700); s.sensor(3, 700);
  go(s, 1300);
  assert((events == Evs{{1, 1, "PASS"}, {1, 2, "WAIT"}, {1, 2, "ACT"}}) && notesAre({{NOTE_NOITEM, 2, 1, 1}}));
  assert(pulsesAre({0, 0, 0, 1, 0, 0}));
}

void ripe_expiry() {
  // Lenh R ma hat khong bao gio toi cam bien khoi 1: het han, khong danh gi, hat sau van dung.
  auto s = makeRipe();
  assert(s.accept(1, 1, 'R', 0));
  go(s, 7999); assert(s.first[0].count == 1 && events.empty());
  go(s, 8000);
  assert(s.first[0].count == 0 && eventsAre({{1, 1, "EXPIRED"}}) && s.armed && faults.empty());
  go(s, 9000); assert(s.accept(2, 1, 'R', 9000));
  go(s, 9100); s.sensor(0, 9100);
  go(s, 9500); s.sensor(3, 9500);
  go(s, 10100);
  assert((events == Evs{{1, 1, "EXPIRED"}, {2, 1, "PASS"}, {2, 2, "WAIT"}, {2, 2, "ACT"}}));
  assert(pulsesAre({0, 0, 0, 1, 0, 0}) && notes.empty());
  // Hat chin da qua khoi 1 nhung khong toi cam bien khoi 2 (roi khoi bang): muc het han, KHONG danh gi.
  s = makeRipe();
  assert(s.accept(1, 2, 'R', 0));
  go(s, 100); s.sensor(1, 100);
  go(s, 200); s.sensor(1, 200);          // mot hat la o khoi 1, cung khong toi khoi 2
  assert(s.second[1].count == 2);
  go(s, 15099); assert(s.second[1].count == 2);
  go(s, 15100); assert(s.second[1].count == 1);
  go(s, 15200); assert(s.second[1].count == 0 && s.armed && faults.empty());
  go(s, 15800);
  assert((events == Evs{{1, 1, "PASS"}, {1, 2, "EXPIRED"}}));
  assert((notes == Nts{{NOTE_NOITEM, 1, 2, 1}, {NOTE_EXPIRED, 2, 2, 1}}) && pulsesAre({0, 0, 0, 0, 0, 0}));
  // Cam bien khoi 2 lan 3 hong: 5 hat chin lien tiep qua khoi 1 ma khong toi khoi 2 -> loi, tat het
  // (neu khong, moi hat chin cua lan do lang le chay ra cuoi bang).
  s = makeRipe();
  for (uint32_t i = 0; i < 5; ++i) {
    go(s, long(i) * 100); assert(s.accept(i + 1, 3, 'R', i * 100));
    go(s, long(i) * 100 + 50); s.sensor(2, i * 100 + 50);
  }
  assert(s.second[2].count == 5);
  go(s, 15449); assert(s.armed && s.silent[5] == 4);
  go(s, 15450);
  assert(!s.armed && faults == Strs{"SENSOR_SILENT_K2L3"} && allOff() && pulsesAre({0, 0, 0, 0, 0, 0}));
}

void ripe_busy_block1_green_runs_to_end() {
  // Hai hat xanh sat nhau: khoi 1 bo phat thu hai. Hat xanh do toi khoi 2 voi nhom 'U': KHONG bi danh nhu hat chin.
  auto s = makeRipe();
  assert(s.accept(1, 1, 'U', 0) && s.accept(2, 1, 'U', 0));
  go(s, 10); s.sensor(0, 10);            // phat 1
  go(s, 200); s.sensor(0, 200);          // 190 ms < 80 + 300 -> solenoid se con ban
  assert((events == Evs{{1, 1, "WAIT"}, {1, 1, "ACT"}, {2, 1, "SKIP"}}));
  assert(s.second[0].count == 1 && s.second[0].front().seq == 2 && s.second[0].front().route == 'U');
  go(s, 900);
  assert(pulsesAre({1, 0, 0, 0, 0, 0}) && s.armed && faults.empty());
  go(s, 1000); s.sensor(3, 1000);        // hat U con sot toi khoi 2
  assert(s.second[0].count == 0 && s.channels[3].shots.count == 0);
  go(s, 1500);
  assert(pulsesAre({1, 0, 0, 0, 0, 0}));  // khoi 2 KHONG danh: hat xanh nay chay toi cuoi bang
  // ... va khoi 2 KHONG bao dong nao cho no (khong PASS): hat khong nam trong thung hat xanh, nen trong app lenh
  // do dung o "block1_SKIP" (het phien thanh "unconfirmed"), khong bi tinh la da giao dung cho.
  assert((events == Evs{{1, 1, "WAIT"}, {1, 1, "ACT"}, {2, 1, "SKIP"}}) && notes.empty());
  // Hat loai (D) di ngay sau no van bao PASS o khoi 2 nhu thuong: chi muc 'U' con sot la im lang.
  assert(s.accept(3, 1, 'D', 1500));
  go(s, 1600); s.sensor(0, 1600);
  go(s, 2000); s.sensor(3, 2000);
  go(s, 2500);
  assert((events == Evs{{1, 1, "WAIT"}, {1, 1, "ACT"}, {2, 1, "SKIP"}, {3, 1, "PASS"}, {3, 2, "PASS"}}));
  assert(pulsesAre({1, 0, 0, 0, 0, 0}) && notes.empty() && s.armed);
}

void ripe_busy_block2_ripe_runs_to_end() {
  // Hai hat chin sat nhau o khoi 2: phat thu hai bi bo, hat chin do chay toi cuoi bang (phia hat loai).
  auto s = makeRipe();
  assert(s.accept(1, 2, 'R', 0) && s.accept(2, 2, 'R', 0));
  go(s, 10); s.sensor(1, 10);
  go(s, 110); s.sensor(1, 110);          // ca hai qua khoi 1
  go(s, 500); s.sensor(4, 500);
  go(s, 600); s.sensor(4, 600);          // 100 ms sau: solenoid khoi 2 con ban
  go(s, 1200);
  assert(pulsesAre({0, 0, 0, 0, 1, 0}) && s.armed && faults.empty() && notes.empty());
  assert((events == Evs{{1, 1, "PASS"}, {2, 1, "PASS"}, {1, 2, "WAIT"}, {1, 2, "ACT"}, {2, 2, "SKIP"}}));
  // Dung nguong: cach nhau dung pulse + rest (380 ms) thi ca hai hat chin deu bi danh.
  s = makeRipe();
  assert(s.accept(1, 2, 'R', 0) && s.accept(2, 2, 'R', 0) && s.accept(3, 2, 'R', 0));
  go(s, 10); s.sensor(1, 10);
  go(s, 60); s.sensor(1, 60);
  go(s, 110); s.sensor(1, 110);
  go(s, 500); s.sensor(4, 500);
  go(s, 879); s.sensor(4, 879);          // 379 ms -> bo
  go(s, 880); s.sensor(4, 880);          // 380 ms -> nhan
  go(s, 1500);
  assert(pulsesAre({0, 0, 0, 0, 2, 0}) && s.armed && faults.empty());
  assert(has({2, 2, "SKIP"}) && has({3, 2, "ACT"}));
  // Hat loai (D) va hat chua chac (X) di qua khoi 2 luc solenoid dang danh hat chin: van chi la PASS.
  s = makeRipe();
  assert(s.accept(1, 1, 'R', 0) && s.accept(2, 1, 'D', 0) && s.accept(3, 1, 'X', 0));
  go(s, 10); s.sensor(0, 10);
  go(s, 60); s.sensor(0, 60);
  go(s, 110); s.sensor(0, 110);
  go(s, 500); s.sensor(3, 500);
  go(s, 550); s.sensor(3, 550);
  go(s, 600); s.sensor(3, 600);
  go(s, 1200);
  assert(pulsesAre({0, 0, 0, 1, 0, 0}) && notes.empty() && faults.empty());
  // (phat cua hat chin den han dung luc 600, truoc khi cam bien thay hat X)
  assert(Evs(events.begin() + 3, events.end()) ==
         (Evs{{1, 2, "WAIT"}, {2, 2, "PASS"}, {1, 2, "ACT"}, {3, 2, "PASS"}}));
}

void ripe_missed_by_block1_reaches_block2() {
  // Khoi 1 da danh (ACT) nhung hat xanh van con tren bang va toi cam bien khoi 2. Khong co gi dang cho:
  // KHONG danh (ke hoach cu thi danh).
  auto s = makeRipe();
  assert(s.accept(1, 1, 'U', 0));
  go(s, 10); s.sensor(0, 10);
  go(s, 500);
  assert(pulses[0] == 1 && s.second[0].count == 0);
  go(s, 900); s.sensor(3, 900);
  go(s, 1500);
  assert(pulsesAre({1, 0, 0, 0, 0, 0}) && notesAre({{NOTE_NOITEM, 2, 1, 1}}) && s.armed);
  // Co hat chin B di sau hat xanh do. Da dat SECOND_MIN_AGE: hat xanh khong lay duoc muc cua B KHI B di sau xa hon
  // (thoi gian di khoi 1 -> khoi 2) - MIN; o day hat xanh di 590 ms, MIN = 400, B di sau 390 ms > 190 ms.
  // B di sau GAN hon thi hat xanh van bi danh: xem ripe_limit_missed_green_with_close_ripe_follower().
  s = makeRipe(); s.secondMinAge = 400;
  assert(s.accept(1, 1, 'U', 0) && s.accept(2, 1, 'R', 0));
  go(s, 10); s.sensor(0, 10);            // hat xanh: khoi 1 danh (nhung danh hut)
  go(s, 400); s.sensor(0, 400);          // B qua khoi 1
  go(s, 600); s.sensor(3, 600);          // hat xanh toi khoi 2: muc cua B moi 200 ms -> EARLY, khong danh
  assert(s.second[0].count == 1 && s.channels[3].shots.count == 0);
  go(s, 1000); s.sensor(3, 1000);        // B toi khoi 2: khop, bi danh
  go(s, 1600);
  assert(pulsesAre({1, 0, 0, 1, 0, 0}) && notesAre({{NOTE_EARLY, 2, 1, 1}}) && has({2, 2, "ACT"}));
}

void ripe_policy_b() {
  // Chinh sach B + ke hoach moi: cac loi giong ban 4 lan; khi moi thu khop thi khoi 2 chi danh R.
  auto s = makeRipe(true); s.sensor(3, 0); assert(!s.armed && faults == Strs{"UNMATCHED_SENSOR2"});
  assert(pulsesAre({0, 0, 0, 0, 0, 0}));
  s = makeRipe(true); s.sensor(0, 0); assert(!s.armed && faults == Strs{"UNMATCHED_SENSOR1"});
  s = makeRipe(true);
  assert(s.accept(1, 1, 'R', 0) && s.accept(2, 1, 'R', 0));
  s.sensor(0, 0); s.sensor(0, 0); s.sensor(3, 0); s.sensor(3, 0);     // hai hat chin sat nhau o khoi 2
  s.tick(100); s.tick(101);
  assert(!s.armed && faults == Strs{"PULSE_OVERLAP"} && allOff());
  s = makeRipe(true); assert(s.accept(1, 1, 'R', 0)); s.tick(8000);
  assert(!s.armed && faults == Strs{"STALE_QUEUE"});
  s = makeRipe(true); assert(s.accept(1, 1, 'R', 0)); s.sensor(0, 8000);
  assert(!s.armed && faults == Strs{"STALE_ITEM"});
  s = makeRipe(true);
  uint32_t seq = 1, tm = 0;
  for (char r : {'U', 'D', 'R', 'X'}) {
    assert(s.accept(seq, 2, r, tm));
    s.sensor(1, tm + 10);
    if (r != 'U') s.sensor(4, tm + 20);
    s.tick(tm + 120); s.tick(tm + 200); s.tick(tm + 501);
    ++seq;
    tm += 600;
  }
  assert(s.armed && pulsesAre({0, 1, 0, 0, 1, 0}) && notes.empty() && faults.empty());
  assert((seqsWith(1, "ACT") == Seqs{1}) && (seqsWith(2, "ACT") == Seqs{3}));
}

void ripe_touching_fruit_one_detection() {
  // GIOI HAN DA BIET: hai hat dinh nhau (U roi R), cam bien khoi 1 chi thay MOT canh, ITEM cua hat R nam lai.
  // Hat ke tiep (D) lay nham ITEM thua do va bi khoi 2 danh vao hat chin.
  auto s = makeRipe();
  assert(s.accept(1, 1, 'U', 0) && s.accept(2, 1, 'R', 0));
  go(s, 100); s.sensor(0, 100);
  assert(s.first[0].count == 1);
  go(s, 3000); assert(s.accept(3, 1, 'D', 3000));
  go(s, 3100); s.sensor(0, 3100);        // hat 3 (D) lay ITEM con thua cua hat 2 (R)
  go(s, 3500); s.sensor(3, 3500);
  go(s, 4000);
  assert(has({2, 2, "ACT"}) && pulsesAre({1, 0, 0, 1, 0, 0}));
  // MAX dat sat thoi gian di that: ITEM thua het han truoc khi hat sau toi -> hat D khong bi danh.
  s = makeRipe(); s.firstMaxAge = 2000;
  assert(s.accept(1, 1, 'U', 0) && s.accept(2, 1, 'R', 0));
  go(s, 100); s.sensor(0, 100);
  go(s, 2000);
  assert(has({2, 1, "EXPIRED"}) && s.first[0].count == 0);
  go(s, 3000); assert(s.accept(3, 1, 'D', 3000));
  go(s, 3100); s.sensor(0, 3100);
  go(s, 3500); s.sensor(3, 3500);
  go(s, 4000);
  assert(has({3, 2, "PASS"}) && pulsesAre({1, 0, 0, 0, 0, 0}) && s.armed);
}

// ---- GIOI HAN DA BIET cua ke hoach moi (review 09/10/2026). Core chi bao dam "moi phat o khoi 2 thuoc ve mot LENH R".
// Hat va lenh duoc ghep theo THU TU trong lan; ba ham duoi day ghi lai dung dau vao lam mot hat KHONG chin bi danh
// vao thung hat chin, va MIN / MAX giup duoc toi dau. Day khong phai loi cua code: neu mot ngay cac phep thu nay
// doi ket qua thi hanh vi cua may da doi, phai viet lai huong dan.
void ripe_limit_stranger_ahead_of_ripe() {
  // MIN / MAX mac dinh: mot hat AI KHONG bao (hat la) di truoc hat chin 300 ms trong cung lan. O khoi 1 hat la lay
  // ITEM 'R' cua hat chin; o khoi 2 chinh hat la bi danh. Hat chin that lay muc khong seq: khong bi danh va khong
  // co dong nao o khoi 2.
  auto s = makeRipe();
  assert(s.accept(1, 1, 'R', 0));
  go(s, 2700); s.sensor(0, 2700);        // hat la o khoi 1
  assert((events == Evs{{1, 1, "PASS"}}) && s.second[0].count == 1 && s.second[0].front().seq == 1);
  go(s, 3000); s.sensor(0, 3000);        // hat chin o khoi 1: khong con ITEM nao
  assert(s.second[0].count == 2);
  go(s, 4700); s.sensor(3, 4700);        // hat la o khoi 2: lay muc R
  go(s, 4799); assert(!levels[3]);
  go(s, 4800); assert(levels[3]);        // solenoid K2L1 danh HAT LA
  go(s, 5000); s.sensor(3, 5000);        // hat chin o khoi 2: lay muc khong seq
  go(s, 6000);
  assert(pulsesAre({0, 0, 0, 1, 0, 0}) && s.armed && faults.empty() && s.second[0].count == 0);
  assert((events == Evs{{1, 1, "PASS"}, {1, 2, "WAIT"}, {1, 2, "ACT"}}) && notesAre({{NOTE_NOITEM, 1, 1, 1}}));
  // Da dat MIN / MAX (70% / 130% cua 3000 ms va 2000 ms). Hat la di truoc 1000 ms: ITEM moi 2000 ms < 2100 -> hat la
  // chi nhan ghi chu EARLY va mot muc khong seq; hat chin lay dung ITEM cua no va la hat bi danh.
  s = makeRipe(); s.firstMinAge = 2100; s.firstMaxAge = 3900; s.secondMinAge = 1400; s.secondMaxAge = 2600;
  assert(s.accept(1, 1, 'R', 0));
  go(s, 2000); s.sensor(0, 2000);        // hat la o khoi 1
  go(s, 3000); s.sensor(0, 3000);        // hat chin o khoi 1
  go(s, 4000); s.sensor(3, 4000);        // hat la o khoi 2: khong danh
  go(s, 4999); assert(pulsesAre({0, 0, 0, 0, 0, 0}));
  go(s, 5000); s.sensor(3, 5000);        // hat chin o khoi 2
  go(s, 5099); assert(!levels[3]);
  go(s, 5100); assert(levels[3]);
  go(s, 6000);
  assert(pulsesAre({0, 0, 0, 1, 0, 0}) && notesAre({{NOTE_EARLY, 1, 1, 1}}) && s.armed && faults.empty());
  assert((events == Evs{{1, 1, "PASS"}, {1, 2, "WAIT"}, {1, 2, "ACT"}}));
  // ... nhung hat la di truoc chi 300 ms (gan hon MAX - MIN) thi VAN lay nham ITEM, du da dat MIN / MAX.
  s = makeRipe(); s.firstMinAge = 2100; s.firstMaxAge = 3900; s.secondMinAge = 1400; s.secondMaxAge = 2600;
  assert(s.accept(1, 1, 'R', 0));
  go(s, 2700); s.sensor(0, 2700);
  go(s, 3000); s.sensor(0, 3000);
  go(s, 4700); s.sensor(3, 4700);
  go(s, 4800); assert(levels[3]);        // hat la bi danh nhu hat chin
  go(s, 5000); s.sensor(3, 5000);
  go(s, 6000);
  assert(pulsesAre({0, 0, 0, 1, 0, 0}) && notesAre({{NOTE_NOITEM, 1, 1, 1}}) && s.armed);
  // Chinh sach B KHONG chan duoc: hat la gap mot ITEM dang cho la "khop", khong phai loi. May chi dung khi mot hat
  // sau do toi cam bien ma hang doi trong; truoc luc do hat la da bi danh vao thung hat chin.
  s = makeRipe(true);
  assert(s.accept(1, 1, 'R', 0));
  go(s, 2500); assert(s.accept(2, 1, 'D', 2500));
  go(s, 2700); s.sensor(0, 2700);        // hat la lay ITEM 1 (R): khong loi
  go(s, 3000); s.sensor(0, 3000);        // hat chin lay ITEM 2 (D): khong loi
  assert(s.armed && faults.empty());
  go(s, 4700); s.sensor(3, 4700);
  go(s, 4800); assert(levels[3] && s.armed);   // hat la bi danh nhu hat chin
  go(s, 5000); s.sensor(3, 5000);        // hat chin: muc D -> di qua
  go(s, 5500); s.sensor(0, 5500);        // hat loai toi khoi 1: hang doi trong -> luc nay moi loi
  assert(!s.armed && faults == Strs{"UNMATCHED_SENSOR1"} && allOff() && pulsesAre({0, 0, 0, 1, 0, 0}));
  assert(has({1, 2, "ACT"}) && has({2, 2, "PASS"}));
}

void ripe_limit_missed_green_with_close_ripe_follower() {
  // Khoi 1 DA DANH hat xanh nhung hat van con tren bang (danh hut): firmware khong con muc nao cho no. Hat chin di
  // sau no 300 ms. Da dat SECOND_MIN_AGE = 1400, MAX = 2600 (70% / 130% cua 2000 ms). Toi khoi 2, muc cua hat chin
  // da 1700 ms tuoi >= 1400 -> hat XANH lay muc do va bi danh vao thung hat chin; hat chin khong con gi dang cho.
  auto s = makeRipe(); s.secondMinAge = 1400; s.secondMaxAge = 2600;
  assert(s.accept(1, 1, 'U', 0));
  go(s, 300); assert(s.accept(2, 1, 'R', 300));
  go(s, 3000); s.sensor(0, 3000);        // hat xanh: khoi 1 hen phat (va danh hut)
  assert(s.channels[0].shots.count == 1 && s.second[0].count == 0);
  go(s, 3300); s.sensor(0, 3300);        // hat chin qua khoi 1
  go(s, 5000); s.sensor(3, 5000);        // HAT XANH toi khoi 2
  assert(s.channels[3].shots.count == 1 && s.channels[3].shots.front().seq == 2);
  go(s, 5099); assert(!levels[3]);
  go(s, 5100); assert(levels[3]);        // solenoid K2L1 danh hat xanh
  go(s, 5300); s.sensor(3, 5300);        // hat chin: khong con gi dang cho -> khong danh
  go(s, 6500);
  assert(pulsesAre({1, 0, 0, 1, 0, 0}) && s.armed && faults.empty());
  assert((events == Evs{{1, 1, "WAIT"}, {1, 1, "ACT"}, {2, 1, "PASS"}, {2, 2, "WAIT"}, {2, 2, "ACT"}}));
  assert(notesAre({{NOTE_NOITEM, 2, 1, 1}}));
  // Hat chin di sau 800 ms (xa hon thoi gian di - MIN = 600 ms): muc cua no moi 1200 ms < 1400 -> hat xanh chi nhan
  // ghi chu EARLY, khong bi danh; hat chin bi danh dung.
  s = makeRipe(); s.secondMinAge = 1400; s.secondMaxAge = 2600;
  assert(s.accept(1, 1, 'U', 0));
  go(s, 800); assert(s.accept(2, 1, 'R', 800));
  go(s, 3000); s.sensor(0, 3000);
  go(s, 3800); s.sensor(0, 3800);
  go(s, 5000); s.sensor(3, 5000);        // hat xanh o khoi 2: EARLY
  assert(s.channels[3].shots.count == 0 && s.second[0].count == 1);
  go(s, 5800); s.sensor(3, 5800);        // hat chin o khoi 2
  go(s, 5899); assert(!levels[3]);
  go(s, 5900); assert(levels[3]);
  go(s, 7000);
  assert(pulsesAre({1, 0, 0, 1, 0, 0}) && notesAre({{NOTE_EARLY, 2, 1, 1}}) && has({2, 2, "ACT"}) && s.armed);
}

void ripe_limit_extra_edge_at_block2() {
  // MIN / MAX mac dinh: MOT canh thua o cam bien khoi 2 (ban tay, la, hat nay) khi muc cua hat chin dang cho.
  // Solenoid danh vao cho trong; hat chin that lay muc cua hat loai di sau no -> khong bi danh.
  auto s = makeRipe();
  assert(s.accept(1, 1, 'R', 0));
  go(s, 1500); assert(s.accept(2, 1, 'D', 1500));
  go(s, 3000); s.sensor(0, 3000);        // hat chin qua khoi 1
  go(s, 4000); s.sensor(3, 4000);        // CANH THUA o khoi 2
  go(s, 4099); assert(!levels[3]);
  go(s, 4100); assert(levels[3]);        // danh vao cho trong
  go(s, 4500); s.sensor(0, 4500);        // hat loai qua khoi 1
  go(s, 5000); s.sensor(3, 5000);        // hat chin: lay muc cua hat loai -> di qua
  go(s, 6500); s.sensor(3, 6500);        // hat loai: khong con muc nao
  go(s, 7500);
  assert(pulsesAre({0, 0, 0, 1, 0, 0}) && s.armed && faults.empty());
  assert((events == Evs{{1, 1, "PASS"}, {1, 2, "WAIT"}, {1, 2, "ACT"}, {2, 1, "PASS"}, {2, 2, "PASS"}}));
  assert(notesAre({{NOTE_NOITEM, 2, 1, 1}}));
  // Da dat MIN / MAX cho doan khoi 1 -> khoi 2 (1400 / 2600): canh thua chi la ghi chu EARLY; hat chin bi danh dung,
  // hat loai di qua.
  s = makeRipe(); s.secondMinAge = 1400; s.secondMaxAge = 2600;
  assert(s.accept(1, 1, 'R', 0));
  go(s, 1500); assert(s.accept(2, 1, 'D', 1500));
  go(s, 3000); s.sensor(0, 3000);
  go(s, 4000); s.sensor(3, 4000);        // canh thua: muc moi 1000 ms < 1400
  assert(s.channels[3].shots.count == 0 && s.second[0].count == 1);
  go(s, 4500); s.sensor(0, 4500);
  go(s, 4999); assert(pulsesAre({0, 0, 0, 0, 0, 0}));
  go(s, 5000); s.sensor(3, 5000);        // hat chin: 2000 ms -> danh
  go(s, 5100); assert(levels[3]);
  go(s, 6500); s.sensor(3, 6500);        // hat loai: 2000 ms -> di qua
  go(s, 7500);
  assert(pulsesAre({0, 0, 0, 1, 0, 0}) && notesAre({{NOTE_EARLY, 2, 1, 1}}) && s.armed && faults.empty());
  assert((events == Evs{{1, 1, "PASS"}, {2, 1, "PASS"}, {1, 2, "WAIT"}, {1, 2, "ACT"}, {2, 2, "PASS"}}));
}

void ripe_block2_fires_only_for_ripe_items() {
  // 20000 su kien ngau nhien o ke hoach moi (chinh sach A va B). BAT BIEN CHINH:
  //   - moi phat danh duoc hen o khoi 2 deu co seq, va seq do la mot ITEM ma AI gui nhom R;
  //   - moi lan mot ngo ra khoi 2 bat len khi dang ARM deu kem dung mot dong EVENT ...:2:ACT cua mot seq nhom R;
  //   - khong dong ghi chu BUSY nao (khoi 2 khong bao gio hen phat cho hat khong co lenh).
  // (Chuoi ngau nhien khac ban Python; bat bien thi giong.)
  std::mt19937 rng(20261010);
  auto pick = [&](int lo, int hi) { return int(rng() % uint32_t(hi - lo + 1)) + lo; };
  const int steps[] = {1, 1, 1, 2, 5, 17};
  const char routes[] = {'U', 'D', 'R', 'X'};
  for (bool strict : {false, true}) {
    auto s = makeRipe(strict);
    if (!strict) { s.firstMinAge = pick(0, 1) ? 150 : 0; s.secondMinAge = pick(0, 1) ? 150 : 0; }
    std::vector<char> routeOf(1, 0);     // routeOf[seq]
    uint32_t seq = 0;
    long t = 0;
    int hits2 = 0;
    for (int step = 0; step < 20000; ++step) {
      t += steps[pick(0, 5)];
      bool before[CHANNELS];
      std::copy(levels, levels + CHANNELS, before);
      const size_t nEvents = events.size();
      const bool wasArmed = s.armed;
      s.tick(uint32_t(t));
      int turnedOn = 0, acts = 0;
      for (int ch = LANES; ch < CHANNELS; ++ch) if (levels[ch] && !before[ch]) ++turnedOn;
      for (size_t i = nEvents; i < events.size(); ++i) {
        if (events[i].stage != 2 || events[i].action != "ACT") continue;
        ++acts;
        assert(routeOf[events[i].seq] == 'R');             // khoi 2 chi danh hat AI bao la chin
      }
      assert(turnedOn == acts);
      if (turnedOn) assert(wasArmed);
      hits2 += acts;
      const int what = pick(0, 99);
      if (what < 30 && s.armed) {
        routeOf.push_back(routes[pick(0, 3)]);
        ++seq;
        s.accept(seq, uint8_t(pick(1, 3)), routeOf[seq], uint32_t(t));
      } else if (what < 80) {
        s.sensor(uint8_t(pick(0, 5)), uint32_t(t));
      } else if (what < 82) {
        s.stop();
      } else if (what < 87) {
        if (!s.armed) s.arm();
      }
      for (int ch = LANES; ch < CHANNELS; ++ch) {
        const Ring<Shot, 8>& q = s.channels[ch].shots;
        for (size_t i = 0; i < q.count; ++i) {
          const Shot& shot = q.data[(q.head + i) % 8];
          assert(shot.seq != 0 && routeOf[shot.seq] == 'R');   // khong hen phat nao cho hat khong chin
        }
      }
    }
    if (!strict) assert(hits2 > 5);        // chuoi ngau nhien co thuc su ban hat chin (ban Python: 34 den 169 phat)
    for (const Nt& n : notes) assert(n.kind != NOTE_BUSY);
    s.stop();
    assert(allOff());
  }
}

// ------------------------------------------------------------------ KE HOACH 'T' (khoi 2 danh TAT CA)
// Moi ham t_* tao may bang makeAll(). Bat bien can giu: moi lan cam bien khoi 2 thay vat khi dang ARM la mot
// phat cho solenoid khoi 2 cua lan do (tru khi solenoid con ban); khoi 1 khong doi.
// Tung ham co ban cung ten trong mo hinh Python (fw5/model/run_scenarios.py).
SorterCore3 makePlan(bool strict, bool ripe, bool all) {
  const bool keepRipe = planRipe, keepAll = planAll;
  planRipe = ripe;
  planAll = all;
  SorterCore3 s = make(strict);
  planRipe = keepRipe;
  planAll = keepAll;
  return s;
}
SorterCore3 makeAll(bool strict = false) { return makePlan(strict, false, true); }
int noteSum(int kind) {
  int n = 0;
  for (const Nt& note : notes) if (note.kind == kind) n += note.count;
  return n;
}

void t_core_default_is_plan_t() {
  // Mac dinh cua core (sketch khong gan gi): block2HitsAll = true VA block2HitsRipe = true. block2HitsAll thang:
  // do la ke hoach 'T', khoi 2 danh ca hat kho lan vat khong co lenh.
  assert(SorterCore3().block2HitsAll && SorterCore3().block2HitsRipe);
  auto s = makePlan(false, true, true);
  assert(s.accept(1, 1, 'D', 0));
  go(s, 10); s.sensor(0, 10);
  go(s, 500); s.sensor(3, 500);              // hat kho o khoi 2: bi danh du block2HitsRipe = true
  go(s, 600); assert(levels[3]);
  go(s, 1000); s.sensor(4, 1000);            // vat khong co lenh o khoi 2 lan 2: bi danh
  go(s, 1100); assert(levels[4]);
  go(s, 1600);
  assert(pulsesAre({0, 0, 0, 1, 1, 0}) && s.armed && faults.empty());
  assert(eventsAre({{1, 1, "PASS"}, {1, 2, "WAIT"}, {1, 2, "ACT"}}) && notesAre({{NOTE_NOITEM, 2, 2, 1}}));
}

void t_all_routes_all_lanes() {
  auto s = makeAll();
  uint32_t seq = 1, tm = 0;
  for (uint8_t lane = 1; lane <= LANES; ++lane) {
    for (char r : {'U', 'D', 'R', 'X'}) {
      assert(s.accept(seq, lane, r, tm));
      assert(s.accept(seq, lane, r, tm));            // ACK lap lai
      assert(s.first[lane - 1].count == 1);
      s.sensor(lane - 1, tm + 10);
      if (r != 'U') s.sensor(LANES + lane - 1, tm + 20);
      // Ngay sau cam bien khoi 2: moi hat khong xanh deu co mot phat dang cho, mang dung seq cua no.
      Ring<Shot, 8>& shots = s.channels[LANES + lane - 1].shots;
      assert(shots.count == (r == 'U' ? 0U : 1U));
      if (r != 'U') assert(shots.front().seq == seq);
      s.tick(tm + 120);
      s.tick(tm + 200);
      s.tick(tm + 501);
      assert(s.armed);
      ++seq;
      tm += 600;
    }
    assert(pulses[lane - 1] == 1);                   // khoi 1: chi U
    assert(pulses[LANES + lane - 1] == 3);           // khoi 2: D, R va X
    assert(s.first[lane - 1].count == 0 && s.second[lane - 1].count == 0);
  }
  assert(allOff() && faults.empty() && notes.empty());
  const Evs head = {{1, 1, "WAIT"}, {1, 1, "ACT"},
                    {2, 1, "PASS"}, {2, 2, "WAIT"}, {2, 2, "ACT"},
                    {3, 1, "PASS"}, {3, 2, "WAIT"}, {3, 2, "ACT"},
                    {4, 1, "PASS"}, {4, 2, "WAIT"}, {4, 2, "ACT"}};
  assert(events.size() >= head.size() && std::equal(head.begin(), head.end(), events.begin()));
  // Hat bi khoi 2 danh: moi seq khong phai U; hat bi khoi 1 danh: dung cac seq U. Khoi 2 khong co dong PASS nao.
  assert(seqsWith(2, "ACT") == Seqs({2, 3, 4, 6, 7, 8, 10, 11, 12}));
  assert(seqsWith(1, "ACT") == Seqs({1, 5, 9}));
  assert(seqsWith(2, "PASS").empty());
}

void t_unknown_fruit_is_hit() {
  { // (a) Hat khong co ITEM o khoi 1: khoi 1 KHONG danh (nhu cu), giu cho trong hang doi khoi 2; khoi 2 DANH.
    auto s = makeAll();
    go(s, 100); s.sensor(0, 100);
    assert(s.armed && faults.empty() && allOff());
    assert(s.second[0].count == 1 && s.second[0].front().seq == 0 && s.second[0].front().route == 'X');
    go(s, 400);
    assert(notesAre({{NOTE_NOITEM, 1, 1, 1}}) && pulsesAre({0, 0, 0, 0, 0, 0}));   // khoi 1 khong danh
    go(s, 600); s.sensor(3, 600);            // toi khoi 2: lay dung muc cua no va bi danh
    assert(s.second[0].count == 0 && s.channels[3].shots.count == 1 && s.channels[3].shots.front().seq == 0);
    go(s, 699); assert(!levels[3]);
    go(s, 700); assert(levels[3]);
    go(s, 1100);
    assert(pulsesAre({0, 0, 0, 1, 0, 0}) && allOff());
    assert(events.empty() && notesAre({{NOTE_NOITEM, 1, 1, 1}}) && s.armed);
  }
  { // (b) Khong co gi dang cho o khoi 2 (ban tay, vat la, hat khoi 1 danh hut): ghi chu NOITEM va VAN danh.
    auto s = makeAll();
    go(s, 50); s.sensor(4, 50);
    assert(s.channels[4].shots.count == 1 && s.channels[4].shots.front().seq == 0);
    go(s, 149); assert(!levels[4]);
    go(s, 150); assert(levels[4]);
    go(s, 600);
    assert(pulsesAre({0, 0, 0, 0, 1, 0}) && allOff() && s.armed && faults.empty());
    assert(notesAre({{NOTE_NOITEM, 2, 2, 1}}) && events.empty());
  }
  { // (c) Cam bien khoi 2 lan 3 nhay 40 lan cach nhau 5 ms: phat dau duoc hen, 39 lan sau solenoid con ban -> bo
    //     (ghi chu BUSY), khong loi, dung MOT xung.
    auto s = makeAll();
    for (int i = 0; i < 40; ++i) {
      go(s, i * 5); s.sensor(5, uint32_t(i * 5));
      assert(s.channels[5].shots.count + (s.channels[5].phase ? 1U : 0U) == 1U);
    }
    go(s, 1500);
    assert(s.armed && faults.empty() && pulsesAre({0, 0, 0, 0, 0, 1}) && events.empty());
    assert(noteSum(NOTE_NOITEM) == 1 && noteSum(NOTE_BUSY) == 39);
  }
  { // (d) Chi co muc con qua moi (da dat MIN): ghi chu EARLY, VAN danh, muc do nam lai cho hat cua no.
    auto s = makeAll(); s.secondMinAge = 400;
    assert(s.accept(1, 1, 'R', 0));
    go(s, 100); s.sensor(0, 100);            // hat chin qua khoi 1
    go(s, 300); s.sensor(3, 300);            // vat la o khoi 2: muc cua hat chin moi 200 ms
    assert(s.second[0].count == 1 && s.channels[3].shots.count == 1 && s.channels[3].shots.front().seq == 0);
    go(s, 400); assert(levels[3]);
    go(s, 800); s.sensor(3, 800);            // hat chin o khoi 2: khop muc cua no
    assert(s.second[0].count == 0 && s.channels[3].shots.count == 1 && s.channels[3].shots.front().seq == 1);
    go(s, 900); assert(levels[3]);
    go(s, 1400);
    assert(pulsesAre({0, 0, 0, 2, 0, 0}) && s.armed && faults.empty());
    assert(eventsAre({{1, 1, "PASS"}, {1, 2, "WAIT"}, {1, 2, "ACT"}}) && notesAre({{NOTE_EARLY, 2, 1, 1}}));
  }
}

void t_green_past_block1_is_hit_at_block2() {
  { // (a) Hat xanh ma khoi 1 BO PHAT vi solenoid con ban: di tiep voi nhom 'U', khoi 2 danh.
    auto s = makeAll();
    assert(s.accept(1, 1, 'U', 0) && s.accept(2, 1, 'U', 0));
    go(s, 10); s.sensor(0, 10);
    go(s, 110); s.sensor(0, 110);            // hat xanh thu hai, 100 ms sau: solenoid khoi 1 con ban
    assert(s.second[0].count == 1 && s.second[0].front().seq == 2 && s.second[0].front().route == 'U');
    go(s, 600); s.sensor(3, 600);
    assert(s.channels[3].shots.count == 1 && s.channels[3].shots.front().seq == 2);
    go(s, 700); assert(levels[3]);
    go(s, 1100);
    assert(pulsesAre({1, 0, 0, 1, 0, 0}) && s.armed && faults.empty() && notes.empty());
    assert(eventsAre({{1, 1, "WAIT"}, {1, 1, "ACT"}, {2, 1, "SKIP"}, {2, 2, "WAIT"}, {2, 2, "ACT"}}));
  }
  { // (b) Hat xanh ma khoi 1 da danh nhung HUT: toi khoi 2 khong con muc nao -> ghi chu NOITEM, khoi 2 danh.
    auto s = makeAll();
    assert(s.accept(1, 1, 'U', 0));
    go(s, 10); s.sensor(0, 10);
    go(s, 500); assert(pulses[0] == 1 && s.second[0].count == 0);
    go(s, 900); s.sensor(3, 900);
    go(s, 999); assert(!levels[3]);
    go(s, 1000); assert(levels[3]);
    go(s, 1500);
    assert(pulsesAre({1, 0, 0, 1, 0, 0}) && s.armed && faults.empty());
    assert(eventsAre({{1, 1, "WAIT"}, {1, 1, "ACT"}}) && notesAre({{NOTE_NOITEM, 2, 1, 1}}));
  }
  { // (c) Hat xanh danh hut, hat chin di sau gan (truong hop "gioi han" cua ke hoach 'R'): o ke hoach 'T' CA HAI
    //     deu bi khoi 2 danh; chi co dong EVENT cua seq 2 den som hon mot hat.
    auto s = makeAll();
    assert(s.accept(1, 1, 'U', 0) && s.accept(2, 1, 'R', 0));
    go(s, 10); s.sensor(0, 10);
    go(s, 400); s.sensor(0, 400);            // hat chin qua khoi 1
    go(s, 600); s.sensor(3, 600);            // hat xanh (danh hut) o khoi 2: lay muc cua hat chin, bi danh
    go(s, 700); assert(levels[3]);
    go(s, 1000); s.sensor(3, 1000);          // hat chin o khoi 2: khong con muc nao, VAN bi danh
    go(s, 1100); assert(levels[3]);
    go(s, 1600);
    assert(pulsesAre({1, 0, 0, 2, 0, 0}) && s.armed && faults.empty());
    assert(eventsAre({{1, 1, "WAIT"}, {1, 1, "ACT"}, {2, 1, "PASS"}, {2, 2, "WAIT"}, {2, 2, "ACT"}}));
    assert(notesAre({{NOTE_NOITEM, 2, 1, 1}}));
  }
}

void t_busy_block2_skips_the_shot() {
  // Hai hat cach nhau 100 ms o khoi 2: phat thu hai bi bo (EVENT SKIP), khong loi; hat do chay toi cuoi bang.
  auto s = makeAll();
  assert(s.accept(1, 2, 'R', 0) && s.accept(2, 2, 'D', 0));
  go(s, 10); s.sensor(1, 10);
  go(s, 110); s.sensor(1, 110);
  go(s, 500); s.sensor(4, 500);
  go(s, 600); s.sensor(4, 600);              // solenoid khoi 2 lan 2 vua bat dau danh hat truoc
  assert(s.second[1].count == 0 && s.channels[4].shots.count == 0);
  go(s, 1200);
  assert(pulsesAre({0, 0, 0, 0, 1, 0}) && s.armed && faults.empty() && notes.empty());
  assert(eventsAre({{1, 1, "PASS"}, {2, 1, "PASS"}, {1, 2, "WAIT"}, {1, 2, "ACT"}, {2, 2, "SKIP"}}));
  // Vat khong co lenh toi luc solenoid con ban: ghi chu BUSY, khong danh; lan sau solenoid ranh thi danh lai.
  go(s, 1300); s.sensor(4, 1300);            // khong co muc: NOITEM + danh
  go(s, 1350); s.sensor(4, 1350);            // 50 ms sau: con ban -> BUSY
  go(s, 2000); s.sensor(4, 2000);            // da ranh: danh
  go(s, 2600);
  assert(pulsesAre({0, 0, 0, 0, 3, 0}) && s.armed && faults.empty() && allOff());
  assert(notesAre({{NOTE_NOITEM, 2, 2, 1}, {NOTE_BUSY, 2, 2, 1}, {NOTE_NOITEM, 2, 2, 1}}));
  assert(events.size() == 5);
}

void t_expiry() {
  { // (a) Muc trong hang doi khoi 2 het han ma cam bien khoi 2 khong thay gi: bo, KHONG danh gi.
    auto s = makeAll(); s.secondMaxAge = 2000;
    assert(s.accept(1, 1, 'R', 0));
    go(s, 10); s.sensor(0, 10);
    go(s, 2009); assert(s.second[0].count == 1);
    go(s, 2010); assert(s.second[0].count == 0 && eventsAre({{1, 1, "PASS"}, {1, 2, "EXPIRED"}}));
    go(s, 2400); assert(pulsesAre({0, 0, 0, 0, 0, 0}) && s.armed);
    // Sau khi muc da het han, vat di qua cam bien khoi 2 van bi danh (khong co muc: NOITEM).
    go(s, 2500); s.sensor(3, 2500);
    go(s, 2600); assert(levels[3]);
    go(s, 3000);
    assert(pulsesAre({0, 0, 0, 1, 0, 0}) && faults.empty() && notesAre({{NOTE_NOITEM, 2, 1, 1}}));
    assert(eventsAre({{1, 1, "PASS"}, {1, 2, "EXPIRED"}}));
  }
  { // (b) ITEM het han o khoi 1: nhu cu, khong danh gi.
    auto s = makeAll(); s.firstMaxAge = 2000;
    assert(s.accept(1, 1, 'U', 0) && s.accept(2, 2, 'D', 0));
    go(s, 2100);
    assert(eventsAre({{1, 1, "EXPIRED"}, {2, 1, "EXPIRED"}}) && pulsesAre({0, 0, 0, 0, 0, 0}) && s.armed);
  }
  { // (c) Cam bien khoi 2 lan 3 im lang: 5 muc lien tiep het han -> loi SENSOR_SILENT_K2L3 nhu cu, khong danh gi.
    auto s = makeAll(); s.secondMaxAge = 2000;
    const char routes[] = {'R', 'D', 'X', 'R', 'D'};
    for (uint32_t i = 1; i <= 5; ++i) assert(s.accept(i, 3, routes[i - 1], 0));
    for (int i = 1; i <= 5; ++i) { go(s, 10 * i); s.sensor(2, uint32_t(10 * i)); }
    go(s, 2049); assert(s.armed && faults.empty());
    go(s, 2050);
    assert(!s.armed && faults == Strs({"SENSOR_SILENT_K2L3"}) && allOff() && pulsesAre({0, 0, 0, 0, 0, 0}));
  }
}

void t_policy_b() {
  // Chinh sach B + ke hoach 'T': cac loi giong ban 4 lan (khong doi); khi moi thu khop thi khoi 2 danh moi hat.
  { auto s = makeAll(true); s.sensor(3, 0); assert(!s.armed && faults == Strs({"UNMATCHED_SENSOR2"}));
    assert(pulsesAre({0, 0, 0, 0, 0, 0})); }
  { auto s = makeAll(true); s.sensor(0, 0); assert(!s.armed && faults == Strs({"UNMATCHED_SENSOR1"})); }
  { auto s = makeAll(true);
    assert(s.accept(1, 1, 'R', 0) && s.accept(2, 1, 'D', 0));
    s.sensor(0, 0); s.sensor(0, 0); s.sensor(3, 0); s.sensor(3, 0);    // hai hat sat nhau o khoi 2
    s.tick(100); s.tick(101);
    assert(!s.armed && faults == Strs({"PULSE_OVERLAP"}) && allOff()); }
  { auto s = makeAll(true); assert(s.accept(1, 1, 'R', 0)); s.tick(8000);
    assert(!s.armed && faults == Strs({"STALE_QUEUE"})); }
  { auto s = makeAll(true); assert(s.accept(1, 1, 'R', 0)); s.sensor(0, 8000);
    assert(!s.armed && faults == Strs({"STALE_ITEM"})); }
  { auto s = makeAll(true);
    uint32_t seq = 1, tm = 0;
    for (char r : {'U', 'D', 'R', 'X'}) {
      assert(s.accept(seq, 2, r, tm));
      s.sensor(1, tm + 10);
      if (r != 'U') s.sensor(4, tm + 20);
      s.tick(tm + 120); s.tick(tm + 200); s.tick(tm + 501);
      ++seq;
      tm += 600;
    }
    assert(s.armed && pulsesAre({0, 1, 0, 0, 3, 0}) && notes.empty() && faults.empty());
    assert(seqsWith(1, "ACT") == Seqs({1}) && seqsWith(2, "ACT") == Seqs({2, 3, 4})); }
}

// Mot chuoi su kien CHI o khoi 1, o ke hoach cho truoc; tra ve moi thu nhin thay duoc duoi dang mot chuoi.
std::string block1Run(bool strict, bool ripe, bool all) {
  auto s = makePlan(strict, ripe, all);
  uint32_t seq = 0;
  long tm = 0;
  for (uint8_t lane = 1; lane <= LANES; ++lane) {
    for (char r : {'U', 'D', 'R', 'X', 'U', 'U'}) { ++seq; assert(s.accept(seq, lane, r, uint32_t(tm))); }
    for (int i = 0; i < 6; ++i) { go(s, tm + 500 + i * (strict ? 500 : 150)); s.sensor(lane - 1, uint32_t(clockMs)); }
    if (!strict) { go(s, tm + 2000); s.sensor(lane - 1, uint32_t(clockMs)); }   // hat khong co ITEM
    tm += 4000;
    go(s, tm);
  }
  std::string out;
  for (const Ev& e : events) out += std::to_string(e.seq) + ":" + std::to_string(e.stage) + ":" + e.action + " ";
  out += "| ";
  for (const Nt& n : notes) {
    out += std::to_string(n.kind) + ":" + std::to_string(n.stage) + ":" + std::to_string(n.lane) + ":" +
           std::to_string(n.count) + " ";
  }
  out += "| ";
  for (int ch = 0; ch < LANES; ++ch) out += std::to_string(pulses[ch]) + " ";
  out += "| ";
  for (int lane = 0; lane < LANES; ++lane) {
    const Ring<Fruit, 32>& q = s.second[lane];
    for (size_t i = 0; i < q.count; ++i) {
      const Fruit& f = q.data[(q.head + i) % 32];
      out += std::to_string(f.seq) + f.route + " ";
    }
    out += "/ ";
  }
  for (const std::string& f : faults) out += f + " ";
  out += s.armed ? "| armed" : "| stopped";
  return out;
}

void t_block1_is_the_same_in_every_plan() {
  // Khoi 1 khong phu thuoc ke hoach: cung mot chuoi su kien CHI o khoi 1 cho ra cung EVENT, cung so xung khoi 1,
  // cung ghi chu, cung hang doi khoi 2 o ca ba ke hoach (chinh sach A va B).
  for (bool strict : {false, true}) {
    const std::string t = block1Run(strict, false, true);
    assert(t == block1Run(strict, true, false));
    assert(t == block1Run(strict, false, false));
    const int want = strict ? 3 : 2;
    assert(pulses[0] == want && pulses[1] == want && pulses[2] == want && faults.empty());
    assert(t.find("| armed") != std::string::npos);
  }
}

void t_block2_fires_for_every_detection() {
  // 20000 su kien ngau nhien o ke hoach 'T' (chinh sach A va B). BAT BIEN CHINH:
  //   - MOI lan cam bien khoi 2 thay vat khi dang ARM hen dung MOT phat cho solenoid cua lan do; ngoai le duy
  //     nhat (chinh sach A) la solenoid do con ban: khi do khong hen phat nao;
  //   - khoi 2 khong bao gio co dong EVENT ...:2:PASS;
  //   - ngo ra khoi 2 chi bat len tu mot phat da hen khi dang ARM.
  // (Chuoi ngau nhien khac ban Python; bat bien thi giong.)
  std::mt19937 rng(20261011);
  auto pick = [&](int lo, int hi) { return int(rng() % uint32_t(hi - lo + 1)) + lo; };
  const int steps[] = {1, 1, 1, 2, 5, 17};
  const char routes[] = {'U', 'D', 'R', 'X'};
  for (bool strict : {false, true}) {
    auto s = makeAll(strict);
    if (!strict) { s.firstMinAge = pick(0, 1) ? 150 : 0; s.secondMinAge = pick(0, 1) ? 150 : 0; }
    uint32_t seq = 0;
    long t = 0;
    int hits2 = 0, seen2 = 0, skipped2 = 0;
    for (int step = 0; step < 20000; ++step) {
      t += steps[pick(0, 5)];
      bool before[CHANNELS];
      size_t waiting[CHANNELS];
      std::copy(levels, levels + CHANNELS, before);
      for (int ch = 0; ch < CHANNELS; ++ch) waiting[ch] = s.channels[ch].shots.count;
      const bool wasArmed = s.armed;
      s.tick(uint32_t(t));
      for (int ch = LANES; ch < CHANNELS; ++ch) {
        if (levels[ch] && !before[ch]) { assert(wasArmed && waiting[ch] > 0); ++hits2; }
      }
      const int what = pick(0, 99);
      if (what < 30 && s.armed) {
        ++seq;
        s.accept(seq, uint8_t(pick(1, 3)), routes[pick(0, 3)], uint32_t(t));
      } else if (what < 80) {
        const uint8_t ch = uint8_t(pick(0, 5));
        const bool armedBefore = s.armed;
        const size_t queued = s.channels[ch].shots.count;
        const bool wasBusy = !strict && s.busy(ch, uint32_t(t));
        s.sensor(ch, uint32_t(t));
        if (ch >= LANES && armedBefore && s.armed) {
          ++seen2;
          if (wasBusy) ++skipped2;
          assert(s.channels[ch].shots.count == queued + (wasBusy ? 0U : 1U));
        }
      } else if (what < 82) {
        s.stop();
      } else if (what < 87) {
        if (!s.armed) s.arm();
      }
    }
    assert(seqsWith(2, "PASS").empty());
    // (ban Python: seen2 = vai nghin, skipped2 = hon mot nghin, hits2 = vai tram)
    if (!strict) assert(seen2 > 300 && skipped2 > 100 && hits2 > 50);
    s.stop();
    assert(allOff());
  }
}

void t_chattering_block2_sensor_and_the_shot_queue() {
  // Ke hoach 'T': MOI canh cua cam bien khoi 2 hen mot phat, ke ca khi khong co hat nao (cam bien tu nhay).
  // Moi solenoid giu toi da 8 phat dang doi het "Cho"; hai phat duoc nhan cach nhau it nhat Danh + Nghi. Vay:
  //   Cho <= 8 x (Danh + Nghi): cam bien nhay the nao cung KHONG tran hang doi phat (chi bo phat, ghi chu BUSY);
  //   Cho >  8 x (Danh + Nghi): cam bien nhay du nhanh -> <FAULT:SHOT_QUEUE_FULL>, tat het, dung phien.
  {  // (a) Cho / Danh / Nghi = 300 / 20 / 0 (300 > 8 x 20), canh moi 33 ms: canh thu 9 (t = 264) lam tran.
    auto s = makeAll();
    s.timing[3].wait = 300; s.timing[3].pulse = 20; s.timing[3].rest = 0;
    for (int n = 0; n < 8; ++n) { go(s, 33 * n); s.sensor(3, uint32_t(33 * n)); }
    assert(s.armed && faults.empty() && s.channels[3].shots.count == 8 && pulses[3] == 0);
    go(s, 264); s.sensor(3, 264);
    assert(faults == Strs{"SHOT_QUEUE_FULL"} && !s.armed && allOff() && s.channels[3].shots.count == 0);
    go(s, 1000);
    assert(pulsesAre({0, 0, 0, 0, 0, 0}) && allOff());   // loi truoc khi phat dau tien den han: khong phat nao danh
  }
  {  // (b) Mac dinh 100 / 80 / 300, cung chuoi canh 33 ms trong 6 giay: khong loi. Solenoid nhan mot phat moi
     //     396 ms (canh dau tien sau Danh + Nghi = 380 ms); 11 canh o giua bi bo (ghi chu BUSY).
    auto s = makeAll();
    int edges = 0;
    for (long t = 0; t < 6000; t += 33) {
      go(s, t); s.sensor(3, uint32_t(t));
      ++edges;
      assert(s.channels[3].shots.count <= 1);
    }
    go(s, 6600);
    assert(edges == 182 && pulsesAre({0, 0, 0, 16, 0, 0}) && s.armed && faults.empty() && allOff());
  }
  // (c) Ngay tai nguong, canh cach nhau dung Danh + Nghi = 20 ms (day nhat ma khong canh nao bi bo):
  //     Cho = 160 = 8 x 20 -> khong bao gio tran (toi da 8 phat dang cho); Cho = 161 -> tran o canh thu 9.
  for (int wait = 160; wait <= 161; ++wait) {
    const bool overflow = wait == 161;
    auto s = makeAll();
    s.timing[3].wait = uint32_t(wait); s.timing[3].pulse = 15; s.timing[3].rest = 5;
    size_t most = 0;
    for (long t = 0; t < 3000 && s.armed; t += 20) {
      go(s, t); s.sensor(3, uint32_t(t));
      most = std::max(most, s.channels[3].shots.count);
    }
    if (overflow) {
      assert(faults == Strs{"SHOT_QUEUE_FULL"} && !s.armed && allOff() && clockMs == 160);
    } else {
      go(s, 3400);
      assert(s.armed && faults.empty() && most == 8 && pulsesAre({0, 0, 0, 150, 0, 0}) && allOff());
    }
  }
}

int main() {
  typedef void (*Scenario)();
  assert(SorterCore3().block2HitsAll && !SorterCore3().strict);    // mac dinh cua core: ke hoach 'T', chinh sach A
  // 1) 24 tinh huong cu, o KE HOACH 'D': khong duoc doi gi.
  const Scenario oldPlan[] = {
    all_routes_all_lanes, timing_exact, stop_turns_everything_off, policy_b_like_4_lanes, rollover, queue1_overflow,
    lane4_and_bad_input_refused, unknown_at_block1, unknown_at_block2, early_item_at_block1, early_entry_at_block2,
    expiry_first_queue, expiry_second_queue, busy_block1_goes_to_block2, busy_block2_runs_to_end,
    late_tick_fires_when_idle, touching_fruit_one_detection, notes_are_rate_limited, manual_test_only_when_disarmed,
    lanes_are_independent, missed_by_block1_reaches_block2, silent_sensor_is_a_fault, matched_ages_are_recorded,
    random_stream_never_holds_a_coil};
  planRipe = false;
  planAll = false;
  for (Scenario scenario : oldPlan) scenario();
  // 2) 14 tinh huong khong phu thuoc ke hoach, chay lai nguyen van o KE HOACH 'R' roi o KE HOACH 'T'.
  const Scenario eitherPlan[] = {
    timing_exact, stop_turns_everything_off, rollover, queue1_overflow, lane4_and_bad_input_refused,
    expiry_first_queue, expiry_second_queue, late_tick_fires_when_idle, touching_fruit_one_detection,
    manual_test_only_when_disarmed, lanes_are_independent, silent_sensor_is_a_fault, matched_ages_are_recorded,
    random_stream_never_holds_a_coil};
  planRipe = true;
  for (Scenario scenario : eitherPlan) scenario();
  planRipe = false;
  planAll = true;
  for (Scenario scenario : eitherPlan) scenario();
  planAll = false;
  // 3) 14 tinh huong rieng cua KE HOACH 'R' (3 ham ripe_limit_* = cac gioi han da biet).
  ripe_all_routes_all_lanes();
  ripe_unknown_at_block1();
  ripe_unknown_at_block2();
  ripe_early_entry_at_block2();
  ripe_expiry();
  ripe_busy_block1_green_runs_to_end();
  ripe_busy_block2_ripe_runs_to_end();
  ripe_missed_by_block1_reaches_block2();
  ripe_policy_b();
  ripe_touching_fruit_one_detection();
  ripe_limit_stranger_ahead_of_ripe();
  ripe_limit_missed_green_with_close_ripe_follower();
  ripe_limit_extra_edge_at_block2();
  ripe_block2_fires_only_for_ripe_items();
  // 4) 10 tinh huong rieng cua KE HOACH 'T' (khoi 2 danh tat ca).
  t_core_default_is_plan_t();
  t_all_routes_all_lanes();
  t_unknown_fruit_is_hit();
  t_green_past_block1_is_hit_at_block2();
  t_busy_block2_skips_the_shot();
  t_expiry();
  t_policy_b();
  t_block1_is_the_same_in_every_plan();
  t_block2_fires_for_every_detection();
  t_chattering_block2_sensor_and_the_shot_queue();
  std::cout << "PASS: plan D (block 2 hits D/X): 3 lanes U/D/R/X, timings, stop, policy B faults, rollover, overflow, "
               "lane 4 refused, policy A (unknown fruit, early item, expiry, busy skip, late tick, touching fruit, note "
               "rate limit), manual test, independent lanes, silent sensor fault, matched ages, random stream; "
               "plan R (block 2 hits R only): 14 shared scenarios again + every route in every lane, unknown fruit at "
               "block 1 and block 2, early entry, expiry, busy solenoid at both blocks, green fruit reaching block 2, "
               "policy B, touching fruit, known limits (stranger ahead of a ripe fruit, missed green with a close "
               "ripe follower, extra edge at block 2), random stream (block 2 fires only for ripe items); "
               "plan T (block 2 hits everything, the default): 14 shared scenarios again + core default, every route in every "
               "lane, unknown fruit hit, green fruit past block 1 hit at block 2, busy solenoid skips the shot, "
               "expiry, policy B, block 1 identical in the three plans, random stream (every block-2 detection "
               "requests a shot), chattering block-2 sensor and the shot queue (SHOT_QUEUE_FULL only when "
               "Cho > 8 x (Danh + Nghi))\n";
}
