// CoffeeSorter_ESP32_TestDanh - sketch THU co khi: vat di qua cam bien -> solenoid cung kenh danh.
//
// KHONG can app, KHONG can AI. Dung de kiem tra cam bien, solenoid va thoi gian Cho / Danh / Nghi.
// Nap sketch nay thi firmware phan loai (CoffeeSorter_ESP32_3Lan) bi thay the: app se KHONG bat tay
// duoc voi bo. Thu xong phai nap lai CoffeeSorter_ESP32_3Lan truoc khi chay app.
//
// Chan va cuc tinh giong het CoffeeSorter_ESP32_3Lan:
//   kenh  ten   cam bien  solenoid
//    1    K1L1  GPIO27    GPIO26      khoi 1 = cam bien / solenoid dau bang
//    2    K1L2  GPIO32    GPIO18
//    3    K1L3  GPIO33    GPIO19
//    4    K2L1  GPIO34    GPIO21      khoi 2
//    5    K2L2  GPIO35    GPIO22
//    6    K2L3  GPIO36    GPIO16
//   Cam bien: CO VAT = LOW. MOSFET: HIGH = solenoid co dien (S/IN phai co pull-down 10k xuong GND).
//
// Moi kenh: cam bien thay MOT vat moi (canh "trong -> co vat", da loc nhieu) -> cho CHO_MS ->
// solenoid co dien DANH_MS -> nghi NGHI_MS. Vat toi khi solenoid dang cho / danh / nghi thi BO QUA
// (in "BO QUA"). Vat nam yen truoc cam bien chi bi danh mot lan; cam bien bi che lien tuc qua
// STUCK_MS thi in canh bao. Trong BOOT_SETTLE_MS dau tien sau khi cap dien, khong danh.
//
// Lenh qua Serial Monitor (115200, go mot chu roi Enter):
//   x  tat / bat danh (khi tat, cam bien van dem)      s  in trang thai 6 kenh
//   a  danh ca hai khoi    1  chi khoi 1    2  chi khoi 2
// Mac dinh danh ca hai khoi: khoi 1 da gat vat ra thi khoi 2 khong thay gi. Muon thu khoi 2, go '2'.

#include <Arduino.h>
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

// Thoi gian tung kenh (ms), theo bang Cau hinh cua app ngay 29/10/2026. Sua o day roi nap lai.
//   CHO  = tu luc cam bien thay vat toi luc solenoid co dien (danh som -> tang, danh tre -> giam)
//   DANH = solenoid co dien bao lau
//   NGHI = sau khi tat, bao lau moi nhan vat tiep theo
constexpr uint32_t CHO_MS[CHANNELS] = {150, 150, 150, 150, 150, 150};
constexpr uint32_t DANH_MS[CHANNELS] = {100, 100, 100, 100, 100, 100};
constexpr uint32_t NGHI_MS[CHANNELS] = {300, 300, 300, 300, 300, 300};

const uint32_t DETECT_DEBOUNCE_MS = 3;   // cam bien phai bao CO VAT lien tuc bay nhieu ms
const uint32_t CLEAR_DEBOUNCE_MS = 30;   // cam bien phai TRONG lien tuc bay nhieu ms moi tinh vat moi
const uint32_t BOOT_SETTLE_MS = 1000;    // sau khi cap dien, bay nhieu ms dau khong danh
const uint32_t STUCK_MS = 3000;          // cam bien bi che lien tuc lau hon -> canh bao (ket hat, lech, day long)
constexpr uint32_t PULSE_MAX_MS = 3000;  // khong solenoid nao duoc co dien lau hon
const uint32_t PULSE_GUARD_MS = 100;     // chot thu hai: co dien qua MAX + GUARD -> tat het, tat danh

constexpr bool pulsesOk() {
  for (uint8_t i = 0; i < CHANNELS; ++i)
    if (DANH_MS[i] < 1 || DANH_MS[i] > PULSE_MAX_MS) return false;
  return true;
}
static_assert(pulsesOk(), "DANH_MS moi kenh phai tu 1 toi PULSE_MAX_MS");

enum Phase : uint8_t { IDLE, WAITING, PULSE, REST };
const char* const PHASE_NAME[] = {"ranh", "cho", "DANH", "nghi"};

struct Channel {
  bool candidate = false;      // muc doc duoc gan nhat (true = co vat)
  bool stable = false;         // muc da loc nhieu
  uint32_t changedAt = 0;      // luc candidate doi
  uint32_t presentSince = 0;   // luc stable thanh "co vat"
  bool stuckReported = false;
  Phase phase = IDLE;
  uint32_t phaseAt = 0;
  bool outputOn = false;
  uint32_t outputSince = 0;
  uint32_t seen = 0, hits = 0, skipped = 0;
};

