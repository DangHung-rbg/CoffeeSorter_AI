#pragma once
#include <stdint.h>
#include <stddef.h>
// =====================================================================================
// sorter_core3.h - PHAN QUYET DINH cua firmware 2 khoi x 3 lan (CoffeeSorter_ESP32_3Lan).
//
// File nay KHONG dung chan va KHONG dung Serial. Sketch .ino dua vao 3 su kien:
//     accept() = app gui ITEM;  sensor() = cam bien thay hat;  tick() = moi vong loop
// va nhan lai 4 loai viec qua con tro ham: output (bat/tat solenoid), event, note, fault.
// Nho vay kiem tra duoc tren may tinh: tests/test_core3.cpp (can g++) va
// tests/test_core3_static.cpp (trinh bien dich ESP32 tu chay thu logic luc bien dich).
//
// Lay tu sorter_core.h cua ban 4 lan va GIU NGUYEN: hang doi FIFO tung lan, may trang thai
// xung (cho -> danh -> nghi), chong lap seq, bao loi khi tran hang doi, phep tinh elapsed()
// chiu duoc millis() quay vong (49 ngay).
// KHAC ban 4 lan: 3 lan / 6 kenh, lenh danh thu tay khi chua ARM, va chinh sach A.
// Chinh sach A van DUNG MAY khi mot cam bien "im lang" (silentLimit muc lien tiep het han ma cam
// bien do khong thay hat nao): do la cam bien hong / lech / vung lan ve sai, khong phai AI sot hat.
//
// KE HOACH PHAN LOAI (bien block2HitsAll va block2HitsRipe; sketch gan tu hang so SORT_PLAN):
//   Khoi 1 luon chi danh hat XANH (U), giong het nhau o ca ba ke hoach.
//                               'T' (mac dinh)       'R'                    'D'
//     bien trong core           block2HitsAll=true   HitsAll=false,         HitsAll=false,
//                                                    HitsRipe=true          HitsRipe=false
//     KHOI 1 danh               U                    U                      U
//     KHOI 2 danh               MOI VAT di qua       chi muc 'R' co seq     D, X, U con sot, hat la
//     U  xanh                   khoi 1               khoi 1                 khoi 1
//     R  chin                   khoi 2               khoi 2                 cuoi bang
//     D khong dat / X chua chac khoi 2               cuoi bang              khoi 2
//     hat khong co ITEM         khoi 2               cuoi bang              khoi 2
//     U khoi 1 bo phat / hut    khoi 2               cuoi bang              khoi 2
//     hat khoi 2 bo phat (ban)  cuoi bang            cuoi bang              cuoi bang
//   block2HitsAll = true (mac dinh, ke hoach 'T' = may HAI NGA): khoi 2 danh MOI lan cam bien cua no thay vat
//       khi dang ARM: hat chin, hat khong dat, hat chua chac, hat khong co ITEM, hat xanh lot qua khoi 1 - va ca
//       BAN TAY hay vat la. Quyet dinh "danh" KHONG con phu thuoc viec muc nao la cua hat nao.
//       Muc dang cho cua lan do (neu co, va du tuoi) van duoc lay ra theo dung quy tac ghep cu, CHI de dong
//       EVENT mang dung seq cho app (WAIT -> ACT, hoac SKIP). Khong co muc nao (hoac chi co muc con qua moi):
//       ghi chu NOITEM / EARLY nhu truoc, va solenoid VAN danh (phat khong co seq).
//       Solenoid con ban: bo phat do (EVENT SKIP, hoac ghi chu BUSY neu khong co seq); hat do ra cuoi bang.
//       Cuoi bang binh thuong KHONG co hat nao: hat toi cuoi bang = khoi 2 da bo phat hoac danh hut.
//       Chinh sach B khong doi: cam bien khoi 2 thay vat ma khong co muc du tuoi -> UNMATCHED_SENSOR2.
//       firstMinAge / firstMaxAge van quyet dinh khoi 1 danh dung hat hay khong (thu tu lech: hat khong xanh
//       bi danh nhu hat xanh, hoac hat xanh khong bi khoi 1 danh va roi vao khoi 2).
//       secondMinAge / secondMaxAge chi con anh huong toi viec dong EVENT mang seq nao va toi loi cam bien im lang.
//   block2HitsAll = false, block2HitsRipe = true (ke hoach 'R'): khoi 2 CHI danh hat ma AI da bao la CHIN (R).
//       D, X, hat khong co ITEM (hat la) va U con sot khong bi danh o dau ca -> chay toi cuoi bang.
//       Bat bien: khoi 2 khong bao gio hen phat danh cho mot muc khong phai 'R' hoac khong co seq.
//       GIOI HAN (khong sua duoc bang code): bat bien tren noi ve MUC trong hang doi, khong phai ve HAT.
//       Hat va muc duoc ghep theo THU TU trong lan. Khi thu tu lech (AI sot hat, lenh thua, hai hat dinh
//       nhau, cam bien khoi 2 bao thua mot canh, hat xanh bi khoi 1 danh hut) thi hat dang o cam bien co
//       the nhan muc 'R' cua hat khac va bi danh vao thung hat chin. firstMinAge / secondMinAge va MaxAge
//       thu hep viec nay; rieng hat xanh bi danh hut ma co hat chin di sau gan hon
//       (thoi gian di khoi 1 -> khoi 2) - secondMinAge thi van bi danh nhu hat chin.
//       Muc 'U' con sot di qua khoi 2 khong co dong EVENT nao (khong phai PASS: hat khong ve dung thung).
//   block2HitsAll = false, block2HitsRipe = false (ke hoach 'D'): khoi 2 danh D, X, U con sot va
//       (chinh sach A) hat la. R khong bao gio bi danh -> chay toi cuoi bang.
//   Ba ke hoach dung chung hang doi, thoi gian, ghi chu va moi loi; chi khac o cho "khoi 2 danh ai".
//
// CHE DO CUA CHAN (gate = true; chu may yeu cau ngay 30/10/2026):
//   Solenoid khong "danh mot nhip" nua ma GIU mot trang thai: CHAN (MAT DIEN, loi duoi ra) hoac CHO QUA
//   (CO DIEN, loi co lai) - chu may da lap dao lo xo / loi nen mat dien = chan.
//   Moi lan cam bien cua kenh thay mot hat, hat do duoc ghep voi muc cu nhat cua lan nhu cu (hang doi
//   FIFO, MIN / MAX giu nguyen), roi quyet dinh y nhu che do danh: "danh" = CHAN, "khong danh" = CHO QUA.
//   Trang thai moi duoc dat sau timing.wait (o "Cho" cua app; 0 = ngay) va GIU NGUYEN cho toi hat ke tiep
//   cua kenh do. Vi du lan 1 khoi 1, AI gui U, U, R: hat 1 -> chan; hat 2 -> van chan; hat 3 -> cho qua.
//   Hat la (khong co ITEM): khoi 1 cho qua (de khoi 2 xu ly); khoi 2 theo ke hoach (D, T: chan; R: cho qua).
//     Khi gateRestPass = true (chu may 31/10 ~12:00): hat la o khoi 1 GIU NGUYEN trang thai cua. Cua dang chan nghia la
//     vua co hat xanh; "hat la" luc do thuong la chinh hat xanh bat lai vao cam bien, mo cua se tha hat xanh di.
//     Cua dang chan thi hat la bi tach vao thung 1 va khong ghi muc vao hang doi khoi 2.
//   Trang thai NGHI (gateRestPass): dat ngay luc ARM va sau gateIdle ms khong co hat nao qua cam bien cua kenh
//     (gateIdle = 0: KHONG tu ve NGHI - cua giu trang thai toi khi co hat toi cam bien; chu may 31/10 ~11:45).
//     gateRestPass = false: NGHI = CHAN (mat dien).  gateRestPass = true (chu may chot 31/10/2026, sketch dat):
//     NGHI = CHO QUA (co dien, loi thut vo) - chi duoi ra khi co hat can chan.
//   Chua ARM / dung phien / loi: MAT DIEN o ca 6 kenh, bat ke gateRestPass.
//   CHIEU DIEN (gatePassPowered): true = lap dao (30-31/10): CO DIEN = CHO QUA, MAT DIEN = CHAN.
//     false (chu may 31/10/2026 ~09:30, sketch dat): CO DIEN = CHAN (loi duoi ra), MAT DIEN = CHO QUA; cung voi
//     gateRestPass = true thi luc nghi KHONG co dien, chi co dien trong luc chan hat.
//   Khong co gioi han thoi gian co dien nao khac (chu may: "dung tu ngat").
//   EVENT giu nhu che do danh: hat bi chan = WAIT (luc quyet dinh) roi ACT (luc cua chan dong lai);
//   hat duoc cho qua = PASS. Khong co SKIP / BUSY. Dem tung kenh: seen / blocked / passed (arm() xoa).
//
// SO KENH (dem tu 0): kenh = khoi*3 + lan.
//     0,1,2 = khoi 1 lan 1,2,3      3,4,5 = khoi 2 lan 1,2,3
// (trung voi kenh 1..6 cua Test_6_CamBien_6_Solenoid.ino)
//
// Chu "constexpr" truoc moi ham chi de trinh bien dich tu chay thu duoc logic nay luc bien
// dich; khi chay tren ESP32 cac ham nay la ham thuong. Vi vay file nay can C++14 tro len:
// goi board "esp32 by Espressif Systems" ban 3.x (da bien dich voi 3.3.10).
// =====================================================================================
static constexpr uint8_t LANES = 3;     // so lan
static constexpr uint8_t CHANNELS = 6;  // 2 khoi x 3 lan

