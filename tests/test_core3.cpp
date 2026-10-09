// Kiem tra sorter_core3.h (firmware 2 khoi x 3 lan) tren may tinh. CAN g++:
//   g++ -std=c++17 -Wall -Wextra -o test_core3 tests/test_core3.cpp && ./test_core3
// Tung ham duoi day co mot ban cung ten, cung cac buoc, viet bang Python de chay duoc tren may
// khong co g++ (mo hinh Python cua sorter_core3.h). Ban Python chi kiem tra LOGIC; file nay moi
// kiem tra chinh ma C++.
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

int main() {
  all_routes_all_lanes();
  timing_exact();
  stop_turns_everything_off();
  policy_b_like_4_lanes();
  rollover();
  queue1_overflow();
  lane4_and_bad_input_refused();
  unknown_at_block1();
  unknown_at_block2();
  early_item_at_block1();
  early_entry_at_block2();
  expiry_first_queue();
  expiry_second_queue();
  busy_block1_goes_to_block2();
  busy_block2_runs_to_end();
  late_tick_fires_when_idle();
  touching_fruit_one_detection();
  notes_are_rate_limited();
  manual_test_only_when_disarmed();
  lanes_are_independent();
  missed_by_block1_reaches_block2();
  silent_sensor_is_a_fault();
  matched_ages_are_recorded();
  random_stream_never_holds_a_coil();
  std::cout << "PASS: 3 lanes U/D/R/X, timings, stop, policy B faults, rollover, overflow, lane 4 refused, "
               "policy A (unknown fruit, early item, expiry, busy skip, late tick, touching fruit, note rate limit), "
               "manual test, independent lanes, silent sensor fault, matched ages, random stream\n";
}
