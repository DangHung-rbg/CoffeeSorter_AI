// CoffeeSorter_ESP32_TestSolenoid - THU CAM BIEN VA SOLENOID, KHONG CAN APP, KHONG CAN AI.
//
// Nap sketch nay thi firmware phan loai (CoffeeSorter_ESP32_3Lan) bi thay the: app KHONG bat tay duoc voi bo.
// Thu xong phai nap lai D:\Project\CoffeeSorter_ESP32_3Lan truoc khi chay app.
//
// Chan va cuc tinh giong het CoffeeSorter_ESP32_3Lan (solenoid lap binh thuong: MAT DIEN = cho qua, CO DIEN = danh):
//   kenh  ten   cam bien  solenoid
//    1    K1L1  GPIO27    GPIO26      khoi 1 (dau bang)
//    2    K1L2  GPIO32    GPIO18
//    3    K1L3  GPIO33    GPIO19
//    4    K2L1  GPIO34    GPIO21      khoi 2
//    5    K2L2  GPIO35    GPIO22
//    6    K2L3  GPIO36    GPIO16
//   Cam bien: CO VAT = LOW. MOSFET: HIGH = solenoid CO DIEN.
//
// LAM GI:
//   - CAM BIEN: moi lan mot cam bien doi trang thai (trong -> CO VAT -> trong) thi in ra, kem so lan da thay vat.
//     Cam bien bi che lien tuc qua 3 giay thi canh bao.
//   - SOLENOID: go 1..6 de danh thu kenh do 1 lan; go t de danh lan luot ca 6 (cach nhau 0,5 s).
//   - NOI (bat san): vat qua cam bien kenh nao thi solenoid CUNG KENH danh: cho CHO ms -> co dien DANH ms
//     -> nghi NGHI ms. Vat toi luc solenoid dang ban thi BO QUA (co dem). Go n de tat / bat NOI.
//
// LENH qua Serial Monitor (115200 baud, chon "Newline"; go roi Enter):
//   1..6 = danh thu kenh do     t = danh lan luot ca 6     n = tat / bat NOI cam bien -> solenoid
//   s = trang thai 6 kenh       r = xoa bo dem             x = DUNG HET (tat solenoid, tat NOI)
//   c180 = Cho 180 ms ca 6 kenh            d80 = Danh 80 ms ca 6 kenh
// Thoi gian mac dinh tung kenh = bang Cau hinh cua app luc chu may chinh ngay 30/10/2026 (phien 358).

#include <Arduino.h>
#include <stdio.h>
#include <stdarg.h>
#include <stdlib.h>
#if defined(ARDUINO_ARCH_ESP32)
#include "driver/gpio.h"
#endif

const uint8_t CHANNELS = 6;
const char* const NAME[CHANNELS] = {"K1L1", "K1L2", "K1L3", "K2L1", "K2L2", "K2L3"};
const uint8_t SENSOR_PIN[CHANNELS] = {27, 32, 33, 34, 35, 36};
const uint8_t MOSFET_PIN[CHANNELS] = {26, 18, 19, 21, 22, 16};
const uint8_t SENSOR_ACTIVE = LOW;
const uint8_t MOSFET_ON = HIGH;
const uint8_t MOSFET_OFF = LOW;

// Thoi gian tung kenh (ms). Sua o day roi nap lai, hoac dung lenh c / d luc dang chay.
uint32_t choMs[CHANNELS] = {180, 200, 180, 200, 198, 200};
uint32_t danhMs[CHANNELS] = {80, 80, 80, 80, 80, 80};
uint32_t nghiMs[CHANNELS] = {100, 100, 300, 300, 300, 300};

