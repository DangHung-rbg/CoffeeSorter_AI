// Kiem tra CHE DO CUA CHAN cua sorter_core3.h (gate = true; chu may yeu cau ngay 30/10/2026). CAN g++:
//   g++ -std=c++17 -Wall -Wextra -o test_core3_gate tests/test_core3_gate.cpp && ./test_core3_gate
// Quy uoc cua chu may: MAT DIEN = solenoid duoi ra CHAN hat; CO DIEN = co lai CHO hat QUA.
// Muc 1-12: gateRestPass = false (nghi = chan). Muc 13: gateRestPass = true (nghi = cho qua, co dien).
// Muc 14: chieu dien moi (31/10 ~09:30): gatePassPowered = false, nghi = cho qua = MAT DIEN; chan = CO DIEN.
// Kenh: 0,1,2 = khoi 1 lan 1,2,3; 3,4,5 = khoi 2 lan 1,2,3.
#include <cassert>
#include <cstdio>
#include <string>
#include <vector>
#include "../firmware/CoffeeSorter_ESP32_3Lan/sorter_core3.h"

static bool on[CHANNELS];          // true = co dien = CHO QUA
static int switches[CHANNELS];     // so lan doi muc
static std::vector<std::string> events, faults, notes;

static void out(uint8_t ch, bool v) { if (on[ch] != v) ++switches[ch]; on[ch] = v; }
static void ev(uint32_t seq, uint8_t stage, const char* a) {
  events.push_back(std::to_string(seq) + ":" + std::to_string(stage) + ":" + a);
}
static void flt(const char* why) { faults.push_back(why); }
static void nt(uint8_t kind, uint8_t stage, uint8_t lane, uint16_t n) {
  notes.push_back(std::to_string(kind) + ":" + std::to_string(stage) + ":" + std::to_string(lane) + ":" + std::to_string(n));
}
static bool has(const std::string& e) { for (auto& x : events) if (x == e) return true; return false; }

// Ke hoach 'D' (may that), cua chan, Cho = wait ms cho ca 6 kenh, MIN = 0.
static SorterCore3 make(uint32_t wait = 0, char plan = 'D') {
  SorterCore3 s;
  s.block2HitsAll = (plan == 'T');
  s.block2HitsRipe = (plan == 'R');
  s.gate = true;
  s.gateIdle = 2000;
  s.silentLimit = 0;
  for (auto& t : s.timing) { t.wait = wait; t.pulse = 80; t.rest = 300; }
  s.output = out; s.event = ev; s.fault = flt; s.note = nt;
  for (int i = 0; i < CHANNELS; ++i) { on[i] = false; switches[i] = 0; }
  events.clear(); faults.clear(); notes.clear();
  return s;
}
// Mot hat qua cam bien cua kenh ch luc t, roi tick.
static void fruit(SorterCore3& s, uint8_t ch, uint32_t t) { s.sensor(ch, t); s.tick(t); }

