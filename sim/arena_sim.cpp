// A simulated G6 arena controller: the firmware's own command code (src/), with
// stand-ins for the hardware. TRIAL (LAB-399), not a finished simulator.
//
// One source, two builds (sim/build.py):
//   native  a program: hex commands on stdin, replies on stdout; with --port, a
//           software serial port (pseudo-terminal) for Python programs
//   web     a WebAssembly module with the functions at the end of this file
//
// Time is virtual. It moves only when the host calls sim_step(), plus 1 us for
// each clock read, so that the firmware's wait loops end. The same input gives
// the same bytes in both builds. With --port it follows the computer's clock.
//
// What is connected (panels, cables, input levels, supply current, card) comes from one
// settings file: world.txt shows it, world.cpp reads it. Without one, nothing is.
//
// Not modeled: a panel firmware update, a trigger or gate signal at the panels, USB-C
// power negotiation, Qwiic devices, CPU load, watchdog, restart, Ethernet, and how long
// SPI and SD take.
#include "CommandProcessor.h"
#include "ArenaRows.h"
#include "DioPair.h"
#include "Health.h"
#include "Metronome.h"
#include "PanelReply.h"
#include "PowerInput.h"
#include "QwiicBus.h"
#include <sstream>
#include "Telemetry.h"
#include "world.h"
#include <EEPROM.h>
#include <Wire.h>
#undef volatile   // the inline-assembly macro of stub/Arduino.h ends here

#ifdef __EMSCRIPTEN__
#include <emscripten/emscripten.h>
#define API extern "C" EMSCRIPTEN_KEEPALIVE
#else
#define API extern "C"
#endif

// ---- virtual clock, metronome tick, SPI completion ----------------------------

static uint64_t now_us = 0;
static bool     in_interrupt = false;
static std::vector<EventResponder *> spi_done;
static std::vector<IntervalTimer *> timers;

bool IntervalTimer::begin(void (*f)(), double us) {
  if (std::find(timers.begin(), timers.end(), this) == timers.end()) timers.push_back(this);
  fn = f; period_us = us; next_us = now_us + us;
  return true;
}

// The PWM timer (GPT1): 24 counts per microsecond, restarts after GPT1_OCR1.
GptStatus GPT1_SR; GptCompare GPT1_OCR1;
volatile uint32_t GPT1_CR, GPT1_IR, GPT1_PR, GPT1_OCR2, GPT1_OCR3, CCM_CCGR1;
static uint64_t gpt_start_us = 0, gpt_last_us = 0;   // the count's start, the last interrupt
static void (*gpt_isr)() = nullptr;
void GptCompare::operator=(uint32_t x) { v = x; gpt_start_us = gpt_last_us = now_us; }
static uint64_t gptPeriod() { return (GPT1_OCR1.v + 1) / 24; }   // the firmware sets whole microseconds
// Time of the first interrupt after the last one: a restart, or a compare that is switched on.
static uint64_t gptNext() {
  const uint64_t period = gptPeriod(), base = gpt_start_us + (gpt_last_us - gpt_start_us) / period * period;
  uint64_t best = base + period;
  for (uint32_t c : {GPT1_IR & GPT_IR_OF2IE ? GPT1_OCR2 : 0u, GPT1_IR & GPT_IR_OF3IE ? GPT1_OCR3 : 0u}) {
    const uint64_t t = base + (c + 23) / 24;
    if (c && t > gpt_last_us) best = std::min(best, t);
  }
  return best;
}
uint32_t simGptCount() { return (uint32_t)((now_us - gpt_start_us) * 24 % (GPT1_OCR1.v + 1)); }
void attachInterruptVector(IRQ_NUMBER_t irq, void (*f)()) { if (irq == IRQ_GPT1) gpt_isr = f; }