const uint32_t DETECT_DEBOUNCE_MS = 3;    // cam bien phai bao CO VAT lien tuc bay nhieu ms
const uint32_t CLEAR_DEBOUNCE_MS = 30;    // cam bien phai TRONG lien tuc bay nhieu ms moi tinh vat moi
const uint32_t BOOT_SETTLE_MS = 1000;     // sau khi cap dien bay nhieu ms: khong danh
const uint32_t STUCK_MS = 3000;           // cam bien bi che lien tuc lau hon -> canh bao
const uint32_t PULSE_MAX_MS = 3000;       // khong xung nao dai hon
const uint32_t PULSE_GUARD_MS = 100;      // chot thu hai: co dien qua MAX + GUARD -> tat het
const uint32_t SWEEP_GAP_MS = 500;        // lenh t: khoang cach giua hai solenoid
const uint32_t LINE_IDLE_MS = 150;        // Serial Monitor "No line ending": het go bay lau thi coi la xong lenh

enum Phase : uint8_t { IDLE, WAITING, PULSE, REST };
const char* const PHASE_NAME[] = {"ranh", "sap danh", "DANG DANH", "nghi"};

struct Channel {
  bool candidate = false, stable = false, stuckReported = false;
  uint32_t changedAt = 0, presentSince = 0;
  Phase phase = IDLE;
  uint32_t phaseAt = 0;
  bool outputOn = false;
  uint32_t outputSince = 0;
  uint32_t seen = 0, hits = 0, skipped = 0;
};

Channel ch[CHANNELS];
bool linked = true;          // NOI: cam bien kich solenoid cung kenh
int8_t sweepNext = -1;       // lenh t: kenh sap danh tiep, -1 = khong chay
uint32_t sweepAt = 0;
uint32_t bootTime = 0;
char lineBuf[24];
uint8_t lineLen = 0;
uint32_t lineAt = 0;

bool elapsed(uint32_t now, uint32_t since, uint32_t ms) { return uint32_t(now - since) >= ms; }

void say(const char* fmt, ...) {
  char buf[200];
  va_list ap;
  va_start(ap, fmt);
  int n = vsnprintf(buf, sizeof buf - 1, fmt, ap);
  va_end(ap);
  if (n < 0) return;
  if (n > int(sizeof buf) - 2) n = int(sizeof buf) - 2;
  buf[n++] = '\n';
  Serial.write(reinterpret_cast<const uint8_t*>(buf), size_t(n));
}

// Ghi muc OFF vao chot ngo ra TRUOC khi chan thanh OUTPUT (core ESP32 3.x bo qua digitalWrite() goi truoc
// pinMode()), de solenoid khong giat luc khoi dong.
void latchOff(uint8_t pin) {
#if defined(ARDUINO_ARCH_ESP32)
  gpio_set_level(gpio_num_t(pin), MOSFET_OFF);
#else
  digitalWrite(pin, MOSFET_OFF);
#endif
}

void setOutput(uint8_t i, bool on, uint32_t now) {
  digitalWrite(MOSFET_PIN[i], on ? MOSFET_ON : MOSFET_OFF);
  if (on && !ch[i].outputOn) ch[i].outputSince = now;
  ch[i].outputOn = on;
}

void stopAll(uint32_t now) {
  for (uint8_t i = 0; i < CHANNELS; ++i) { setOutput(i, false, now); ch[i].phase = IDLE; }
  sweepNext = -1;
}

// Danh kenh i ngay (bo qua Cho). Tra ve false neu solenoid dang ban.
bool fireNow(uint8_t i, uint32_t now) {
  Channel& c = ch[i];
  if (c.phase == PULSE || c.phase == REST) return false;
  setOutput(i, true, now);
  c.phase = PULSE;
  c.phaseAt = now;
  c.hits++;
  say("%s: DANH %lu ms (lan %lu)", NAME[i], (unsigned long)danhMs[i], (unsigned long)c.hits);
  return true;
}

void printHelp() {
  say("Lenh: 1..6 = danh thu kenh | t = danh lan luot ca 6 | n = tat/bat NOI cam bien->solenoid | s = trang thai");
  say("      r = xoa dem | x = DUNG HET | c180 = Cho 180 ms | d80 = Danh 80 ms (ca 6 kenh)");
}