// Loai ghi chu (chi co o chinh sach A). Sketch in thanh <NOTE:TEN:khoi:lan:so_lan>.
enum NoteKind : uint8_t {
  NOTE_NOITEM = 0,   // cam bien thay hat ma KHONG co ITEM nao dang cho
  NOTE_EARLY = 1,    // chi co ITEM con qua moi (chua du thoi gian di toi cam bien nay)
  NOTE_BUSY = 2,     // (ke hoach 'T' va 'D') hat khong co seq can danh nhung solenoid con ban -> KHONG danh
  NOTE_EXPIRED = 3,  // muc khong co seq nam qua lau trong hang doi khoi 2 -> bo
  NOTE_KINDS = 4
};

// Hang doi vong, kich thuoc co dinh, khong cap phat bo nho.
template<class T, size_t N> struct Ring {
  T data[N]{};
  size_t head = 0, count = 0;
  constexpr bool push(const T& v) {
    if (count == N) return false;
    data[(head + count) % N] = v;
    ++count;
    return true;
  }
  constexpr T& front() { return data[head]; }
  constexpr T& back() { return data[(head + count + N - 1) % N]; }
  constexpr T pop() {
    T v = data[head];
    head = (head + 1) % N;
    --count;
    return v;
  }
  constexpr void clear() { head = count = 0; }
};