// A conversion ends at once. An analog input with nothing connected stands at mid-scale.
volatile uint32_t ADC1_CFG, ADC2_CFG, ADC1_HC0, ADC2_HC0, ADC1_HS = ADC_HS_COCO0, ADC2_HS = ADC_HS_COCO0, ADC1_R0, ADC2_R0;
static float imonCounts() { return std::min(4095.f, World::supplyMa() / 1000 * 0.492f / 3.3f * 4095); }   // PowerInput.h
static uint32_t adc(uint32_t channel) {
  float c = 2048;
  if (channel == 15) c = imonCounts();
  else if (channel == 7 || channel == 8) {   // Analog In 1 (D14), Analog In 2 (D15)
    if (!World::analogSet(channel - 7)) return 2048;
    c = AC::constants::ai_cal_nominal_zero_counts + World::analogMv(channel - 7) / AC::constants::ai_cal_nominal_mv_per_count;
  }
  return (uint32_t)std::max(0.f, std::min(4095.f, c + 0.5f));
}
static void convert() { ADC1_R0 = adc(ADC1_HC0 & 0x1F); ADC2_R0 = adc(ADC2_HC0 & 0x1F); }
uint64_t simNowUs() { return now_us; }

static void finishSpi() {
  while (!spi_done.empty()) {
    std::vector<EventResponder *> now;
    now.swap(spi_done);
    for (EventResponder *e : now) e->triggerEvent();
  }
}

static void advance(uint64_t us) {
  const uint64_t end = now_us + us;
  if (in_interrupt) { return; }              // time stands still inside an interrupt
  in_interrupt = true;
  convert();
  finishSpi();
  for (;;) {
    // The next interrupt that is due: one of the timers, or the PWM timer.
    IntervalTimer *t = nullptr;
    for (IntervalTimer *x : timers) if (x->fn && x->next_us <= end && (!t || x->next_us < t->next_us)) t = x;
    const bool pwm_on = gpt_isr && (GPT1_CR & GPT_CR_EN);
    const uint64_t pwm_us = pwm_on ? gptNext() : 0;
    const bool pwm = pwm_on && pwm_us <= end && (!t || pwm_us <= t->next_us);
    if (pwm) {
      now_us = std::max(now_us, pwm_us);
      gpt_last_us = pwm_us;
      if ((pwm_us - gpt_start_us) % gptPeriod() == 0) GPT1_SR.v |= GPT_SR_OF1;
      gpt_isr();
    } else if (t) {
      now_us = std::max(now_us, (uint64_t)t->next_us);
      t->next_us += t->period_us;
      convert();
      t->fn();
    } else break;
    finishSpi();                             // a transfer takes no time
  }
  now_us = end;
  in_interrupt = false;
}

#ifdef __EMSCRIPTEN__
static uint64_t sinceRead() { return 1; }
static void keepPace() {}
#else
#include <chrono>
#include <thread>
static bool live = false;                    // --port
static uint64_t dropped_us = 0;
static uint64_t realUs() {                   // the computer's clock, counted from the controller's
  static const auto t0 = std::chrono::steady_clock::now();
  static const uint64_t us0 = now_us;
  return us0 + std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::steady_clock::now() - t0).count() - dropped_us;
}
static uint64_t sinceRead() {
  if (!live) return 1;
  // At most 20 us at a time: after a short hold-up of this program, the main loop and the
  // interrupts catch up together. A longer one (over 5 ms behind) is dropped: the
  // controller's clock then stood still. It must not race, or a timed trial ends early.
  const uint64_t t = realUs();
  if (t > now_us + 5000) dropped_us += t - now_us - 5000;
  return t > now_us ? std::min<uint64_t>(t - now_us, 20) : 0;
}
// After a delay of the firmware: wait until the computer's clock is there too.
static void keepPace() {
  if (!live || in_interrupt) return;
  const uint64_t t = realUs();
  if (now_us > t + 200) std::this_thread::sleep_for(std::chrono::microseconds(now_us - t));
}
#endif

extern "C" {
uint32_t micros() { advance(sinceRead()); return (uint32_t)now_us; }
uint32_t millis() { advance(sinceRead()); return (uint32_t)(now_us / 1000); }
char *__brkval = nullptr;
int usb_serial_read(void *b, uint32_t n) { return (int)Serial.readBytes((char *)b, n); }
}
void delay(uint32_t ms) { advance(ms * 1000ull); keepPace(); }
void delayMicroseconds(uint32_t us) { advance(us); keepPace(); }
void delayNanoseconds(uint32_t) {}
void yield() {}