void printStatus() {
  say("NOI cam bien -> solenoid: %s", linked ? "BAT (vat qua cam bien thi solenoid cung kenh danh)" : "TAT (chi doc cam bien)");
  for (uint8_t i = 0; i < CHANNELS; ++i) {
    say("%s | CB GPIO%u RAW=%d (%s) thay %lu | SOL GPIO%u %s, cho %lu danh %lu nghi %lu ms | danh %lu, bo qua %lu",
        NAME[i], unsigned(SENSOR_PIN[i]), digitalRead(SENSOR_PIN[i]), ch[i].stable ? "CO VAT" : "trong",
        (unsigned long)ch[i].seen, unsigned(MOSFET_PIN[i]), PHASE_NAME[ch[i].phase], (unsigned long)choMs[i],
        (unsigned long)danhMs[i], (unsigned long)nghiMs[i], (unsigned long)ch[i].hits, (unsigned long)ch[i].skipped);
  }
  say("RAW 0 = co vat, 1 = trong (cam bien active LOW).");
}

void onObject(uint8_t i, uint32_t now) {
  Channel& c = ch[i];
  c.seen++;
  if (!linked || !elapsed(now, bootTime, BOOT_SETTLE_MS)) {
    say("%s: CO VAT (lan %lu)", NAME[i], (unsigned long)c.seen);
    return;
  }
  if (c.phase != IDLE) {
    c.skipped++;
    say("%s: CO VAT (lan %lu) nhung solenoid dang %s -> BO QUA", NAME[i], (unsigned long)c.seen, PHASE_NAME[c.phase]);
    return;
  }
  c.phase = WAITING;
  c.phaseAt = now;
  say("%s: CO VAT (lan %lu) -> danh sau %lu ms", NAME[i], (unsigned long)c.seen, (unsigned long)choMs[i]);
}

void readSensor(uint8_t i, uint32_t now) {
  Channel& c = ch[i];
  bool raw = digitalRead(SENSOR_PIN[i]) == SENSOR_ACTIVE;
  if (raw != c.candidate) { c.candidate = raw; c.changedAt = now; }
  if (c.candidate != c.stable && elapsed(now, c.changedAt, c.candidate ? DETECT_DEBOUNCE_MS : CLEAR_DEBOUNCE_MS)) {
    c.stable = c.candidate;
    if (c.stable) { c.presentSince = now; c.stuckReported = false; onObject(i, now); }
    else say("%s: trong (bi che %lu ms)", NAME[i], (unsigned long)(now - c.presentSince));
  }
  if (c.stable && !c.stuckReported && elapsed(now, c.presentSince, STUCK_MS)) {
    c.stuckReported = true;
    say("%s: CANH BAO cam bien bi che lien tuc qua %lu ms (ket hat / lech / chinh do nhay?)", NAME[i], (unsigned long)STUCK_MS);
  }
}

void runOutput(uint8_t i, uint32_t now) {
  Channel& c = ch[i];
  switch (c.phase) {
    case WAITING:
      if (elapsed(now, c.phaseAt, choMs[i])) { c.phase = IDLE; fireNow(i, now); }
      break;
    case PULSE:
      if (elapsed(now, c.phaseAt, danhMs[i])) { setOutput(i, false, now); c.phase = REST; c.phaseAt = now; }
      break;
    case REST:
      if (elapsed(now, c.phaseAt, nghiMs[i])) c.phase = IDLE;
      break;
    default:
      break;
  }
}

bool setAll(const char* s, uint32_t lo, uint32_t hi, uint32_t* arr, const char* what) {
  if (!*s) return false;
  for (const char* p = s; *p; ++p) if (*p < '0' || *p > '9') return false;
  unsigned long v = strtoul(s, nullptr, 10);
  if (v < lo || v > hi) { say("%s phai tu %lu toi %lu ms.", what, (unsigned long)lo, (unsigned long)hi); return true; }
  for (uint8_t i = 0; i < CHANNELS; ++i) arr[i] = uint32_t(v);
  say("%s = %lu ms cho ca 6 kenh.", what, v);
  return true;
}