// seq = 0: hat KHONG co ITEM (hat la). Chi xuat hien trong hang doi khoi 2, o chinh sach A.
struct Fruit { uint32_t seq, created; char route; };
struct Shot { uint32_t seq, created; };
struct Timing { uint32_t wait = 100, pulse = 80, rest = 300; };
// phase: 0 = ranh, 1 = dang danh (solenoid co dien), 2 = dang nghi.
// lastShot: luc nhan phat gan nhat cua solenoid nay (de biet no co kip ranh cho phat sau).
struct Actuator {
  uint8_t phase = 0;
  uint32_t started = 0, lastShot = 0;
  Ring<Shot, 8> shots;
};
// Che do cua chan: mot lan doi trang thai da hen (dat sau timing.wait).
struct Switch { uint32_t seq, created; bool pass; };
struct Gate {
  bool passing = false;     // trang thai logic: true = CHO QUA, false = CHAN (dien ra chan: xem gatePassPowered)
  uint32_t lastFruit = 0;   // luc cam bien cua kenh nay thay hat gan nhat
  Ring<Switch, 8> pending;  // cac lan doi trang thai chua den han, dung thu tu hat
};

struct SorterCore3 {
  // ---------- Cau hinh. Sketch gan trong setup() tu cac hang so o dau file .ino ----------
  bool strict = false;            // false = chinh sach A (chay tiep), true = chinh sach B (dung may)
  bool block2HitsAll = true;      // true = ke hoach 'T' (mac dinh): khoi 2 danh MOI vat di qua cam bien cua no
                                  // false = xem block2HitsRipe
  bool block2HitsRipe = true;     // chi dung khi block2HitsAll = false:
                                  // true = ke hoach 'R': khoi 2 chi danh hat CHIN (R)
                                  // false = ke hoach 'D': khoi 2 danh D, X, U con sot va hat la
  uint32_t firstMaxAge = 8000;    // ITEM cho cam bien khoi 1 toi da bay nhieu ms
  uint32_t secondMaxAge = 15000;  // muc cho cam bien khoi 2 toi da bay nhieu ms
  uint32_t firstMinAge = 0;       // 0 = tat. ITEM moi hon muc nay chua the la hat dang o cam bien khoi 1
  uint32_t secondMinAge = 0;      // 0 = tat. Tuong tu cho doan khoi 1 -> khoi 2
  uint32_t noteGap = 250;         // it nhat bay nhieu ms giua hai dong NOTE
  uint8_t silentLimit = 5;        // 0 = tat. Chinh sach A: bay nhieu muc LIEN TIEP het han o mot cam bien
                                  // ma cam bien do khong thay hat nao -> loi SENSOR_SILENT_KxLy, tat het
  bool gate = false;              // true = che do CUA CHAN (xem dau file); false = che do danh mot nhip
  uint32_t gateIdle = 2000;       // che do cua chan: bay nhieu ms khong co hat thi ve trang thai NGHI (0 = khong bao gio)
  bool gateRestPass = false;      // che do cua chan: trang thai NGHI (luc ARM, va sau gateIdle):
                                  // false = CHAN; true = CHO QUA
  bool gatePassPowered = true;    // che do cua chan: true = CHO QUA khi CO DIEN (lap dao);
                                  // false = CHAN khi CO DIEN, CHO QUA khi MAT DIEN