static uint64_t spi_bytes = 0;
static uint32_t spi_hash = 2166136261u;      // FNV-1a of every byte sent to the panels
static uint8_t chip_select = 0xFF;           // the panel pair that listens
void SimSpi::transfer(const SPIClass *bus, const void *tx, void *rx, size_t n) {
  if (chip_select != 0xFF) World::transfer(bus == &SPI ? 0 : 1, chip_select, (const uint8_t *)tx, (uint8_t *)rx, n);
  else if (rx) memset(rx, 0, n);
}
void SimSpi::sent(const void *data, size_t n) {
  const uint8_t *b = (const uint8_t *)data;
  for (size_t i = 0; i < n; ++i) spi_hash = (spi_hash ^ b[i]) * 16777619u;
  spi_bytes += n;
}
// A transfer started by the main loop ends at once: the firmware then spins on a flag
// without reading the clock. One started in the tick interrupt ends after it.
void SimSpi::complete(EventResponder *e) {
  if (in_interrupt) spi_done.push_back(e); else e->triggerEvent();
}

// ---- pins, ADC, EEPROM, buses ----------------------------------------------------

EEPROMClass EEPROM;
SDClass SD;
usb_serial_class Serial;
TwoWire Wire, Wire1, Wire2;
SPIClass SPI, SPI1, SPI2;
static volatile uint32_t pad_;
PinInfo digital_pin_to_info_PGM[64];
volatile uint32_t SCB_AIRCR;
extern "C" const uint8_t pin_to_channel[42] = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 7, 8};   // D14, D15
uint32_t simCycles() { return micros() * 600u; }
uint32_t F_CPU_ACTUAL = 600000000;
volatile bool g_dbg_on = false;

// An output reads the level last written to it; a Digital IO input what arrives at its
// connector (world.cpp); every other input 0.
static uint8_t pin_level[64], pin_mode[64];
static const uint8_t kDio[4] = {AC::constants::do1_data_pin, AC::constants::do2_data_pin, AC::dio3_data_pin, AC::dio4_data_pin};
static const uint8_t kDioDir[4] = {AC::constants::do1_dir_pin, AC::constants::do2_dir_pin, AC::dio34_dir_pin, AC::dio34_dir_pin};
static struct { void (*fn)() = nullptr; int mode = 0; } edge[4];
int simDriven(int p) { return pin_mode[kDio[p]] == OUTPUT && pin_level[kDioDir[p]] ? pin_level[kDio[p]] : -1; }
static int arrives(int p) { return pin_mode[kDio[p]] == OUTPUT || pin_level[kDioDir[p]] ? pin_level[kDio[p]] : World::digitalLevel(p); }
// Runs the interrupt of each Digital IO input whose level changed.
static void digitalEdges() {
  static int last[4] = {0, 0, 0, 0};
  static bool busy = false;
  if (busy) return;
  busy = true;
  for (int p = 0; p < 4; ++p) {
    const int v = arrives(p), was = last[p];
    last[p] = v;
    if (v == was || !edge[p].fn || pin_mode[kDio[p]] == OUTPUT) continue;
    if (edge[p].mode == CHANGE || edge[p].mode == (v ? RISING : FALLING)) {
      const bool outer = in_interrupt;
      in_interrupt = true;
      edge[p].fn();
      in_interrupt = outer;
    }
  }
  busy = false;
}
void simDacSet() { digitalEdges(); }
static bool isDio(uint8_t pin) { for (int p = 0; p < 4; ++p) if (pin == kDio[p] || pin == kDioDir[p]) return true; return false; }
void pinMode(uint8_t p, uint8_t m) { if (p < 64 && pin_mode[p] != m) { pin_mode[p] = m; if (isDio(p)) digitalEdges(); } }
void digitalWrite(uint8_t p, uint8_t v) {
  if (p >= 64 || pin_level[p] == v) return;
  pin_level[p] = v;
  if (isDio(p)) { digitalEdges(); return; }
  for (const auto &set : AC::panel_sets) if (set.cs_pin == p) chip_select = v ? 0xFF : p;
}
void digitalWriteFast(uint8_t p, uint8_t v) { digitalWrite(p, v); }
uint8_t digitalReadFast(uint8_t pin) {
  for (int p = 0; p < 4; ++p) if (pin == kDio[p]) return (uint8_t)arrives(p);
  return pin < 64 && pin_mode[pin] == OUTPUT ? pin_level[pin] : 0;
}
uint8_t digitalRead(uint8_t p) { return digitalReadFast(p); }
int analogRead(uint8_t p) { return p == 14 || p == 15 ? (int)adc(p - 7) : 2048; }
float simAnalogOutMv() { return (Wire.code_hi << 8 | Wire.code_lo) * 5000.f / 4095; }
void analogReadResolution(unsigned) {}
void analogReadAveraging(unsigned) {}
void analogWrite(uint8_t, int) {}
void analogWriteFrequency(uint8_t, float) {}
void analogWriteResolution(unsigned) {}
void attachInterrupt(uint8_t pin, void (*f)(), int mode) { for (int p = 0; p < 4; ++p) if (pin == kDio[p]) { edge[p].fn = f; edge[p].mode = mode; } }
void detachInterrupt(uint8_t pin) { for (int p = 0; p < 4; ++p) if (pin == kDio[p]) edge[p].fn = nullptr; }
void arm_dcache_flush(void *, uint32_t) {}
void arm_dcache_delete(void *, uint32_t) {}
void arm_dcache_flush_delete(void *, uint32_t) {}
namespace qindesign { namespace network { EthernetClass Ethernet; } }