int main() {
  // 1. ARM: ca 6 cua CHAN (mat dien). Chua co hat thi khong doi gi, khong co dien.
  {
    SorterCore3 s = make();
    s.arm();
    for (uint32_t t = 0; t < 5000; t += 10) s.tick(t);
    for (int i = 0; i < CHANNELS; ++i) assert(!on[i] && switches[i] == 0);
  }

  // 2. Vi du cua chu may, khoi 1 lan 1: AI gui xanh, xanh, chin.
  //    Lan dem 1 (xanh) -> chan; lan 2 (xanh) -> van chan (khong doi muc); lan 3 (chin) -> cho qua ngay.
  {
    SorterCore3 s = make();
    s.arm();
    assert(s.accept(1, 1, 'U', 0) && s.accept(2, 1, 'U', 10) && s.accept(3, 1, 'R', 20));
    fruit(s, 0, 1000);
    assert(!on[0] && has("1:1:WAIT") && has("1:1:ACT"));
    fruit(s, 0, 1300);
    assert(!on[0] && has("2:1:WAIT") && has("2:1:ACT") && switches[0] == 0);   // giu chan, khong nhay
    fruit(s, 0, 1600);
    assert(on[0] && has("3:1:PASS") && switches[0] == 1);                      // thu lai cho hat chin qua
    // hai hat xanh bi chan (khong sang khoi 2), hat chin sang hang doi khoi 2
    assert(s.second[0].count == 1 && s.second[0].front().seq == 3 && s.second[0].front().route == 'R');
    assert(s.seen[0] == 3 && s.blocked[0] == 2 && s.passed[0] == 1);
    //    Lan khac khong bi anh huong.
    assert(!on[1] && !on[2] && !on[3]);
    // 3. 2 giay khong co hat qua cam bien kenh 0 -> ve CHAN (mat dien).
    s.tick(3599); assert(on[0]);
    s.tick(3600); assert(!on[0] && switches[0] == 2);
    // 4. Khoi 2 lan 1: hat chin toi -> cho qua (PASS); ke hoach 'D' khong bao gio chan hat chin.
    fruit(s, 3, 4000);
    assert(on[3] && has("3:2:PASS") && !has("3:2:ACT") && s.passed[3] == 1 && s.blocked[3] == 0);
    s.tick(6000); assert(!on[3]);
    assert(faults.empty());
  }

  // 5. Khoi 2 (ke hoach 'D'): chan khong dat (D), chua chac (X) va vat la; cho qua chin.
  //    Thu tu tren lan 2: D, R, X, (vat la khong co ITEM), R.
  {
    SorterCore3 s = make();
    s.arm();
    assert(s.accept(1, 2, 'D', 0) && s.accept(2, 2, 'R', 1) && s.accept(3, 2, 'X', 2) && s.accept(4, 2, 'R', 3));
    // khoi 1 lan 2: khong hat nao xanh -> ca 4 lenh cho qua; them mot vat la (khong co ITEM) giua 3 va 4
    fruit(s, 1, 100); fruit(s, 1, 200); fruit(s, 1, 300);
    assert(on[1] && has("1:1:PASS") && has("2:1:PASS") && has("3:1:PASS"));
    fruit(s, 1, 400);   // muc 4 (R) - hat thu 4
    assert(s.second[1].count == 4);
    // vat la toi khoi 1 khi khong con muc nao: khoi 1 cho qua, ghi muc 'X' khong seq cho khoi 2
    fruit(s, 1, 500);
    assert(on[1] && s.second[1].count == 5 && s.passed[1] == 5 && s.blocked[1] == 0);
    // khoi 2 lan 2 lan luot: D chan, R qua, X chan, R qua, vat la chan
    fruit(s, 4, 1000); assert(!on[4] && has("1:2:WAIT") && has("1:2:ACT"));
    fruit(s, 4, 1100); assert(on[4] && has("2:2:PASS"));
    fruit(s, 4, 1200); assert(!on[4] && has("3:2:ACT"));
    fruit(s, 4, 1300); assert(on[4] && has("4:2:PASS"));
    fruit(s, 4, 1400); assert(!on[4]);
    assert(s.seen[4] == 5 && s.blocked[4] == 3 && s.passed[4] == 2 && s.second[1].count == 0);
    assert(faults.empty());
  }

  // 6. Hat xanh ma khoi 1 khong chan duoc (vd. lot qua): toi khoi 2 nhu hat la -> khoi 2 chan.
  //    Hat xanh co lenh U ma bi het han o khoi 1 cung khong sang khoi 2 (giu nhu che do danh).
  {
    SorterCore3 s = make();
    s.arm();
    assert(s.accept(1, 3, 'U', 0));
    fruit(s, 2, 500); assert(!on[2] && s.second[2].count == 0);   // chan o khoi 1
    fruit(s, 5, 900);                                             // nhung hat lot toi khoi 2
    assert(!on[5] && s.blocked[5] == 1);                          // khoi 2 chan hat la
  }

  // 7. Cho > 0: trang thai doi sau Cho ms tinh tu luc cam bien bao, khong som hon; nhieu hat sat nhau
  //    duoc dat theo dung thu tu.
  {
    SorterCore3 s = make(150);
    s.arm();
    assert(s.accept(1, 1, 'R', 0) && s.accept(2, 1, 'U', 1) && s.accept(3, 1, 'R', 2));
    s.sensor(0, 1000); s.tick(1000); s.tick(1149); assert(!on[0]);
    s.tick(1150); assert(on[0]);                                  // hat 1 (chin): mo
    s.sensor(0, 1200); s.sensor(0, 1250); s.tick(1250);           // hat 2 (xanh) va 3 (chin) sat nhau
    s.tick(1349); assert(on[0] && !has("2:1:ACT"));
    s.tick(1350); assert(!on[0] && has("2:1:ACT"));               // hat 2: dong luc 1200 + 150
    s.tick(1399); assert(!on[0]);
    s.tick(1400); assert(on[0]);                                  // hat 3: mo luc 1250 + 150
    // ve chan 2 giay sau hat cuoi + Cho
    s.tick(1250 + 150 + 1999); assert(on[0]);
    s.tick(1250 + 150 + 2000); assert(!on[0]);
  }

  // 8. Hat chin di lien tuc (moi 0,8 s trong 20 s): cua mo suot, KHONG tu ngat (chu may: "dung tu ngat").
  {
    SorterCore3 s = make();
    s.arm();
    uint32_t seq = 0;
    int opened = 0;
    for (uint32_t t = 0; t <= 23000; ++t) {   // hat cuoi 20500 -> chan lai luc 22500
      if (t % 800 == 0 && t <= 20000) assert(s.accept(++seq, 1, 'R', t));       // AI gui lenh R moi 0,8 s
      if (t >= 500 && (t - 500) % 800 == 0 && t - 500 <= 20000) s.sensor(0, t); // hat toi cam bien 0,5 s sau
      s.tick(t);
      if (t >= 500 && t <= 20500 + 1999) { if (on[0]) ++opened; else if (t > 500) assert(false); }
    }
    assert(opened > 0 && switches[0] == 2 && !on[0] && faults.empty());   // mo mot lan, dong mot lan (sau 2 s nghi)
  }

  // 9. Dung phien / loi: tat het = ca 6 cua CHAN. So dem van con sau stop() (sketch in ra), arm() xoa.
  {
    SorterCore3 s = make();
    s.arm();
    assert(s.accept(1, 1, 'R', 0));
    fruit(s, 0, 100); assert(on[0]);
    s.stop();
    for (int i = 0; i < CHANNELS; ++i) assert(!on[i]);
    assert(s.seen[0] == 1 && s.passed[0] == 1);
    s.tick(5000); assert(!on[0]);
    s.arm(); assert(s.seen[0] == 0 && s.passed[0] == 0 && s.blocked[0] == 0);
  }

  // 10. Qua nhieu lan doi dang cho (Cho lon, hat sat nhau): GATE_QUEUE_FULL, tat het.
  {
    SorterCore3 s = make(1000);
    s.arm();
    for (uint32_t i = 0; i < 9; ++i) s.sensor(0, 100 + i);
    assert(!s.armed && !faults.empty() && faults.back() == std::string("GATE_QUEUE_FULL"));
    for (int i = 0; i < CHANNELS; ++i) assert(!on[i]);
  }

  // 11. Ke hoach 'R' voi cua chan: khoi 2 chi CHAN hat chin; con lai cho qua.
  {
    SorterCore3 s = make(0, 'R');
    s.arm();
    assert(s.accept(1, 1, 'R', 0) && s.accept(2, 1, 'D', 1));
    fruit(s, 0, 100); fruit(s, 0, 200);
    fruit(s, 3, 500); assert(!on[3] && has("1:2:ACT"));
    fruit(s, 3, 600); assert(on[3] && has("2:2:PASS"));
  }

  // 12. Che do danh (gate = false) khong doi: hat xanh van la mot xung Danh roi tat.
  {
    SorterCore3 s = make(20);
    s.gate = false;
    s.timing[0].pulse = 10;
    s.arm();
    assert(s.accept(1, 1, 'U', 0));
    s.sensor(0, 100); s.tick(100); s.tick(119); assert(!on[0]);
    s.tick(120); assert(on[0]);
    s.tick(130); assert(!on[0]);
    assert(has("1:1:WAIT") && has("1:1:ACT"));
  }

  // 13. gateRestPass = true (chu may 31/10/2026: "trang thai ban dau phai co dien"): ARM -> ca 6 CO DIEN (cho qua);
  //     chi duoi ra (mat dien) khi co hat can chan; 2 s khong co hat thi THUT VO lai. Dung phien: mat dien het.
  {
    SorterCore3 s = make();
    s.gateRestPass = true;
    s.arm();
    for (int i = 0; i < CHANNELS; ++i) assert(on[i] && switches[i] == 1);
    for (uint32_t t = 0; t < 5000; t += 10) s.tick(t);              // khong hat: giu co dien, khong nhay
    for (int i = 0; i < CHANNELS; ++i) assert(on[i] && switches[i] == 1);
    assert(s.accept(1, 1, 'U', 5000) && s.accept(2, 1, 'U', 5001) && s.accept(3, 1, 'R', 5002) && s.accept(4, 1, 'U', 5003));
    fruit(s, 0, 6000); assert(!on[0] && has("1:1:ACT"));            // xanh: duoi ra chan
    fruit(s, 0, 6300); assert(!on[0] && switches[0] == 2);          // xanh: van chan
    fruit(s, 0, 6600); assert(on[0] && has("3:1:PASS"));            // chin: thut vo ngay
    fruit(s, 0, 6900); assert(!on[0] && has("4:1:ACT"));            // xanh: chan
    s.tick(6900 + 1999); assert(!on[0]);
    s.tick(6900 + 2000); assert(on[0]);                             // 2 s khong hat: thut vo lai (co dien)
    // Khoi 2 lan 1: hat chin di qua, cua van mo; vat la (khong ITEM) toi: chan roi 2 s sau mo lai.
    fruit(s, 3, 9000); assert(on[3] && has("3:2:PASS") && s.passed[3] == 1);
    fruit(s, 3, 9500); assert(!on[3] && s.blocked[3] == 1);
    s.tick(9500 + 2000); assert(on[3]);
    assert(s.seen[0] == 4 && s.blocked[0] == 3 && s.passed[0] == 1 && faults.empty());
    s.stop();
    for (int i = 0; i < CHANNELS; ++i) assert(!on[i]);              // dung phien: mat dien het (= chan)
    s.tick(20000); for (int i = 0; i < CHANNELS; ++i) assert(!on[i]);
  }

  // 14. Chu may 31/10 ~09:30: "trang thai ban dau khong co dien, co hat xanh thi giu chan". gatePassPowered = false:
  //     on[] = CO DIEN = CHAN. ARM: ca 6 mat dien. Xanh -> co dien, giu; chin -> mat dien ngay. 11:45: gateIdle = 0,
  //     "hat xanh qua la giu luon, nao co hat do qua roi thut lai": khong tu mat dien khi khong co hat.
  {
    SorterCore3 s = make();
    s.gateRestPass = true;
    s.gatePassPowered = false;
    s.gateIdle = 0;
    s.arm();
    for (int i = 0; i < CHANNELS; ++i) assert(!on[i] && switches[i] == 0);
    for (uint32_t t = 0; t < 5000; t += 10) s.tick(t);              // khong hat: khong co dien, khong nhay
    for (int i = 0; i < CHANNELS; ++i) assert(!on[i] && switches[i] == 0);
    assert(s.accept(1, 1, 'U', 5000) && s.accept(2, 1, 'U', 5001) && s.accept(3, 1, 'R', 5002) && s.accept(4, 1, 'U', 5003));
    fruit(s, 0, 6000); assert(on[0] && has("1:1:WAIT") && has("1:1:ACT"));   // xanh: co dien, duoi ra chan
    fruit(s, 0, 6300); assert(on[0] && switches[0] == 1 && has("2:1:ACT"));  // xanh: van chan, khong nhay
    fruit(s, 0, 6600); assert(!on[0] && has("3:1:PASS"));                     // chin: mat dien ngay
    fruit(s, 0, 6900); assert(on[0] && has("4:1:ACT"));                       // xanh: chan
    // Khoi 2 lan 1: hat chin qua (khong dien); vat la (khong ITEM) toi: chan (co dien) va giu.
    fruit(s, 3, 9000); assert(!on[3] && has("3:2:PASS") && s.passed[3] == 1);
    fruit(s, 3, 9500); assert(on[3] && s.blocked[3] == 1);
    for (uint32_t t = 9500; t < 9500 + 60000; t += 7) s.tick(t);              // 60 s khong hat: VAN giu chan ca hai
    assert(on[0] && switches[0] == 3 && on[3] && switches[3] == 1);
    // Hat chin tiep theo o lan 1 khoi 1 (sau 1 phut cua van chan): mat dien ngay cho no qua.
    assert(s.accept(5, 1, 'R', 70000));
    fruit(s, 0, 71000); assert(!on[0] && switches[0] == 4 && has("5:1:PASS"));
    assert(s.seen[0] == 5 && s.blocked[0] == 3 && s.passed[0] == 2 && faults.empty());
    // Dang chan thi dung phien: mat dien het.
    assert(s.accept(6, 2, 'U', 72000));
    fruit(s, 1, 73000); assert(on[1]);
    s.stop();
    for (int i = 0; i < CHANNELS; ++i) assert(!on[i]);
    s.tick(80000); for (int i = 0; i < CHANNELS; ++i) assert(!on[i]);
    // ARM lai: van mat dien het; Cho = 150 ms thi doi trang thai sau 150 ms.
    for (auto& tm : s.timing) tm.wait = 150;
    s.arm();
    for (int i = 0; i < CHANNELS; ++i) assert(!on[i]);
    events.clear();
    assert(s.accept(1, 3, 'U', 81000));
    s.sensor(2, 82000); s.tick(82000); assert(!on[2]);
    s.tick(82149); assert(!on[2]);
    s.tick(82150); assert(on[2] && has("1:1:ACT"));
  }

  // 15. Chu may 31/10 ~12:00: hat la (khong ITEM) o khoi 1 khi NGHI = CHO QUA: GIU NGUYEN trang thai cua.
  //     Dang chan (vua co hat xanh) -> van chan, khong ghi muc khoi 2; dang cho qua -> van cho qua, ghi muc 'X'.
  {
    SorterCore3 s = make();
    s.gateRestPass = true;
    s.gatePassPowered = false;
    s.gateIdle = 0;
    s.arm();
    assert(s.accept(1, 1, 'U', 0) && s.accept(2, 1, 'R', 10));
    fruit(s, 0, 1000); assert(on[0] && has("1:1:ACT"));                       // xanh: chan
    s.sensor(0, 1040); s.tick(1040);                                          // "hat ma" 40 ms sau, lay muc R? Khong:
    // muc R (seq 2) da du tuoi nen core VAN ghep no voi lan bao nay (sketch moi chan lan bao lai < 150 ms).
    assert(!on[0] && has("2:1:PASS"));
    // Hat la thuc su (khong con muc nao) toi luc cua dang chan: van chan.
    assert(s.accept(3, 2, 'U', 2000));
    fruit(s, 1, 3000); assert(on[1] && has("3:1:ACT"));
    const size_t q2 = s.second[1].count;
    fruit(s, 1, 3500); assert(on[1] && s.second[1].count == q2 && s.blocked[1] == 2 && s.passed[1] == 0);
    fruit(s, 1, 3900); assert(on[1] && s.blocked[1] == 3);                    // hat la nua: van chan
    // Dang cho qua (lan 3 nghi): hat la di tiep, ghi muc 'X' cho khoi 2.
    fruit(s, 2, 4000); assert(!on[2] && s.second[2].count == 1 && s.second[2].front().route == 'X' && s.passed[2] == 1);
    // Cho = 150 ms: xanh vua hen chan (chua den han) thi hat la toi van theo trang thai SE dat (chan).
    for (auto& tm : s.timing) tm.wait = 150;
    assert(s.accept(4, 3, 'U', 4100));
    s.sensor(2, 5000); s.tick(5000); assert(!on[2]);                          // da hen chan, chua doi
    s.sensor(2, 5060); s.tick(5060); assert(s.second[2].count == 1 && s.blocked[2] == 2);
    s.tick(5150); assert(on[2]);
    assert(faults.empty());
  }

  std::puts("PASS: stranger at block 1 keeps the gate state when rest = pass (owner 31/10 ~12:00); "
            "gate mode, unpowered rest (owner 31/10 ~09:30: block = powered, hold; ripe = power off at once; "
            "no idle release: block held until a fruit to pass arrives; stop = all off);  (de-energised = blocking): rest = powered/passing from ARM (owner 31/10), green-green-ripe example, hold while blocking, open "
            "for ripe, 2 s idle back to blocking, block 2 plan D (D/X/stranger/leftover green blocked, ripe passed), "
            "Cho delay and ordering, long ripe stream without cut-off, stop / counts, gate queue overflow, plan R, "
            "pulse mode unchanged");
  return 0;
}