  // ---------- Trang thai ----------
  bool armed = false;
  uint32_t lastSeq = 0;
  uint8_t lastLane = 0;
  char lastRoute = 0;
  Ring<Fruit, 32> first[LANES];   // ITEM dang cho cam bien khoi 1, theo tung lan
  Ring<Fruit, 32> second[LANES];  // hat da qua khoi 1, dang cho cam bien khoi 2, theo tung lan
  Actuator channels[CHANNELS];
  Timing timing[CHANNELS];
  uint16_t noteCount[NOTE_KINDS][CHANNELS] = {};  // so lan chua bao cua tung loai ghi chu, tung kenh
  bool noteAny = false, noteSent = false;
  uint8_t noteNext = 0;
  uint32_t noteAt = 0;
  uint8_t silent[CHANNELS] = {};  // so muc het han o cam bien cua kenh nay ke tu lan cuoi no thay hat
  // Tuoi (ms) cua cac muc DA KHOP voi hat trong phien nay; sketch bao cho app de dat MIN / MAX.
  // [0] = tu luc nhan ITEM toi cam bien khoi 1;  [1] = tu cam bien khoi 1 toi cam bien khoi 2.
  // arm() xoa (stop() khong dong toi).
  uint32_t ageMin[2] = {}, ageMax[2] = {}, ageCount[2] = {};
  // Che do cua chan: trang thai tung kenh va so dem trong phien (arm() xoa; stop() giu de sketch in ra).
  Gate gates[CHANNELS];
  uint32_t seen[CHANNELS] = {}, blocked[CHANNELS] = {}, passed[CHANNELS] = {};

  void (*output)(uint8_t ch, bool on) = nullptr;
  void (*event)(uint32_t seq, uint8_t stage, const char* action) = nullptr;
  void (*note)(uint8_t kind, uint8_t stage, uint8_t lane, uint16_t count) = nullptr;
  void (*fault)(const char* why) = nullptr;

  // Dung phep tru khong dau nen van dung khi millis() quay vong.
  static constexpr bool elapsed(uint32_t now, uint32_t since, uint32_t duration) {
    return uint32_t(now - since) >= duration;
  }

  // Tat ca 6 solenoid ve OFF, xoa moi hang doi va ghi chu.
  constexpr void clear() {
    for (uint8_t i = 0; i < CHANNELS; ++i) {
      if (output) output(i, false);
      channels[i].phase = 0;
      channels[i].shots.clear();
      gates[i].passing = !gatePassPowered;  // cua chan: mat dien = CHAN (lap dao) hoac CHO QUA (lap thuong)
      gates[i].pending.clear();
      silent[i] = 0;
      for (uint8_t k = 0; k < NOTE_KINDS; ++k) noteCount[k][i] = 0;
    }
    for (uint8_t i = 0; i < LANES; ++i) {
      first[i].clear();
      second[i].clear();
    }
    noteAny = false;
    noteSent = false;
    noteNext = 0;
  }
  // Moi duong roi khoi trang thai ARM deu di qua stop(): tat het roi moi lam viec khac.
  constexpr void stop() {
    armed = false;
    clear();
  }
  constexpr void trip(const char* why) {
    stop();
    if (fault) fault(why);
  }
  constexpr void arm() {
    clear();
    lastSeq = 0;
    lastLane = 0;
    lastRoute = 0;
    for (uint8_t k = 0; k < 2; ++k) ageMin[k] = ageMax[k] = ageCount[k] = 0;
    for (uint8_t i = 0; i < CHANNELS; ++i) seen[i] = blocked[i] = passed[i] = 0;
    armed = true;
    // Cua chan: dau phien moi kenh vao trang thai NGHI (chi ghi ra chan khi khac trang thai mat dien cua clear()).
    for (uint8_t i = 0; gate && i < CHANNELS; ++i)
      if (gates[i].passing != gateRestPass) gateWrite(i, gateRestPass);
  }