// ---- SD card: files in memory --------------------------------------------------

static std::string path(const char *p) {
  std::string s = p;
  if (s.empty() || s[0] != '/') s = "/" + s;
  while (s.size() > 1 && s.back() == '/') s.pop_back();
  return s;
}
File SDClass::open(const char *p, int mode) {
  const std::string s = path(p);
  File r;
  r.n = s.substr(s.rfind('/') + 1);
  if (none) return r;
  if (s == "/" || d.count(s)) {
    r.open_ = r.dir_ = true;
    const std::string pre = s == "/" ? "/" : s + "/";
    for (auto &x : f)
      if (x.first.compare(0, pre.size(), pre) == 0 && x.first.find('/', pre.size()) == std::string::npos)
        r.kids.push_back(x.first);
    return r;
  }
  auto i = f.find(s);
  if (i == f.end()) {
    if (mode == FILE_READ) return r;
    i = f.emplace(s, std::make_shared<Blob>()).first;
  }
  r.b = i->second;
  r.open_ = true;
  return r;
}
File File::openNextFile(int) { return k < kids.size() ? SD.open(kids[k++].c_str()) : File(); }
File SdFs::open(const char *p, int m) { return SD.open(p, m & (O_CREAT | O_WRITE | O_RDWR) ? FILE_WRITE : FILE_READ); }
bool SDClass::exists(const char *p) { return !none && (d.count(path(p)) || f.count(path(p))); }
bool SDClass::mkdir(const char *p) { if (!none) d[path(p)] = true; return !none; }
bool SDClass::remove(const char *p) { return f.erase(path(p)); }
bool SDClass::rmdir(const char *p) { return d.erase(path(p)); }
bool SDClass::rename(const char *a, const char *b) {
  auto i = f.find(path(a));
  if (i == f.end()) return false;
  auto blob = i->second;
  f.erase(i);
  f[path(b)] = blob;
  return true;
}

// ---- firmware modules that are mostly hardware --------------------------------

namespace Health {
Stats stats; Load load;
void mark(uint8_t, uint8_t) {} void clear() {} void wrapPitVector() {}
uint8_t isrEnter(uint8_t) { return 0; } void isrExit(uint8_t) {}
uint8_t slowOp() { return 0; } uint32_t slowUs() { return 0; }
uint8_t isrLast() { return 0; } uint32_t isrCount() { return 0; }
void watchdogKick() { DioPair::checkHostTimeout(); } bool watchdogSetEnabled(bool) { return true; }
bool watchdogSuspend() { return true; } bool watchdogResume() { return true; } void watchdogStarve(bool) {}
uint8_t watchdogFlags() { return 0; } uint32_t watchdogCsAtBoot() { return 0; } uint32_t watchdogCsNow() { return 0; }
uint32_t watchdogTickHz() { return 128; } uint32_t watchdogTovalNow() { return 0; } uint8_t watchdogVerify() { return 0; }
uint16_t watchdogCntBeforeMax() { return 0; } uint16_t watchdogCntAfterMin() { return 0; }
uint16_t watchdogCntAfterMax() { return 0; } uint16_t watchdogCntNow() { return 0; }
}