Channel ch[CHANNELS];
bool enabled = true;
uint8_t blockMode = 0;  // 0 = ca hai khoi, 1 = chi khoi 1, 2 = chi khoi 2
uint32_t bootTime = 0;

bool elapsed(uint32_t now, uint32_t since, uint32_t ms) { return uint32_t(now - since) >= ms; }

// Ghi muc OFF vao chot ngo ra TRUOC khi chan thanh OUTPUT (core ESP32 3.x bo qua digitalWrite()
// goi truoc pinMode()), de solenoid khong giat luc khoi dong.
void latchOff(uint8_t pin) {
#if defined(ARDUINO_ARCH_ESP32)
  gpio_set_level(gpio_num_t(pin), MOSFET_OFF);
#else
  digitalWrite(pin, MOSFET_OFF);
#endif
}

void setOutput(uint8_t i, bool on, uint32_t now) {
  digitalWrite(MOSFET_PIN[i], on ? MOSFET_ON : MOSFET_OFF);
  ch[i].outputOn = on;
  if (on) ch[i].outputSince = now;
}

bool channelAllowed(uint8_t i) {
  if (!enabled) return false;
  if (blockMode == 1) return i < 3;
  if (blockMode == 2) return i >= 3;
  return true;
}

// Kenh nao vua bi tat (lenh x / 1 / 2): bo lan danh dang cho, cat xung dang danh roi cho nghi.
void dropDisallowed(uint32_t now) {
  for (uint8_t i = 0; i < CHANNELS; ++i) {
    if (channelAllowed(i)) continue;
    if (ch[i].phase == WAITING) ch[i].phase = IDLE;
    if (ch[i].phase == PULSE) {
      setOutput(i, false, now);
      ch[i].phase = REST;
      ch[i].phaseAt = now;
    }
  }
}

void printMode() {
  if (!enabled) Serial.println("Che do: TAT danh (cam bien van dem). Go 'x' de bat.");
  else if (blockMode == 1) Serial.println("Che do: chi KHOI 1 danh.");
  else if (blockMode == 2) Serial.println("Che do: chi KHOI 2 danh.");
  else Serial.println("Che do: CA HAI KHOI danh.");
}

void printHelp() {
  Serial.println("Lenh: x = tat/bat danh | s = trang thai | a = ca hai khoi | 1 = chi khoi 1 | 2 = chi khoi 2");
}

void printStatus() {
  printMode();
  for (uint8_t i = 0; i < CHANNELS; ++i) {
    Serial.printf("%s | CB GPIO%u RAW=%d (%s) | SOL GPIO%u %s | cho %lu danh %lu nghi %lu ms | thay %lu, danh %lu, bo qua %lu\n",
                  NAME[i], unsigned(SENSOR_PIN[i]), digitalRead(SENSOR_PIN[i]), ch[i].stable ? "CO VAT" : "trong",
                  unsigned(MOSFET_PIN[i]), PHASE_NAME[ch[i].phase], (unsigned long)CHO_MS[i],
                  (unsigned long)DANH_MS[i], (unsigned long)NGHI_MS[i], (unsigned long)ch[i].seen,
                  (unsigned long)ch[i].hits, (unsigned long)ch[i].skipped);
  }
  Serial.println("RAW 0 = co vat, 1 = trong (cam bien active LOW).");
}

void onObject(uint8_t i, uint32_t now) {
  Channel& c = ch[i];
  c.seen++;
  if (!elapsed(now, bootTime, BOOT_SETTLE_MS)) {
    Serial.printf("%s: thay vat #%lu luc vua cap dien -> khong danh\n", NAME[i], (unsigned long)c.seen);
    return;
  }
  if (!channelAllowed(i)) {
    Serial.printf("%s: thay vat #%lu (kenh dang tat, khong danh)\n", NAME[i], (unsigned long)c.seen);
    return;
  }
  if (c.phase != IDLE) {
    c.skipped++;
    Serial.printf("%s: thay vat #%lu nhung solenoid dang %s -> BO QUA\n", NAME[i], (unsigned long)c.seen,
                  PHASE_NAME[c.phase]);
    return;
  }
  c.phase = WAITING;
  c.phaseAt = now;
  Serial.printf("%s: thay vat #%lu -> danh sau %lu ms\n", NAME[i], (unsigned long)c.seen, (unsigned long)CHO_MS[i]);
}