  // App gui ITEM. ACK lap lai (cung seq, cung noi dung) khong tao them hat.
  // Cung seq nhung khac noi dung, seq lui, lan ngoai 1..3 (ke ca lan 4) hay nhom la: tu choi.
  constexpr bool accept(uint32_t seq, uint8_t lane, char route, uint32_t now) {
    if (!armed || !seq || lane < 1 || lane > LANES ||
        (route != 'U' && route != 'D' && route != 'R' && route != 'X')) return false;
    if (seq == lastSeq) return lane == lastLane && route == lastRoute;
    if (seq < lastSeq) return false;
    if (!first[lane - 1].push({seq, now, route})) {
      trip("QUEUE1_FULL");
      return false;
    }
    lastSeq = seq;
    lastLane = lane;
    lastRoute = route;
    return true;
  }

  // Danh thu tay 1 lan (lenh 1..6 tren Serial Monitor). Chi khi CHUA ARM va solenoid dang ranh.
  // Xung nay do tick() tat sau timing[ch].pulse nhu moi xung khac, roi nghi timing[ch].rest.
  constexpr bool manual(uint8_t ch, uint32_t now) {
    if (armed || ch >= CHANNELS) return false;
    Actuator& c = channels[ch];
    if (c.phase != 0) return false;
    c.phase = 1;
    c.started = now;
    if (output) output(ch, true);
    return true;
  }

  // Chinh sach A: solenoid nay co con BAN luc phat moi den han khong?
  // Phat moi den han sau timing.wait. Phat truoc do cua CUNG solenoid (nhan luc lastShot) cung
  // cho dung timing.wait roi moi danh va nghi. Vay hai phat phai cach nhau it nhat pulse + rest.
  // (Ban 4 lan bao loi PULSE_OVERLAP o dung nguong nay.)
  constexpr bool busy(uint8_t ch, uint32_t now) const {
    const Actuator& c = channels[ch];
    if (c.phase == 0 && c.shots.count == 0) return false;
    return !elapsed(now, c.lastShot, timing[ch].pulse + timing[ch].rest);
  }

  enum ShotResult : uint8_t { SHOT_QUEUED, SHOT_SKIPPED, SHOT_FAULT };
  // Hen mot phat danh cho kenh ch (se danh sau timing.wait).
  constexpr ShotResult shoot(uint8_t ch, uint32_t seq, uint32_t now) {
    if (!strict && busy(ch, now)) return SHOT_SKIPPED;
    if (!channels[ch].shots.push({seq, now})) {
      trip("SHOT_QUEUE_FULL");
      return SHOT_FAULT;
    }
    channels[ch].lastShot = now;
    return SHOT_QUEUED;
  }

  // Che do cua chan: trang thai cua kenh ch sau khi moi lan doi dang hen da den han (true = cho qua).
  constexpr bool gateFinal(uint8_t ch) {
    return gates[ch].pending.count ? gates[ch].pending.back().pass : gates[ch].passing;
  }

  // Che do cua chan: dat trang thai cua kenh i ngay bay gio va ghi ra chan theo chieu dien (gatePassPowered).
  constexpr void gateWrite(uint8_t i, bool pass) {
    gates[i].passing = pass;
    if (output) output(i, pass == gatePassPowered);
  }

  // Che do cua chan: hen trang thai cua kenh ch cho hat vua toi cam bien (dat sau timing.wait trong tick()).
  // pass = true: CHO QUA; false: CHAN. Tra ve false khi da bao loi.
  constexpr bool gateSet(uint8_t ch, uint32_t seq, uint32_t now, bool pass) {
    if (!gates[ch].pending.push({seq, now, pass})) {
      trip("GATE_QUEUE_FULL");
      return false;
    }
    uint32_t& n = pass ? passed[ch] : blocked[ch];
    if (n < 0xFFFFFFFFu) ++n;
    return true;
  }

  constexpr void addNote(uint8_t kind, uint8_t ch) {
    if (kind >= NOTE_KINDS || ch >= CHANNELS) return;
    if (noteCount[kind][ch] < 65535) ++noteCount[kind][ch];
    noteAny = true;
  }