// An empty Qwiic bus: a scan finds nothing, and no address answers.
namespace QwiicBus {
static bool busy_ = false; static uint8_t status_ = 0, data_[1];
void begin(uint32_t) {} bool busy() { return busy_; }
bool startTransfer(uint8_t addr, const uint8_t *, uint8_t wlen, uint8_t rlen) {
  if (busy_ || addr > 0x7F || wlen > kWriteMax || rlen > kReadMax) return false;
  status_ = kNack;
  return busy_ = true;
}
bool startScan(uint8_t lo, uint8_t hi, uint32_t) {
  if (busy_ || lo > hi || hi > 0x7F || hi - lo + 1 > kReadMax) return false;
  status_ = kOk;
  return busy_ = true;
}
void poll() {} bool done() { return busy_; } uint8_t status() { return status_; }
const uint8_t *data() { return data_; } uint8_t dataLen() { return 0; } void release() { busy_ = false; }
}

// The current monitor reads the supply current of world.cpp. The USB-C power controller
// answers as in a 5 V, 5 A contract; its commands do nothing.
namespace PowerInput {
static float slow_ma_ = -1; static uint64_t slow_us_ = 0;
bool compiledIn() { return true; } bool present() { return true; }
float imonCountsToMa(float c) { return c * 3.3f / 4095 / 0.492f * 1000; }
// The readings since the last call: one every `period` us while it is on.
struct Readings {
  bool on = false; uint64_t last = 0; uint32_t n = 0; double sum = 0; uint16_t low = 0xFFFF, high = 0;
  void start() { on = true; last = now_us; n = 0; sum = 0; low = 0xFFFF; high = 0; }
  void take(uint32_t period) {
    const uint32_t k = on ? (uint32_t)((now_us - last) / period) : 0;
    if (!k) return;
    const uint16_t c = (uint16_t)(imonCounts() + 0.5f);
    last += (uint64_t)k * period; n += k; sum += (double)k * imonCounts();   // the mean is finer than a count
    low = std::min(low, c); high = std::max(high, c);
  }
};
static Readings fast_, window_;
static uint64_t window_us_ = 0;                        // the last window() call
void imonFast(bool on) { fast_.start(); fast_.on = on; }
void imonFastService() { fast_.take(40); }             // about 25 kHz
void imonFastTake(uint32_t &n, uint32_t &sum) { fast_.take(40); n = fast_.n; sum = (uint32_t)(fast_.sum + 0.5); fast_.n = 0; fast_.sum = 0; }
uint8_t window(uint8_t *o) {                           // 1 kHz for 2 s after a call
  window_.take(1000);
  if (!window_.on) window_.start();
  const uint32_t n = window_.n, sum = (uint32_t)(window_.sum + 0.5);
  const uint16_t low = n ? window_.low : 0, high = window_.high;
  memcpy(o, &n, 4); memcpy(o + 4, &sum, 4); memcpy(o + 8, &low, 2); memcpy(o + 10, &high, 2);
  window_.n = 0; window_.sum = 0; window_.low = 0xFFFF; window_.high = 0;
  window_us_ = now_us;
  return 12;
}
void service() {                                       // a reading every 100 ms, filtered 1/4
  window_.take(1000);
  if (now_us - window_us_ >= 2000000) window_.on = false;
  if (slow_ma_ >= 0 && now_us - slow_us_ < 100000) return;
  slow_us_ = now_us;
  slow_ma_ = slow_ma_ < 0 ? World::supplyMa() : slow_ma_ + (World::supplyMa() - slow_ma_) / 4;
}
const char *pdStart(uint16_t) { return nullptr; } const char *pdStop(bool) { return nullptr; }
const char *pdRequest(uint8_t, uint16_t) { return nullptr; } const char *pdHardReset() { return nullptr; }
uint8_t status(uint8_t *o) {
  memset(o, 0, 28);
  if (slow_ma_ < 0) service();
  const float ma = std::min(slow_ma_, 6000.f);         // the range of the current monitor
  auto u16 = [o](int at, uint32_t v) { o[at] = (uint8_t)v; o[at + 1] = (uint8_t)(v >> 8); };
  o[0] = kStatusVersion; o[1] = kFlagChip | kFlagPg | kFlagImon | kFlagVbusOk | kFlagContract | kFlagPdOn | kFlagCaps;
  o[2] = kPdContract; o[3] = 1; o[4] = 3; o[5] = 0x91;
  u16(6, (uint32_t)(ma / 1000 * 0.492f / 3.3f * 4095 * 16)); u16(8, (uint32_t)(ma + 0.5f));
  u16(10, 5000); u16(12, 5000); o[14] = o[15] = 1; o[16] = 12; o[23] = 0x61;
  const uint32_t offer = 0x000191F4; memcpy(o + 24, &offer, 4);   // 5 V, 5 A
  return 28;
}
uint8_t registers(uint8_t *) { return 0; } uint8_t traceDump(uint8_t *) { return 0; }
}