void runCommand(const char* s, uint32_t now) {
  char k = s[0];
  if (k >= 'A' && k <= 'Z') k = char(k - 'A' + 'a');
  bool single = s[1] == 0;
  if (single && k >= '1' && k <= '6') {
    uint8_t i = uint8_t(k - '1');
    if (!fireNow(i, now)) say("%s dang ban, thu lai sau.", NAME[i]);
    return;
  }
  if (single && k == 't') { sweepNext = 0; sweepAt = now; say("Danh lan luot ca 6 solenoid, cach nhau %lu ms.", (unsigned long)SWEEP_GAP_MS); return; }
  if (single && k == 'n') { linked = !linked; say("NOI cam bien -> solenoid: %s", linked ? "BAT" : "TAT (chi doc cam bien)"); return; }
  if (single && k == 's') { printStatus(); return; }
  if (single && k == 'r') { for (uint8_t i = 0; i < CHANNELS; ++i) ch[i].seen = ch[i].hits = ch[i].skipped = 0; say("Da xoa bo dem."); return; }
  if (single && k == 'x') { stopAll(now); linked = false; say("DUNG HET: tat moi solenoid, tat NOI. Go n de bat lai NOI."); return; }
  if (k == 'c' && setAll(s + 1, 0, 5000, choMs, "Cho")) return;
  if (k == 'd' && setAll(s + 1, 1, PULSE_MAX_MS, danhMs, "Danh")) return;
  printHelp();
}

void handleSerial(uint32_t now) {
  while (Serial.available() > 0) {
    char k = char(Serial.read());
    if (k == '\r' || k == '\n') {
      if (lineLen) { lineBuf[lineLen] = 0; runCommand(lineBuf, now); lineLen = 0; }
      continue;
    }
    if (k == ' ') continue;
    if (lineLen < sizeof lineBuf - 1) lineBuf[lineLen++] = k;
    lineAt = now;
  }
  if (lineLen && elapsed(now, lineAt, LINE_IDLE_MS)) { lineBuf[lineLen] = 0; runCommand(lineBuf, now); lineLen = 0; }
}

void setup() {
  for (uint8_t i = 0; i < CHANNELS; ++i) {
    latchOff(MOSFET_PIN[i]);
    pinMode(MOSFET_PIN[i], OUTPUT);
    digitalWrite(MOSFET_PIN[i], MOSFET_OFF);
    pinMode(SENSOR_PIN[i], INPUT);
  }
#if defined(ARDUINO_ARCH_ESP32)
  Serial.setTxBufferSize(2048);  // in log khong lam tre solenoid
#endif
  Serial.begin(115200);
  bootTime = millis();
  for (uint8_t i = 0; i < CHANNELS; ++i) {
    bool raw = digitalRead(SENSOR_PIN[i]) == SENSOR_ACTIVE;
    ch[i].candidate = ch[i].stable = raw;  // vat nam san truoc cam bien luc bat may khong bi tinh
    ch[i].changedAt = ch[i].presentSince = bootTime;
  }
  say("");
  say("=== THU CAM BIEN VA SOLENOID (khong can app, khong can AI) ===");
  printHelp();
  printStatus();
}

void loop() {
  uint32_t now = millis();
  handleSerial(now);
  for (uint8_t i = 0; i < CHANNELS; ++i) {
    readSensor(i, now);
    runOutput(i, now);
  }
  if (sweepNext >= 0 && elapsed(now, sweepAt, SWEEP_GAP_MS)) {
    if (!fireNow(uint8_t(sweepNext), now)) say("%s dang ban, bo qua.", NAME[sweepNext]);
    sweepAt = now;
    if (++sweepNext >= CHANNELS) sweepNext = -1;
  }
  // Chot thu hai: du code tren co loi, khong cuon nao co dien qua PULSE_MAX_MS + PULSE_GUARD_MS.
  for (uint8_t i = 0; i < CHANNELS; ++i) {
    if (ch[i].outputOn && elapsed(now, ch[i].outputSince, PULSE_MAX_MS + PULSE_GUARD_MS)) {
      stopAll(now);
      linked = false;
      say("LOI: %s co dien qua %lu ms -> da tat het va tat NOI. Go n de bat lai.", NAME[i], (unsigned long)PULSE_MAX_MS);
      break;
    }
  }
}