  // Gui toi da MOT dong ghi chu moi noteGap ms; cac lan trung loai/kenh duoc gop thanh so dem.
  // Cam bien nhay lien tuc cung khong lam day duong Serial.
  constexpr void flushNote(uint32_t now) {
    if (noteSent) {
      if (!elapsed(now, noteAt, noteGap)) return;
      noteSent = false;
    }
    if (!noteAny) return;
    const uint8_t cells = NOTE_KINDS * CHANNELS;
    for (uint8_t n = 0; n < cells; ++n) {
      const uint8_t cell = uint8_t((noteNext + n) % cells);
      const uint8_t kind = cell / CHANNELS, ch = cell % CHANNELS;
      if (!noteCount[kind][ch]) continue;
      if (note) note(kind, ch < LANES ? 1 : 2, uint8_t(ch % LANES + 1), noteCount[kind][ch]);
      noteCount[kind][ch] = 0;
      noteNext = uint8_t((cell + 1) % cells);
      noteAt = now;
      noteSent = true;
      return;
    }
    noteAny = false;
  }

  // Chinh sach A: bo cac muc nam qua lau o dau hang doi (ITEM ao, hat roi khoi bang, hat khong toi).
  // Moi muc bi bo co mot dong EVENT ...:EXPIRED (hoac NOTE neu khong co seq) va duoc dem vao
  // silent[kenh]; tick() dung may khi so dem do cham silentLimit (xem silentFault()).
  constexpr void expire(uint8_t lane, bool stage2, uint32_t now) {
    Ring<Fruit, 32>& q = stage2 ? second[lane] : first[lane];
    const uint32_t maxAge = stage2 ? secondMaxAge : firstMaxAge;
    const uint8_t ch = uint8_t((stage2 ? LANES : 0) + lane);
    while (q.count && elapsed(now, q.front().created, maxAge)) {
      const Fruit old = q.pop();
      if (silent[ch] < 255) ++silent[ch];
      if (old.seq) {
        if (event) event(old.seq, stage2 ? 2 : 1, "EXPIRED");
      } else {
        addNote(NOTE_EXPIRED, ch);
      }
    }
  }

  // Cam bien cua kenh ch da de silentLimit muc lien tiep het han ma khong thay hat nao:
  // cam bien hong / lech / bi che, vung lan trong app ve sai, hoac (khoi 2) cam bien khoi 1 bao gia.
  // Day KHONG phai truong hop "AI sot 1-5 hat / 100" cua chinh sach A -> tat het, bao loi.
  constexpr bool silentFault(uint8_t ch) {
    if (!silentLimit || silent[ch] < silentLimit) return false;
    const char* const name[CHANNELS] = {"SENSOR_SILENT_K1L1", "SENSOR_SILENT_K1L2", "SENSOR_SILENT_K1L3",
                                        "SENSOR_SILENT_K2L1", "SENSOR_SILENT_K2L2", "SENSOR_SILENT_K2L3"};
    trip(name[ch]);
    return true;
  }