// ---- the controller, started and looped as in src/main.cpp ----------------------

struct Controller {
  NetworkManager net; SerialManager serial; SpiManager spi; SdManager sd;
  CommandProcessor cmd{net, serial, spi, sd};
};
static Controller *arena = nullptr;
// Set by the reset command (0x01). A restart is not modeled: the controller stays silent from then on.
bool sim_was_reset = false;

static void loopOnce() {
  if (sim_was_reset) { Serial.available(); Serial.rx.clear(); return; }   // what the host sends is lost
  static uint32_t last_us = micros(), win_us = last_us, win_max = 0;   // as Health::loopTick()
  const uint32_t t = micros(), gap = t - last_us;
  last_us = t;
  ++Health::stats.loop_count;
  Health::stats.loop_max_us = std::max(Health::stats.loop_max_us, gap);
  win_max = std::max(win_max, gap);
  Health::watchdogKick();
  if (t - win_us >= 1000000u) { Health::stats.loop_max_1s_us = win_max; win_max = 0; win_us = t; }
  arena->cmd.serviceDisconnects();
  arena->serial.serviceUsb();
  arena->cmd.processCommand();
  arena->cmd.serviceDisplay();
  PowerInput::service();
  arena->cmd.serviceAnalogIn();
  DioPair::service();
  PanelReply::service();
  Telemetry::service();
  arena->cmd.serviceDownload();
  arena->cmd.serviceUpload();
  arena->cmd.serviceArchive();
  arena->cmd.serviceI2c();
  arena->cmd.serviceLateBootBlank();
  arena->cmd.serviceLedScan();
  arena->cmd.serviceInventory();
  arena->cmd.serviceIdentity();
  arena->serial.flushResponses();
}

// Put a pattern on the card. Before sim_begin().
API void sim_card_file(const char *name, const uint8_t *bytes, uint32_t n) {
  SD.d["/patterns"] = true;
  SD.f["/patterns/" + std::string(name)] = std::make_shared<Blob>(bytes, bytes + n);
}
void simCardWrite(const char *name, const std::string &b) {
  const std::string s = path(name);
  SD.d[s.substr(0, s.rfind('/'))] = true;
  SD.f[s] = std::make_shared<Blob>(b.begin(), b.end());
}
// One line of a settings file (world.txt). Returns "" or what is wrong. `rows` and the
// files of the card belong before sim_begin(); the rest also works later.
API const char *sim_setting(const char *line) {
  static std::string err;
  std::istringstream is(std::string(line).substr(0, std::string(line).find('#')));
  std::string word; int n = 0;
  is >> word;
  if (word == "rows") {
    std::string rest;
    const bool ok = is >> n && n > 0 && n < 256 && !(is >> rest);
    const char *e = arena ? "set it before the start" : ok ? ArenaRows::store((uint8_t)n) : "one number is needed";
    err = e ? std::string("rows: ") + e : "";
  } else if (word == "card") {               // `card FILE` is read by settingsFile()
    std::string what, rest;
    err = arena ? "card: set it before the start" : is >> what && what == "none" && !(is >> rest) ? "" : "card: only \"none\" here";
    if (err.empty()) SD.none = true;
  } else {
    err = World::set(line);
    if (arena && err.empty()) digitalEdges();
  }
  return err.c_str();
}
// The panels and connections as they are now, as JSON.
API const char *sim_state() { static std::string s; s = World::json(); return s.c_str(); }
API void sim_begin() {
  if (arena) return;
  for (auto &p : digital_pin_to_info_PGM) p.pad = &pad_;
  SD.d["/patterns"] = true;
  arena = new Controller;
  Health::stats.reset_cause = 1;             // power-on
  Telemetry::begin();
  ArenaRows::begin();
  arena->cmd.initAnalogOut();
  arena->serial.begin();
  arena->cmd.begin();
  arena->spi.begin();
  Metronome::begin();
  arena->sd.begin();
  arena->cmd.blankPanelsAtBoot();
  delay(400);                                // the watchdog measurement
  arena->cmd.blankPanelsAtBoot();
}
API void sim_write(const uint8_t *bytes, uint32_t n) { Serial.rx.insert(Serial.rx.end(), bytes, bytes + n); }
// Run the main loop for `us` of virtual time, one pass every 50 us.
API void sim_step(uint32_t us) {
  const uint64_t end = now_us + us;
  while (now_us < end) { loopOnce(); advance(50); }
}
API uint32_t sim_read(uint8_t *out, uint32_t max) {
  uint32_t n = 0;
  while (n < max && !Serial.tx.empty()) { out[n++] = Serial.tx.front(); Serial.tx.pop_front(); }
  return n;
}
API uint32_t sim_pending() { return (uint32_t)Serial.tx.size(); }
API uint32_t sim_spi_kib() { return (uint32_t)(spi_bytes >> 10); }
API uint32_t sim_spi_hash() { return spi_hash; }
API uint32_t sim_millis() { return (uint32_t)(now_us / 1000); }
API double sim_us() { return (double)now_us; }