void readSensor(uint8_t i, uint32_t now) {
  Channel& c = ch[i];
  bool raw = digitalRead(SENSOR_PIN[i]) == SENSOR_ACTIVE;
  if (raw != c.candidate) {
    c.candidate = raw;
    c.changedAt = now;
  }
  if (c.candidate != c.stable && elapsed(now, c.changedAt, c.candidate ? DETECT_DEBOUNCE_MS : CLEAR_DEBOUNCE_MS)) {
    c.stable = c.candidate;
    if (c.stable) {
      c.presentSince = now;
      c.stuckReported = false;
      onObject(i, now);
    }
  }
  if (c.stable && !c.stuckReported && elapsed(now, c.presentSince, STUCK_MS)) {
    c.stuckReported = true;
    Serial.printf("%s: CANH BAO cam bien bi che lien tuc qua %lu ms (ket hat / lech / day long?)\n", NAME[i],
                  (unsigned long)STUCK_MS);
  }
}

void runOutput(uint8_t i, uint32_t now) {
  Channel& c = ch[i];
  switch (c.phase) {
    case WAITING:
      if (elapsed(now, c.phaseAt, CHO_MS[i])) {
        setOutput(i, true, now);
        c.phase = PULSE;
        c.phaseAt = now;
        c.hits++;
        Serial.printf("%s: DANH %lu ms (lan %lu)\n", NAME[i], (unsigned long)DANH_MS[i], (unsigned long)c.hits);
      }
      break;
    case PULSE:
      if (elapsed(now, c.phaseAt, DANH_MS[i])) {
        setOutput(i, false, now);
        c.phase = REST;
        c.phaseAt = now;
      }
      break;
    case REST:
      if (elapsed(now, c.phaseAt, NGHI_MS[i])) c.phase = IDLE;
      break;
    default:
      break;
  }
}

void handleSerial(uint32_t now) {
  while (Serial.available() > 0) {
    char k = char(Serial.read());
    switch (k) {
      case 'x': case 'X':
        enabled = !enabled;
        dropDisallowed(now);
        printMode();
        break;
      case 'a': case 'A': blockMode = 0; dropDisallowed(now); printMode(); break;
      case '1': blockMode = 1; dropDisallowed(now); printMode(); break;
      case '2': blockMode = 2; dropDisallowed(now); printMode(); break;
      case 's': case 'S': printStatus(); break;
      case '\r': case '\n': case ' ': break;
      default: printHelp(); break;
    }
  }
}

void setup() {
  for (uint8_t i = 0; i < CHANNELS; ++i) {
    latchOff(MOSFET_PIN[i]);
    pinMode(MOSFET_PIN[i], OUTPUT);
    digitalWrite(MOSFET_PIN[i], MOSFET_OFF);
    pinMode(SENSOR_PIN[i], INPUT);  // GPIO34/35/36 khong co pull-up: OUT cam bien khong duoc tha noi
  }
#if defined(ARDUINO_ARCH_ESP32)
  Serial.setTxBufferSize(2048);  // in log khong lam tre xung solenoid
#endif
  Serial.begin(115200);
  bootTime = millis();
  for (uint8_t i = 0; i < CHANNELS; ++i) {
    bool raw = digitalRead(SENSOR_PIN[i]) == SENSOR_ACTIVE;
    ch[i].candidate = ch[i].stable = raw;  // vat dang nam san truoc cam bien luc bat may khong bi tinh
    ch[i].changedAt = ch[i].presentSince = bootTime;
  }
  Serial.println();
  Serial.println("=== TEST DANH: vat qua cam bien -> solenoid cung kenh danh (khong can app) ===");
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
  // Chot thu hai: du code tren co loi, khong cuon nao co dien qua PULSE_MAX_MS + PULSE_GUARD_MS.
  for (uint8_t i = 0; i < CHANNELS; ++i) {
    if (ch[i].outputOn && elapsed(now, ch[i].outputSince, PULSE_MAX_MS + PULSE_GUARD_MS)) {
      for (uint8_t j = 0; j < CHANNELS; ++j) {
        setOutput(j, false, now);
        ch[j].phase = IDLE;
      }
      enabled = false;
      Serial.printf("LOI: %s co dien qua %lu ms -> da tat het va TAT danh. Go 'x' de bat lai.\n", NAME[i],
                    (unsigned long)PULSE_MAX_MS);
      break;
    }
  }
}