  // Cam bien cua kenh ch vua thay MOT hat (mot canh phat hien = mot hat).
  constexpr void sensor(uint8_t ch, uint32_t now) {
    if (!armed || ch >= CHANNELS) return;
    const uint8_t lane = ch % LANES;
    const bool stage2 = ch >= LANES;
    const uint8_t stage = stage2 ? 2 : 1;
    Ring<Fruit, 32>& q = stage2 ? second[lane] : first[lane];

    // 1) Muc qua han o dau hang: B = loi, A = bo roi xet tiep.
    if (strict) {
      if (q.count && elapsed(now, q.front().created, stage2 ? secondMaxAge : firstMaxAge)) {
        trip("STALE_ITEM");
        return;
      }
    } else {
      expire(lane, stage2, now);
    }
    silent[ch] = 0;  // cam bien nay vua thay hat: no con song
    gates[ch].lastFruit = now;
    if (seen[ch] < 0xFFFFFFFFu) ++seen[ch];

    // 2) Co muc nao la cua hat nay khong? Chi xet muc CU NHAT; neu no con qua moi thi moi muc
    //    phia sau cung qua moi. (MinAge = 0 thi muc nao cung du tuoi.)
    const bool known = q.count && elapsed(now, q.front().created, stage2 ? secondMinAge : firstMinAge);
    if (!known) {
      if (strict) {
        trip(stage2 ? "UNMATCHED_SENSOR2" : "UNMATCHED_SENSOR1");
        return;
      }
      const uint8_t why = q.count ? NOTE_EARLY : NOTE_NOITEM;
      if (!stage2) {
        // Khoi 1 KHONG danh hat la (khong biet no co xanh khong). Ghi mot muc 'X' khong co seq vao
        // hang doi khoi 2, dung thu tu trong lan: toi cam bien khoi 2, hat la lay DUNG muc nay chu
        // khong lay nham muc cua hat di sau no. Khoi 2 xu ly muc do nhu hat chua chac:
        // ke hoach 'T' va 'D' danh, ke hoach 'R' KHONG danh.
        // Cua chan voi NGHI = CHO QUA: giu nguyen trang thai cua (xem dau file); chi hat di tiep moi ghi muc khoi 2.
        const bool keepState = gate && gateRestPass;
        const bool goesOn = !keepState || gateFinal(ch);
        if (goesOn && !second[lane].push({0, now, 'X'})) {
          trip("QUEUE2_FULL");
          return;
        }
        if (keepState) {
          uint32_t& n = goesOn ? passed[ch] : blocked[ch];
          if (n < 0xFFFFFFFFu) ++n;
        } else if (gate && !gateSet(ch, 0, now, true)) {
          return;  // cua chan (NGHI = chan): hat la di tiep toi khoi 2
        }
        addNote(why, ch);
        return;
      }
      if (!block2HitsAll && block2HitsRipe) {
        // Ke hoach 'R': khoi 2 chi danh hat AI da bao la CHIN. Hat la KHONG bi danh, chay toi cuoi
        // bang cung hat khong dat. Chi ghi chu.
        if (gate && !gateSet(ch, 0, now, true)) return;
        addNote(why, ch);
        return;
      }
      // Ke hoach 'T': khoi 2 danh MOI vat di qua cam bien, co muc dang cho hay khong (muc con qua moi, neu
      //   co, van nam lai trong hang doi cho hat cua no).
      // Ke hoach 'D': khoi 2 danh hat la nhu hat chua chac, de no khong lan vao hat chin o cuoi bang.
      if (gate) {  // cua chan: chan hat la
        if (gateSet(ch, 0, now, false)) addNote(why, ch);
        return;
      }
      const ShotResult r = shoot(ch, 0, now);
      if (r == SHOT_FAULT) return;
      addNote(r == SHOT_QUEUED ? why : uint8_t(NOTE_BUSY), ch);
      return;
    }

    // 3) Hat co muc khop: lay muc cu nhat. Ghi lai tuoi cua no (sketch bao min / max cho app).
    const Fruit item = q.pop();
    const uint32_t age = uint32_t(now - item.created);
    const uint8_t k = stage2 ? 1 : 0;
    if (!ageCount[k] || age < ageMin[k]) ageMin[k] = age;
    if (!ageCount[k] || age > ageMax[k]) ageMax[k] = age;
    if (ageCount[k] < 0xFFFFFFFFu) ++ageCount[k];
    // Khoi 1 chi danh U (ca ba ke hoach).
    // Khoi 2, ke hoach 'T': LUON danh, bat ke muc vua lay la nhom gi (R, D, X, U con sot, muc khong seq).
    //   Muc chi con dung de dong EVENT WAIT / ACT / SKIP mang dung seq.
    // Khoi 2, ke hoach 'R': CHI danh muc 'R' co seq (= AI da gui lenh R cho hat nay). D, X, muc khong
    //   seq (hat la) va U con sot (khoi 1 da bo phat vi solenoid ban) di qua, chay toi cuoi bang.
    //   D, X bao PASS; U con sot khong bao gi (xem leftoverGreen ben duoi).
    // Khoi 2, ke hoach 'D': danh D, X va U con sot. R khong bao gio bi danh.
    const bool eject = !stage2 ? (item.route == 'U')
                     : block2HitsAll ? true
                     : block2HitsRipe ? (item.route == 'R' && item.seq != 0)
                     : (item.route == 'D' || item.route == 'X' || item.route == 'U');
    if (!eject) {
      if (!stage2 && !second[lane].push({item.seq, now, item.route})) {
        trip("QUEUE2_FULL");
        return;
      }
      // Ke hoach 'R', muc 'U' con sot o khoi 2 (khoi 1 da bo phat cua hat xanh nay): hat di qua va nam o cuoi
      // bang, KHONG nam trong thung hat xanh. Khong bao PASS, de trong app lenh do dung lai o "block1_SKIP"
      // (het phien thanh "unconfirmed") chu khong bi tinh la da giao dung cho.
      // (Ke hoach 'T' khong bao gio toi day o khoi 2: khoi 2 luon danh.)
      const bool leftoverGreen = stage2 && block2HitsRipe && item.route == 'U';
      if (gate && !gateSet(ch, item.seq, now, true)) return;  // cua chan: cho qua
      if (event && item.seq && !leftoverGreen) event(item.seq, stage, "PASS");
      return;
    }
    if (gate) {  // cua chan: chan hat nay (giu chan neu dang chan); ACT khi cua dong lai trong tick()
      if (gateSet(ch, item.seq, now, false) && event && item.seq) event(item.seq, stage, "WAIT");
      return;
    }
    const ShotResult r = shoot(ch, item.seq, now);
    if (r == SHOT_FAULT) return;
    if (r == SHOT_QUEUED) {
      if (event && item.seq) event(item.seq, stage, "WAIT");
      return;
    }
    // SHOT_SKIPPED (chi chinh sach A): solenoid con ban, hat nay KHONG bi danh o khoi nay.
    // O khoi 1 hat xanh di tiep: ghi vao hang doi khoi 2 va GIU nhom 'U'. Ke hoach 'T' va 'D': khoi 2 danh no.
    //   Ke hoach 'R': khoi 2 KHONG danh no (no khong phai hat chin) -> chay toi cuoi bang.
    // O khoi 2 hat chay toi cuoi bang (ke hoach 'T': chi nhung hat nay moi toi duoc cuoi bang;
    //   ke hoach 'R': mot hat chin lan sang phia hat khong dat).
    if (!stage2 && !second[lane].push({item.seq, now, item.route})) {
      trip("QUEUE2_FULL");
      return;
    }
    if (item.seq) {
      if (event) event(item.seq, stage, "SKIP");
    } else {
      addNote(NOTE_BUSY, ch);
    }
  }