#ifdef __EMSCRIPTEN__
void simUsbPoll() {}
int simUsbRoom() { return 4096; }
#else
#include <fcntl.h>
#include <fstream>
#include <iostream>
#include <iterator>
#include <sys/select.h>
#include <termios.h>
#include <unistd.h>

// ---- live mode: a pseudo-terminal -----------------------------------------------

static int pty = -1;
static void usbFlush() {
  uint8_t b[1024];
  while (!Serial.tx.empty()) {
    const size_t n = std::min(sizeof b, Serial.tx.size());
    std::copy_n(Serial.tx.begin(), n, b);
    const ssize_t w = ::write(pty, b, n);
    if (w <= 0) return;                      // the host is not reading: try again later
    Serial.tx.erase(Serial.tx.begin(), Serial.tx.begin() + w);
  }
}
void simUsbPoll() {
  if (!live) return;
  uint8_t b[4096];
  const ssize_t n = ::read(pty, b, sizeof b);
  if (n > 0) Serial.rx.insert(Serial.rx.end(), b, b + n);
}
int simUsbRoom() {
  if (!live) return 4096;
  usbFlush();
  return Serial.tx.size() < 4096 ? (int)(4096 - Serial.tx.size()) : 0;
}

static int servePort() {
  pty = posix_openpt(O_RDWR | O_NOCTTY);
  if (pty < 0 || grantpt(pty) || unlockpt(pty)) { std::perror("pseudo-terminal"); return 1; }
  const char *found = ptsname(pty);
  const std::string name = found ? found : "";
  const int keep = ::open(name.c_str(), O_RDWR | O_NOCTTY);   // stays open: a host may come and go
  termios t;
  if (name.empty() || keep < 0 || tcgetattr(keep, &t)) { std::perror(name.c_str()); return 1; }
  cfmakeraw(&t);
  if (tcsetattr(keep, TCSANOW, &t) || fcntl(pty, F_SETFL, O_NONBLOCK) < 0) { std::perror(name.c_str()); return 1; }
  sim_begin();
  // Past the two late panel checks (serviceLateBootBlank()): each stops the main loop for
  // about a second when no panel answers.
  sim_step(15000000);
  live = true;
  std::printf("%s\n", name.c_str());
  std::fflush(stdout);
  // Ends when its standard input closes, so it does not outlive the program that started it.
  for (;;) {
    loopOnce();
    millis();
    usbFlush();
    fd_set in;
    FD_ZERO(&in); FD_SET(pty, &in); FD_SET(0, &in);
    fd_set out;                              // replies that the host has not taken yet
    FD_ZERO(&out); if (!Serial.tx.empty()) FD_SET(pty, &out);
    timeval wait = {0, Serial.rx.empty() && realUs() < now_us + 100 ? 50 : 0};   // us
    // The standard input takes settings while the controller runs, one a line, and "state".
    static std::string line;
    char c = 0;
    const bool ready = ::select(pty + 1, &in, &out, nullptr, &wait) > 0 && FD_ISSET(0, &in);
    const bool ended = ready && ::read(0, &c, 1) <= 0;
    if (ready && !ended && c != '\n') line += c;
    else if (ready && !ended) {
      const std::string e = line == "state" ? sim_state() : sim_setting(line.c_str());
      std::printf("%s\n", e.empty() ? "ok" : e.c_str());
      std::fflush(stdout);
      line.clear();
    }
    if (ended) {
      if (dropped_us > 100000) std::fprintf(stderr, "arena-sim: held up by the computer, its clock stood still for %u ms in all\n", (unsigned)(dropped_us / 1000));
      return 0;
    }
  }
}

static bool cardFile(const std::string &p) {
  std::ifstream f(p, std::ios::binary);
  if (!f) { std::fprintf(stderr, "cannot read %s\n", p.c_str()); return false; }
  std::vector<uint8_t> b((std::istreambuf_iterator<char>(f)), {});
  sim_card_file(p.substr(p.rfind('/') + 1).c_str(), b.data(), (uint32_t)b.size());
  return true;
}
static bool setting(const std::string &line, const std::string &from) {
  const char *e = sim_setting(line.c_str());
  if (*e) std::fprintf(stderr, "%s: %s\n", from.c_str(), e);
  return !*e;
}
// A settings file. `card FILE` puts a pattern on the card; the path is relative to this file.
static bool settingsFile(const std::string &p) {
  std::ifstream f(p);
  if (!f) { std::fprintf(stderr, "cannot read %s\n", p.c_str()); return false; }
  const std::string dir = p.find('/') == std::string::npos ? "" : p.substr(0, p.rfind('/') + 1);
  for (std::string line; std::getline(f, line);) {
    std::istringstream is(line.substr(0, line.find('#')));
    std::string word, file;
    if (is >> word && word == "card" && is >> file && file != "none") { if (!cardFile(file[0] == '/' ? file : dir + file)) return false; }
    else if (!setting(line, p)) return false;
  }
  return true;
}

// arena-sim [--port] [--world FILE] [--rows N] [pattern files for the card]
// Without --port, each line of the standard input: hex bytes, or "step <ms>", "spi",
// "state", or "set <setting>"; "#" starts a comment.
int main(int argc, char **argv) {
  bool port = false;
  for (int i = 1; i < argc; ++i) {
    const std::string p = argv[i];
    if (p == "--port") port = true;
    else if (p == "--world" && i + 1 < argc) { if (!settingsFile(argv[++i])) return 1; }
    else if (p == "--rows" && i + 1 < argc) { if (!setting(std::string("rows ") + argv[++i], "--rows")) return 1; }
    else if (!cardFile(p)) return 1;
  }
  if (port) return servePort();
  sim_begin();
  std::string line;
  while (std::getline(std::cin, line)) {
    std::istringstream is(line.substr(0, line.find('#')));
    std::string w;
    if (!(is >> w)) continue;
    if (w == "set") { std::getline(is, w); const char *e = sim_setting(w.c_str()); std::printf("%s\n", *e ? e : "ok"); std::fflush(stdout); continue; }
    if (w == "state") { std::printf("%s\n", sim_state()); std::fflush(stdout); continue; }
    if (w == "step") { uint32_t ms = 0; is >> ms; sim_step(ms * 1000); }
    else if (w == "spi") { std::printf("spi %u KiB %08x at %u ms\n", sim_spi_kib(), sim_spi_hash(), sim_millis()); continue; }
    else {
      std::vector<uint8_t> tx;
      do tx.push_back((uint8_t)std::stoi(w, nullptr, 16)); while (is >> w);
      sim_write(tx.data(), (uint32_t)tx.size());
      for (int ms = 0; ms < 20 && Serial.tx.empty(); ++ms) sim_step(1000);   // until the reply, at most 20 ms
    }
    uint8_t buf[4096];
    uint32_t n;
    std::printf("<");
    while ((n = sim_read(buf, sizeof buf)) > 0) for (uint32_t i = 0; i < n; ++i) std::printf(" %02x", buf[i]);
    std::printf("\n");
    std::fflush(stdout);
  }
}
#endif