  // Goi moi vong loop.
  constexpr void tick(uint32_t now) {
    // 1) Tat xung het han; het nghi thi ve ranh. LUON chay, ke ca khi chua ARM, vi lenh danh
    //    thu tay dung chung may trang thai nay. Khong co duong nao bo qua buoc tat nay.
    for (uint8_t i = 0; i < CHANNELS; ++i) {
      Actuator& c = channels[i];
      const Timing& t = timing[i];
      if (c.phase == 1 && elapsed(now, c.started, t.pulse)) {
        if (output) output(i, false);
        c.phase = 2;
        c.started = now;
      }
      if (c.phase == 2 && elapsed(now, c.started, t.rest)) c.phase = 0;
    }
    if (!armed) return;

    // 2) Muc nam qua lau trong hang doi: B = loi ngay; A = bo, va loi khi mot cam bien im lang.
    for (uint8_t lane = 0; lane < LANES; ++lane) {
      if (strict) {
        if ((first[lane].count && elapsed(now, first[lane].front().created, firstMaxAge)) ||
            (second[lane].count && elapsed(now, second[lane].front().created, secondMaxAge))) {
          trip("STALE_QUEUE");
          return;
        }
      } else {
        expire(lane, false, now);
        expire(lane, true, now);
        if (silentFault(lane) || silentFault(uint8_t(LANES + lane))) return;
      }
    }

    // 3a) Che do cua chan: den han thi dat trang thai da hen (dung thu tu hat); gateIdle ms khong co hat
    //     nao qua cam bien cua kenh thi ve trang thai NGHI (gateRestPass).
    if (gate) {
      for (uint8_t i = 0; i < CHANNELS; ++i) {
        Gate& g = gates[i];
        while (g.pending.count && elapsed(now, g.pending.front().created, timing[i].wait)) {
          const Switch s = g.pending.pop();
          if (s.pass != g.passing) gateWrite(i, s.pass);
          if (!s.pass && event && s.seq) event(s.seq, i >= LANES ? 2 : 1, "ACT");
        }
        if (gateIdle && g.passing != gateRestPass && !g.pending.count &&
            elapsed(now, g.lastFruit, timing[i].wait + gateIdle))
          gateWrite(i, gateRestPass);
      }
    }

    // 3) Phat den han thi danh (che do cua chan khong bao gio hen phat nao).
    for (uint8_t i = 0; i < CHANNELS; ++i) {
      Actuator& c = channels[i];
      if (!c.shots.count || !elapsed(now, c.shots.front().created, timing[i].wait)) continue;
      if (c.phase != 0) {
        if (strict) {
          trip("PULSE_OVERLAP");
          return;
        }
        // Chinh sach A: phat nay da duoc busy() xet la kip; neu solenoid con nghi thi chi con
        // vai ms do do tre vong lap. Cho het nghi roi danh o vong loop sau.
        continue;
      }
      const Shot s = c.shots.pop();
      c.phase = 1;
      c.started = now;
      if (output) output(i, true);
      if (event && s.seq) event(s.seq, i >= LANES ? 2 : 1, "ACT");
    }

    // 4) Ghi chu (toi da mot dong moi noteGap ms).
    flushNote(now);
  }
};
