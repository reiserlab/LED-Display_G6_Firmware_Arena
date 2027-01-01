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
// A reset (0x01, the watchdog, the setting `power-cycle`) starts the program again, and keeps
// only what a real reset keeps: keep() below lists it.
//
// Not modeled: a panel firmware update, frames stored in a panel, a trigger or gate signal
// at the panels, Qwiic devices, Ethernet, and how long SPI and SD take.
// The CPU load is what the setting says.
//
// setup() and loop() are the firmware's own (src/main.cpp). linkage.py names the few firmware
// files that are written again by hand here, and GitHub's checks say when one of them changed.
#include "CommandProcessor.h"
#include "ArenaRows.h"
#include "Crc.h"
#include "DioPair.h"
#include "Health.h"
#include "Metronome.h"
#include "PanelReply.h"
#include "PowerInput.h"
#include "QwiicBus.h"
#include <sstream>
#include "Telemetry.h"
#include "usb_c.h"
#include "world.h"
#include "kept.h"
#include <EEPROM.h>
#include <Wire.h>
#undef volatile   // the inline-assembly macros of stub/Arduino.h end here
#undef __asm__
#undef asm

#ifdef __EMSCRIPTEN__
#include <emscripten/emscripten.h>
#define API extern "C" EMSCRIPTEN_KEEPALIVE
#else
#define API extern "C"
#endif

// ---- virtual clock, metronome tick, SPI completion ----------------------------

static uint64_t now_us = 0;
static uint64_t boot_us = 0;                 // the last start of the controller: its own clock counts from here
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
static void (*wdog_isr)() = nullptr;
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
void attachInterruptVector(IRQ_NUMBER_t irq, void (*f)()) { if (irq == IRQ_GPT1) gpt_isr = f; if (irq == IRQ_RTWDOG) wdog_isr = f; }

// A conversion ends at once. An analog input with nothing connected stands at mid-scale. The supply current
// has a noise of one count: without it a mean could not be finer than a count, and an LED scan sees less.
volatile uint32_t ADC1_CFG, ADC2_CFG, ADC1_HC0, ADC2_HC0, ADC1_HS = ADC_HS_COCO0, ADC2_HS = ADC_HS_COCO0, ADC1_R0, ADC2_R0;
static float imonCounts() {                  // the scale of src/PowerInput.cpp
  static uint32_t r = 0;
  r += 2654435769u;
  return World::supplyMa() / 1000 * 0.492f / 3.3f * 4095 + (r >> 16) / 65536.f - 0.5f;
}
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

// The watchdog: a counter of 32.768 kHz / 256 that the main loop sets to 0 in each pass. On the board it ends
// 190 counts early (src/Health.h, watchdog_offset_ticks).
WatchdogCount WDOG3_CNT; WatchdogControl WDOG3_CS;
volatile uint32_t WDOG3_TOVAL = 0x400, WDOG3_WIN, CCM_CCGR5;
static uint64_t wdog_from = 0;               // the last time it was set to 0
WatchdogCount::operator uint32_t() const { return (uint32_t)((now_us - wdog_from) * 128 / 1000000); }
void WatchdogCount::operator=(uint32_t x) { if (x == 0xB480A602u) wdog_from = now_us; }   // the other value opens the registers
void WatchdogControl::operator=(uint32_t x) { v = x | WDOG_CS_RCS; wdog_from = now_us; }
static bool watchdog_held = false;           // sim_hold_watchdog()
static uint64_t wdogEnds() {
  const uint32_t end = WDOG3_TOVAL, ticks = end - std::min(end, +Health::watchdog_offset_ticks);
  return WDOG3_CS & WDOG_CS_EN && !watchdog_held ? wdog_from + ticks * 1000000ull / 128 : UINT64_MAX;
}

// A reset notes at once what stays (keep()), and the firmware stops where it is: nothing that it would have done or
// said after that happens. The host program (main(), or the page) then starts everything again from that note.
static std::string reset_note;               // not empty: a restart is due
static bool resetDue() { return !reset_note.empty(); }
static void reset(uint32_t cause);
struct ResetNow {};                          // thrown through the firmware, which catches nothing
static bool in_firmware = false;
template <class F> static void runFirmware(F f) {   // setup(), loop() and the handlers run in here
  in_firmware = true;
  try { f(); } catch (const ResetNow &) {}
  in_firmware = false;
}

static void advance(uint64_t us) {
  uint64_t end = now_us + us;
  if (in_interrupt) { return; }              // time stands still inside an interrupt
  const bool bites = !resetDue() && wdogEnds() <= end;
  if (bites) end = std::max(now_us, wdogEnds());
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
  if (bites && wdog_isr) wdog_isr();
  in_interrupt = false;
  if (bites) reset(SRC_SRSR_WDOG3_RST_B);
}

#ifdef __EMSCRIPTEN__
static uint64_t sinceRead() { return 1; }
static void keepPace() {}
#else
#include <chrono>
#include <thread>
static bool live = false;                    // --port
static uint64_t dropped_us = 0;
static int64_t real_ahead = 0;               // of the controller's clock; a restart keeps it
static int64_t steadyUs() { return std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
static uint64_t realUs() { return (uint64_t)(steadyUs() - real_ahead); }   // the computer's clock, as the controller counts
static void setRealUs(uint64_t us) { real_ahead = steadyUs() - (int64_t)us; }
static uint64_t sinceRead() {
  if (!live) return 1;
  // At most 20 us at a time: after a short hold-up of this program, the main loop and the
  // interrupts catch up together. A longer one (over 5 ms behind) is dropped: the
  // controller's clock then stood still. It must not race, or a timed trial ends early.
  const uint64_t t = realUs();
  if (t > now_us + 5000) { dropped_us += t - now_us - 5000; real_ahead += t - now_us - 5000; }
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
uint32_t micros() { advance(sinceRead()); return (uint32_t)(now_us - boot_us); }
uint32_t millis() { advance(sinceRead()); return (uint32_t)((now_us - boot_us) / 1000); }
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
volatile uint32_t SRC_SRSR = SRC_SRSR_IPP_RESET_B;   // why it started
ResetRegister SCB_AIRCR;
void ResetRegister::operator=(uint32_t x) { if (x == 0x05FA0004) reset(SRC_SRSR_LOCKUP_SYSRESETREQ); }
extern "C" const uint8_t pin_to_channel[42] = {0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 7, 8};   // D14, D15
uint32_t simCycles() { return micros() * 600u; }
uint32_t F_CPU_ACTUAL = 600000000;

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
  for (const auto &set : AC::panel_sets) if (set.cs_pin == p) { chip_select = v ? 0xFF : p; if (v) World::released(p); break; }
}
void digitalWriteFast(uint8_t p, uint8_t v) { digitalWrite(p, v); }
uint8_t digitalReadFast(uint8_t pin) {
  for (int p = 0; p < 4; ++p) if (pin == kDio[p]) return (uint8_t)arrives(p);
  if (pin == 38) return 1;                   // power good, from the eFuse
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
  if (mode == FILE_WRITE) r.p = r.b->size();   // as SdFat: writing goes on at the end
  return r;
}
File File::openNextFile(int) { return k < kids.size() ? SD.open(kids[k++].c_str()) : File(); }
File SdFs::open(const char *p, int m) { return SD.open(p, m & (O_CREAT | O_WRITE | O_RDWR) ? FILE_WRITE_BEGIN : FILE_READ); }
bool SDClass::exists(const char *p) { return !none && (d.count(path(p)) || f.count(path(p))); }
bool SDClass::mkdir(const char *p) { if (!none) d[path(p)] = true; return !none; }
bool SDClass::remove(const char *p) { return f.erase(path(p)); }
bool SDClass::rmdir(const char *p) { return d.erase(path(p)); }
bool SDClass::rename(const char *a, const char *b) {
  auto i = f.find(path(a));
  if (i == f.end() || f.count(path(b))) return false;   // as SdFat: not over a file that exists
  auto blob = i->second;
  f.erase(i);
  f[path(b)] = blob;
  return true;
}

// ---- a firmware module that is mostly hardware -----------------------------------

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

// ---- the controller: src/main.cpp ------------------------------------------------

extern SerialManager serial;
extern CommandProcessor cmdProc;
void setup();
void loop();
void (*_VectorsRam[176])();                  // no driver has an interrupt here
extern "C" void unused_interrupt_vector() {}
static bool started = false;

// Private names of the firmware that the simulator needs. This C++ detour reads them without
// a change of the firmware, and stops the build when a name changes.
template <class T, typename T::type M> struct Reach { friend typename T::type reach(T) { return M; } };
#define REACH(tag, type_, member) struct tag { typedef type_; friend type reach(tag); }; template struct Reach<tag, member>;
REACH(RequestNumber, uint8_t SerialManager::*type, &SerialManager::cmd_request_)
REACH(Source, MessageSource *CommandProcessor::*type, &CommandProcessor::current_source_)
REACH(RunBinary, void (CommandProcessor::*type)(const ParsedCommand &), &CommandProcessor::handleBinaryCommand)
REACH(RunStream, void (CommandProcessor::*type)(const ParsedCommand &), &CommandProcessor::handleStreamCommand)
REACH(RunChunk, void (CommandProcessor::*type)(const ParsedCommand &), &CommandProcessor::handleUploadChunk)
REACH(StopScan, void (CommandProcessor::*type)(const ParsedCommand &), &CommandProcessor::stopLedScanFor)
REACH(I2cPending, bool CommandProcessor::*type, &CommandProcessor::i2c_pending_)
REACH(Upload, FileUpload CommandProcessor::*type, &CommandProcessor::upload_)
REACH(Frames, FrameLink::Parser SerialManager::*type, &SerialManager::frames_)
REACH(UsbLen, size_t SerialManager::*type, &SerialManager::usb_len_)
REACH(UsbAt, size_t SerialManager::*type, &SerialManager::usb_at_)
REACH(FrameLen, size_t FrameLink::Parser::*type, &FrameLink::Parser::len_)
bool runsDuringUpload(uint8_t cmd);          // of CommandProcessor.cpp; build.py takes the `static` away

// Behind the firmware's own parser: a log of the commands it accepted (sim_log()), and a Stop
// that is refused on request (`stop-fault SKIP REFUSE`).
static bool log_on = false;
static std::deque<uint8_t> log_;             // each: request number, opcode, body length u16, body; four zeros: the
                                             // reply to the command before was dropped (no command has number 0)
static int stop_skip = 0, stop_refuse = 0;
static uint64_t paused_until = 0;            // `host-pause MS`: until then the host takes no byte
static bool hostTakes() { return now_us >= paused_until; }
static uint64_t busy_until = 0;              // `busy MS`: until then the main loop stands still
static int load_busy = -1, load_isr = 0;     // `load PERCENT [PERCENT]` in permille; -1: no load is reported
static bool settled = false;                 // the last pass found no input, no whole frame and no waiting reply
static bool refuseStop(uint8_t opcode) {
  if (opcode != AC::STOP_DISPLAY_CMD) return false;
  if (stop_skip > 0) { --stop_skip; return false; }
  if (stop_refuse == 0) return false;
  --stop_refuse;
  return true;
}
// The load of the last second as the setting says: a tenth in each section, the rest in the display.
static void publishLoad(uint32_t us, uint32_t loops) {
  Health::Load &l = Health::load;
  for (uint16_t &s : l.section_permille) s = (uint16_t)(load_busy / 10);
  l.section_permille[Health::LOAD_DISPLAY] = (uint16_t)(load_busy - load_busy / 10 * (Health::LOAD_SECTION_COUNT - 1));
  l.busy_permille = (uint16_t)load_busy; l.busy_permille_max = std::max(l.busy_permille_max, l.busy_permille);
  l.isr_permille = (uint16_t)load_isr;
  l.loops_per_s = (uint32_t)(loops * 1000000ull / us);
  l.window_ms = (uint16_t)std::min(us / 1000, 65535u);
  if (l.windows != 0xFFFF) ++l.windows;
}
// src/main.cpp calls these in each pass of its loop(): loopTick() first, then loadMark() at the end of
// each section. What is added to the firmware (log, refused Stop, `settled`) hangs on them.
namespace Health { void firmwareLoopTick(); }   // the one of src/Health.cpp (build.py)
void Health::loopTick() {
  static uint32_t loops_before = 0;
  const uint32_t began = stats.loop_win_start_us;
  firmwareLoopTick();
  if (stats.loop_win_start_us != began) {    // a second is over
    if (load_busy >= 0 && stats.loop_max_1s_us < load_max_section_ms * 1000) publishLoad(stats.loop_win_start_us - began, stats.loop_count - loops_before);
    else if (load_busy >= 0) ++load.windows_dropped;   // one section ran too long to be counted
    loops_before = stats.loop_count;
  }
  settled = Serial.rx.empty();
}
static std::vector<uint8_t> entry;           // the command of this pass, for the log
static void logEntry() { log_.insert(log_.end(), entry.begin(), entry.end()); entry.clear(); }
void Health::loadMark(uint8_t section) {
  static uint32_t run = 0, dropped = 0;
  const auto runs = [] { return serial.framesRun() + serial.refused(); };
  if (section == LOAD_INPUT) {               // after serviceUsb()
    const bool pending = cmdProc.*reach(I2cPending());   // its reply is still to come
    settled = settled && !serial.hasCommand() && serial.lastResponseStatus() == 0xFF && serial.*reach(UsbAt()) == serial.*reach(UsbLen()) && !pending;
    run = runs();
    entry.clear();
    if (!serial.hasCommand() || pending) return;
    const ParsedCommand &c = serial.command();
    if (log_on) {
      for (int b : {(int)(serial.*reach(RequestNumber())), (int)c.cmd, c.body_len & 255, c.body_len >> 8}) entry.push_back((uint8_t)b);
      entry.insert(entry.end(), c.body, c.body + c.body_len);
    }
    if (!serial.commandTooLong() && refuseStop(c.cmd)) {   // the loop then finds no command
      DioPair::hostActivity();
      serial.startCommand();
      serial.sendResponse(c.cmd, 1, "refused");
      serial.commandConsumed();
    }
  } else if (section == LOAD_COMMANDS) {     // after processCommand()
    if (runs() != run) logEntry();
  } else if (section == LOAD_BACKGROUND) {
    dropped = serial.repliesDropped();
  } else if (section == LOAD_OUTPUT) {       // after flushResponses(), one reply at a time: a dropped one is of the last command
    if (log_on && serial.repliesDropped() != dropped) log_.insert(log_.end(), 4, 0);
  }
}
static void loopOnce() {
  if (now_us >= busy_until && !resetDue()) runFirmware(loop);
}

// ---- restart -----------------------------------------------------------------------

// The end of the OCRAM. It holds the trace (Telemetry), the record of what the main loop does (Health) and the
// place of the crash record, and a reset does not clear it. After power-on it holds anything; here it is empty.
constexpr uint32_t kRam = Telemetry::kRingBase, kRamEnd = 0x20280000;
alignas(32) static uint8_t ram[kRamEnd - kRam];
uint8_t *simRam(uint32_t address) { return ram + (address - kRam); }

// All that stays over a restart; after the power was off, less.
static void keep(Kept &k) {
  uint32_t cause = SRC_SRSR;
  k.plain(cause); SRC_SRSR = cause;
  const bool power = cause & SRC_SRSR_IPP_RESET_B;
  k.plain(now_us);
  if (k.reading) boot_us = wdog_from = now_us;
  if (k.reading && cause & SRC_SRSR_WDOG3_RST_B) WDOG3_CS.v = 0x31E0;   // this block keeps its registers then (src/Health.cpp)
  World::kept(k, power);
  UsbC::kept(k, power);
  k.plain(EEPROM.m);
  k.plain(SD.none);
  k.names(SD.d, [&](bool &there) { k.plain(there); });
  k.names(SD.f, [&](std::shared_ptr<Blob> &b) { if (!b) b = std::make_shared<Blob>(); k.list(*b); });
  if (!power) { k.plain(ram); k.plain(Wire.code_hi); k.plain(Wire.code_lo); }   // Analog Out keeps its level
  // The simulator's own.
  k.plain(spi_bytes); k.plain(spi_hash);
  k.plain(load_busy); k.plain(load_isr); k.plain(stop_skip); k.plain(stop_refuse); k.plain(paused_until);
}
static void reset(uint32_t cause) {
  if (!started) return;
  if (!resetDue()) {
    SRC_SRSR = cause;
    Kept k;
    size_t card = 0;
    for (auto &x : SD.f) card += x.second ? x.second->size() : 0;
    k.bytes.reserve(card + (1 << 20));       // a card can be large: no copies while it grows
    keep(k);
    reset_note = std::move(k.bytes);
    if (in_firmware) logEntry();             // the command that did it, or was cut off
  }
  if (in_firmware) throw ResetNow();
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
    const char *e = started ? "set it before the start" : ok ? ArenaRows::store((uint8_t)n) : "one number is needed";
    err = e ? std::string("rows: ") + e : "";
  } else if (word == "card") {               // `card FILE` is read by settingsFile()
    std::string what, rest;
    err = started ? "card: set it before the start" : is >> what && what == "none" && !(is >> rest) ? "" : "card: only \"none\" here";
    if (err.empty()) SD.none = true;
  } else if (word == "stop-fault") {
    int skip = 0, refuse = 0; std::string rest;
    const bool ok = is >> skip >> refuse && skip >= 0 && refuse >= 0 && !(is >> rest);
    err = ok ? "" : "stop-fault: two numbers are needed";
    if (ok) { stop_skip = skip; stop_refuse = refuse; }
  } else if (word == "host-pause") {
    std::string rest;
    const bool ok = is >> n && n >= 0 && !(is >> rest);
    err = !started ? "host-pause: only while the controller runs" : ok ? "" : "host-pause: a number of ms is needed";
    if (err.empty()) paused_until = now_us + n * 1000ull;
  } else if (word == "power-cycle") {
    std::string rest;
    err = !started ? "power-cycle: only while the controller runs" : is >> rest ? "power-cycle: nothing may follow" : "";
    if (err.empty()) reset(SRC_SRSR_IPP_RESET_B);
  } else if (word == "power") {
    err = UsbC::set(is, started);
  } else if (word == "load") {
    float busy = -1, isr = 0; std::string rest;
    const bool ok = is >> busy && ((is >> std::ws).eof() || is >> isr) && !(is >> rest) && busy >= 0 && busy <= 100 && isr >= 0 && isr <= 100;
    err = ok ? "" : "load: the percent busy, then (if wanted) the percent in interrupts";
    if (ok) { load_busy = (int)std::lround(busy * 10); load_isr = (int)std::lround(isr * 10); }
  } else if (word == "busy") {
    std::string rest;
    const bool ok = is >> n && n >= 0 && n <= 60000 && !(is >> rest);
    err = !started ? "busy: only while the controller runs" : ok ? "" : "busy: a number of ms is needed, at most 60000";
    if (err.empty()) busy_until = now_us + n * 1000ull;
  } else {
    err = World::set(line);
    if (started && err.empty()) digitalEdges();
  }
  return err.c_str();
}
// The panels and connections as they are now, as JSON.
API const char *sim_state() { static std::string s; s = World::json(); return s.c_str(); }
static void start() {
  for (auto &p : digital_pin_to_info_PGM) p.pad = &pad_;
  started = true;
  const bool power = SRC_SRSR & SRC_SRSR_IPP_RESET_B, answers = UsbC::cable.answers;
  if (power) UsbC::cable.answers = true;     // `power no-answer`: the chip stops after the start
  runFirmware(setup);
  UsbC::cable.answers = answers;
  if (power && !UsbC::cable.speaks) UsbC::apply();   // `power no-contract`: PD is on, without a contract
}
API void sim_begin() {
  if (started) return;
  SD.d["/patterns"] = true;
  start();
}
constexpr size_t kUsbAhead = 4096;           // bytes that the USB buffers take while the firmware reads none
API uint32_t sim_room() { return (uint32_t)(kUsbAhead - std::min(kUsbAhead, Serial.rx.size())); }
API void sim_write(const uint8_t *bytes, uint32_t n) { Serial.rx.insert(Serial.rx.end(), bytes, bytes + n); }
static void runUntil(uint64_t end) { while (now_us < end && !resetDue()) { loopOnce(); if (!resetDue()) advance(50); } }
// Run the main loop for `us` of virtual time, one pass every 50 us. A reset ends it: see sim_restart_due().
API void sim_step(uint32_t us) {
  runUntil(now_us + us);
}
static uint32_t drain(std::deque<uint8_t> &q, uint8_t *out, uint32_t max) {
  const uint32_t n = std::min<uint32_t>(max, (uint32_t)q.size());
  std::copy_n(q.begin(), n, out);
  q.erase(q.begin(), q.begin() + n);
  return n;
}
API uint32_t sim_read(uint8_t *out, uint32_t max) {
  return hostTakes() ? drain(Serial.tx, out, max) : 0;
}
API uint32_t sim_pending() { return (uint32_t)Serial.tx.size(); }
API uint32_t sim_spi_kib() { return (uint32_t)(spi_bytes >> 10); }
API uint32_t sim_spi_hash() { return spi_hash; }
API uint32_t sim_millis() { return (uint32_t)(now_us / 1000); }
API double sim_us() { return (double)now_us; }
// The commands accepted since the last call, in order; the first call starts the log.
API uint32_t sim_log(uint8_t *out, uint32_t max) { log_on = true; return drain(log_, out, max); }
API uint32_t sim_busy() { return now_us < busy_until; }   // the setting `busy` holds the main loop
// 2: all input was read, no command or reply waits, and there is no unfinished frame.
// 1: the same, but the start of a frame waits for its rest. 0: busy.
API uint32_t sim_quiet() {
  if (!settled || !Serial.rx.empty() || !Serial.tx.empty()) return 0;
  return serial.*reach(Frames()).*reach(FrameLen()) == 0 ? 2 : 1;
}
// Stops that `stop-fault` still lets pass (0) or refuses (1).
API uint32_t sim_stop_left(uint32_t which) { return (uint32_t)(which ? stop_refuse : stop_skip); }
// One command past the serial line: straight to the firmware's handlers, as processCommand()
// calls them. `c` is the opcode and the arguments; `out` gets status and payload. Returns their
// length, 0 without a reply. The line, its parser and its counters are not touched.
struct Direct : MessageSource {
  alignas(4) uint8_t room[AC::constants::reply_payload_byte_count_max];
  std::vector<uint8_t> reply;
  using MessageSource::sendResponse;
  void sendResponse(uint8_t, uint8_t status, const uint8_t *p, size_t n) override { reply.assign(1, status); if (p) reply.insert(reply.end(), p, p + n); }
  uint8_t *replyPayload() override { return room; }
  uint8_t lastResponseStatus() const override { return reply.empty() ? 0xFF : reply[0]; }
};
// For a page that only looks: it puts the memory back after a query, and the query must not bring the watchdog.
API void sim_hold_watchdog() { watchdog_held = true; }
API uint32_t sim_command(const uint8_t *c, uint32_t n, uint8_t *out, uint32_t max) {
  static Direct direct;
  direct.reply.clear();
  if (resetDue() || n == 0) return 0;
  std::vector<uint8_t> b(1, (uint8_t)n);     // length, opcode, arguments
  b.insert(b.end(), c, c + n);
  const bool large = c[0] == AC::STREAM_FRAME_CMD || c[0] == AC::UPLOAD_CHUNK_CMD, brief = !large && n <= AC::constants::short_command_byte_count_max;
  const ParsedCommand cmd = {c[0], b.data() + 2, (uint16_t)(n - 1), brief ? b.data() : nullptr, (uint16_t)(brief ? n + 1 : 0)};
  runFirmware([&] {
    DioPair::hostActivity();                   // first, also for a command that is refused
    if (!large && !brief) direct.sendResponse(c[0], 1, "Command too long");
    else if ((cmdProc.*reach(Upload())).open() && !runsDuringUpload(c[0])) direct.sendResponse(c[0], AC::constants::CE_UPLOAD_OPEN, "An upload is open: commit or cancel it first");
    else if (refuseStop(c[0])) direct.sendResponse(c[0], 1, "refused");
    else {
      CommandProcessor &p = cmdProc;
      p.*reach(Source()) = &direct;
      (p.*reach(StopScan()))(cmd);
      (p.*(c[0] == AC::STREAM_FRAME_CMD ? reach(RunStream()) : large ? reach(RunChunk()) : reach(RunBinary())))(cmd);
      p.*reach(Source()) = nullptr;
    }
  });
  for (int ms = 0; ms < 2000 && direct.reply.empty() && !resetDue(); ++ms) sim_step(1000);   // a reply that comes later (Qwiic)
  const uint32_t k = std::min<uint32_t>(max, (uint32_t)direct.reply.size());
  std::copy_n(direct.reply.begin(), k, out);
  return k;
}

// Room for replies as the Teensy core reports it (usb_serial_write_buffer_free): whole
// buffers of 2048 bytes, three of them when nothing waits for the host.
static int usbRoom() { return 2048 * std::max(0, 3 - (int)((Serial.tx.size() + 2047) / 2048)); }

// ---- one line of the command-line program ----------------------------------------

// Hex bytes; false when a word is none.
static bool hexBytes(std::istringstream &is, std::vector<uint8_t> &out) {
  for (std::string w; is >> w;) {
    char *end = nullptr;
    const long v = std::strtol(w.c_str(), &end, 16);
    if (*end || v < 0 || v > 255) return false;
    out.push_back((uint8_t)v);
  }
  return true;
}
static void readInto(std::vector<uint8_t> &b) {
  if (!hostTakes()) return;
  b.insert(b.end(), Serial.tx.begin(), Serial.tx.end());
  Serial.tx.clear();
}
// The frame of a command as it goes over the wire.
static std::vector<uint8_t> wireFrame(uint8_t request, uint8_t opcode, const uint8_t *args, size_t n) {
  std::vector<uint8_t> f(FrameLink::kBodyAt + n + 2), out(2 * f.size());
  std::copy_n(args, n, f.begin() + FrameLink::kBodyAt);
  size_t at = 0;
  out.resize(FrameLink::escape(f.data(), FrameLink::seal(f.data(), request, opcode, n), at, out.data(), out.size()));
  return out;
}
// The reply, when it is the last of what the controller sent. `alone`: nothing came before it.
static bool findReply(const std::vector<uint8_t> &b, uint8_t request, uint8_t opcode, std::vector<uint8_t> &body, bool &alone) {
  static uint8_t room[AC::constants::reply_payload_byte_count_max + 2 + FrameLink::kOverhead];
  FrameLink::Parser p(room, sizeof room - FrameLink::kOverhead);
  bool found = false;
  int frames = 0;
  for (size_t at = 0; at < b.size();) {
    at += p.feed(b.data() + at, b.size() - at);
    found = p.ready() && p.request() == request && p.opcode() == opcode;
    if (found) body.assign(p.body(), p.body() + p.bodyLen());
    if (p.ready()) { ++frames; p.release(); }
  }
  alone = frames == 1 && p.counters.dropped == 0;
  return found;
}
//   0C 08 02 ...     one command: length, opcode, arguments. It goes out in a command frame, and time
//                    runs until the reply, at most 20 ms. Printed: length (low byte), status, opcode,
//                    payload; when replies to earlier input come with it, everything as it was sent
//   put F5 01 ...    these bytes as they are; time stands still, nothing is printed. A command line after it
//                    counts its own requests from 1: use other numbers here, or `step` in between
//   step MS          time runs; what the controller sent is printed as it is
//   spi | state | set SETTING
//   +                goes on with a `step` that a restart interrupted; prints nothing when there is none
// After a line that restarts the controller (0x01, `set power-cycle`, `set busy 3000` and a step), the next one comes
// when setup() is over, about 4 s later in virtual time. "#" starts a comment.
// Returns what to print, or "error: ...".
struct Steps { uint64_t due = 0; uint8_t request = 0; bool open = false; };   // due: the time that the steps have asked for
static Steps steps;
static std::vector<uint8_t> step_got;        // what came before the restart in the middle of a step
API const char *sim_line(const char *text) {
  static std::string out;
  uint64_t &due = steps.due; uint8_t &request = steps.request;
  const std::string line = std::string(text).substr(0, std::string(text).find('#'));
  std::istringstream is(line);
  std::string w;
  std::vector<uint8_t> rx;
  out.clear();
  if (!(is >> w)) return out.c_str();
  if (w == "set") { std::getline(is, w); out = sim_setting(w.c_str()); if (out.empty()) out = "ok"; return out.c_str(); }
  if (w == "state") return sim_state();
  if (w == "spi") {
    char s[80];
    std::snprintf(s, sizeof s, "spi %u KiB %08x at %u ms", (unsigned)sim_spi_kib(), (unsigned)sim_spi_hash(), (unsigned)sim_millis());
    return (out = s).c_str();
  }
  if (w == "+" && !steps.open) return (out = "").c_str();
  if (w == "+" || w == "step") {             // the steps add up: a pass of the main loop may end a little later
    if (w == "+") rx = step_got;
    uint32_t ms = 0; std::string number, rest; char *end = nullptr;
    if (is >> number) ms = (uint32_t)std::strtoul(number.c_str(), &end, 10);
    if (w == "step" && (!end || *end || number[0] == '-' || number.size() > 9 || is >> rest)) return (out = "error: step needs a number of ms: " + line).c_str();
    if (now_us > due + 1000 && w == "step") due = now_us;
    due += ms * 1000ull;
    runUntil(due);
    readInto(rx);
    steps.open = resetDue();
    if (steps.open) { step_got = rx; return out.c_str(); }
  } else {
    std::vector<uint8_t> c;
    if (w == "put") {
      if (!hexBytes(is, c)) return (out = "error: not hex bytes: " + line).c_str();
      sim_write(c.data(), (uint32_t)c.size());
      return out.c_str();
    }
    is.clear(); is.seekg(0);
    // The retired commands 85 and E0 began with their opcode: an argument must not be taken for one.
    if (!hexBytes(is, c) || c.size() < 2 || c[0] != c.size() - 1) return (out = "error: not a command (length, opcode, arguments): " + line).c_str();
    request = request % 255 + 1;
    const std::vector<uint8_t> f = wireFrame(request, c[1], c.data() + 2, c.size() - 2);
    sim_write(f.data(), (uint32_t)f.size());
    readInto(rx);
    std::vector<uint8_t> r;                  // status, payload
    bool alone = false, found = findReply(rx, request, c[1], r, alone);
    for (int ms = 0; ms < 20 && !found; ++ms) { sim_step(1000); readInto(rx); found = findReply(rx, request, c[1], r, alone); }
    if (found && alone && !r.empty()) {      // without its frame
      rx = {(uint8_t)(r.size() + 1), r[0], c[1]};
      rx.insert(rx.end(), r.begin() + 1, r.end());
    }
  }
  out = "<";
  for (uint8_t b : rx) { char s[4]; std::snprintf(s, sizeof s, " %02x", b); out += s; }
  return out.c_str();
}

// ---- a restart, as the host program sees it ----------------------------------------
// When one is due, the host program takes what the controller sent, then sim_leave(), starts this program from
// nothing (main(): by exec; a page: by the memory as it was at first), and gives the bytes to sim_resume(). setup()
// then runs at once; with a real clock the host program waits until that clock is there too (sim_us()).
static void keepHostSide(Kept &k) { k.plain(steps); k.list(step_got); k.plain(log_on); }
static std::string leaving;
API uint32_t sim_restart_due() { return resetDue(); }
API uint32_t sim_leave() {                   // returns how many bytes sim_leave_bytes() has
  Kept k;
  k.bytes = std::move(reset_note);
  keepHostSide(k);
  leaving = std::move(k.bytes);
  return (uint32_t)leaving.size();
}
API const char *sim_leave_bytes() { return leaving.data(); }
static void resume(Kept &k) {
  keep(k);
  keepHostSide(k);
  start();
}
API void sim_resume(const char *bytes, uint32_t n) { if (started) return; Kept k(bytes, n); resume(k); }
// The USB port is gone from the reset until the core of the Teensy has started (startup.c: 0.3 s).
API double sim_usb_us() { return (double)(boot_us + 300000); }
API double sim_boot_us() { return (double)boot_us; }

#ifdef __EMSCRIPTEN__
void simUsbPoll() {}
int simUsbRoom() { return usbRoom(); }
#else
#include <csignal>
#include <cstring>
#include <fcntl.h>
#include <fstream>
#include <iterator>
#include <sys/ioctl.h>
#include <sys/select.h>
#include <termios.h>
#include <unistd.h>
#ifdef __APPLE__
extern "C" int _NSGetExecutablePath(char *, uint32_t *);   // of <mach-o/dyld.h>, which g++ cannot read
#endif

// ---- the standard input, line by line ------------------------------------------------

static std::string typed;                    // read, and not used yet; a restart keeps it
static bool takeLine(std::string &line) {
  const size_t n = typed.find('\n');
  if (n == std::string::npos) return false;
  line = typed.substr(0, n);
  typed.erase(0, n + 1);
  return true;
}
static bool readTyped() {                    // false at its end
  char b[4096];
  const ssize_t n = ::read(0, b, sizeof b);
  if (n > 0) typed.append(b, (size_t)n);
  return n > 0;
}

// ---- live mode: a pseudo-terminal -----------------------------------------------

static int pty = -1, pty_host = -1;          // the host's side stays open here too: a host may come and go
static char port_folder[512], port_link[544];   // the name that the host opens: it stays the same over a restart
static uint64_t starts_until = 0;            // until then setup() runs: nothing is answered
static bool linked = false;                  // the name is there, and ours
static void removeLink() { if (linked) ::unlink(port_link); if (*port_folder) ::rmdir(port_folder); }
static void onSignal(int n) { removeLink(); ::_exit(128 + n); }

static void usbFlush() {
  uint8_t b[1024];
  while (pty >= 0 && hostTakes() && !Serial.tx.empty()) {
    const size_t n = std::min(sizeof b, Serial.tx.size());
    std::copy_n(Serial.tx.begin(), n, b);
    const ssize_t w = ::write(pty, b, n);
    if (w <= 0) return;                      // the host is not reading: try again later
    Serial.tx.erase(Serial.tx.begin(), Serial.tx.begin() + w);
  }
}
void simUsbPoll() {
  uint8_t b[kUsbAhead];
  if (!live || pty < 0 || !sim_room()) return;
  const ssize_t n = ::read(pty, b, sim_room());
  if (n > 0) Serial.rx.insert(Serial.rx.end(), b, b + n);
}
int simUsbRoom() {
  if (live) usbFlush();
  return usbRoom();
}

static bool failed(const char *what) { std::perror(what); return false; }
static bool openPort() {
  pty = posix_openpt(O_RDWR | O_NOCTTY);
  if (pty < 0 || grantpt(pty) || unlockpt(pty)) return failed("pseudo-terminal");
  const char *found = ptsname(pty);
  const std::string name = found ? found : "";
  pty_host = ::open(name.c_str(), O_RDWR | O_NOCTTY);
  termios t;
  if (name.empty() || pty_host < 0 || tcgetattr(pty_host, &t)) return failed(name.c_str());
  cfmakeraw(&t);
  if (tcsetattr(pty_host, TCSANOW, &t) || fcntl(pty, F_SETFL, O_NONBLOCK) < 0) return failed(name.c_str());
  if (!*port_folder) {
    const char *tmp = std::getenv("TMPDIR");
    std::string in = tmp && *tmp && std::strlen(tmp) < 400 ? tmp : "/tmp";
    while (in.size() > 1 && in.back() == '/') in.pop_back();
    std::snprintf(port_folder, sizeof port_folder, "%s/arena-sim-XXXXXX", in.c_str());
    if (!mkdtemp(port_folder)) return failed(port_folder);
  }
  std::snprintf(port_link, sizeof port_link, "%s/port", port_folder);
  linked = !::symlink(name.c_str(), port_link);
  return linked || failed(port_link);
}
// The USB port goes away. What the controller sent before is with the host: it gets 0.1 s to read it. Linux brings the
// bytes to the host's side a moment later: only when nothing is left there for 20 ms, all is read.
static void closePort() {
  const auto end = std::chrono::steady_clock::now() + std::chrono::milliseconds(100);
  for (int empty = 0, n = 0; empty < 20 && std::chrono::steady_clock::now() < end;) {
    usbFlush();
    if (::ioctl(pty_host, FIONREAD, &n)) break;
    empty = n > 0 || !Serial.tx.empty() ? 0 : empty + 1;
    std::this_thread::sleep_for(std::chrono::milliseconds(1));
  }
  ::unlink(port_link);
  linked = false;
  ::close(pty_host);
  ::close(pty);
  pty = pty_host = -1;
}

// Starts this program again, in the same process, with what stays.
static const char *const kBuild = __DATE__ __TIME__;
static void keepMain(Kept &k) {
  k.list(typed);
  k.plain(real_ahead); k.plain(dropped_us); k.plain(port_folder);
}
static int restart() {
  if (pty >= 0) closePort();
  sim_leave();
  Kept k;
  k.bytes = kBuild + leaving;
  keepMain(k);
  char self[4096] = "/proc/self/exe", name[] = "/tmp/arena-sim-restart-XXXXXX";
#ifdef __APPLE__
  uint32_t size = sizeof self;
  if (_NSGetExecutablePath(self, &size)) return 1;
#endif
  const int f = mkstemp(name);
  if (f < 0 || ::unlink(name)) return failed(name), 1;
  for (size_t at = 0; at < k.bytes.size();) {
    const ssize_t n = ::write(f, k.bytes.data() + at, k.bytes.size() - at);
    if (n <= 0) return failed(name), 1;
    at += (size_t)n;
  }
  ::lseek(f, 0, SEEK_SET);
  std::fflush(stdout);
  const std::string number = std::to_string(f);
  ::execl(self, self, "--resume", number.c_str(), live ? "--port" : (char *)nullptr, (char *)nullptr);
  std::fprintf(stderr, "arena-sim: cannot restart: ");
  return failed(self), 1;
}
static bool resumeFrom(int f) {
  std::string b;
  char part[65536];
  for (ssize_t n; (n = ::read(f, part, sizeof part)) > 0;) b.append(part, (size_t)n);
  ::close(f);
  const size_t at = std::strlen(kBuild);
  if (b.compare(0, at, kBuild)) { std::fprintf(stderr, "arena-sim: the program was built again while it ran, and cannot restart\n"); return false; }
  Kept k(b.data() + at, b.size() - at);
  resume(k);
  keepMain(k);
  return true;
}

// `first`: the port is given out when the controller has run for 15 s, or (`cold`) when USB appears after power-on.
static int servePort(bool first, bool cold) {
  for (int n : {SIGINT, SIGTERM, SIGHUP}) std::signal(n, onSignal);
  if (first) sim_begin();
  starts_until = now_us;
  if (first && !cold) {
    // Past the two late panel checks (serviceLateBootBlank()): each stops the main loop for
    // about a second when no panel answers.
    sim_step(15000000);
    starts_until = 0;
  }
  if (first) setRealUs(cold ? (uint64_t)sim_usb_us() : now_us);
  else if (realUs() < boot_us) setRealUs(boot_us);   // it was reset while it started
  live = true;
  // Ends when its standard input closes, so it does not outlive the program that started it.
  for (;;) {
    if (resetDue()) return restart();
    if (pty < 0 && realUs() >= sim_usb_us()) {
      if (!openPort()) return 1;
      if (first) { std::printf("%s\n", port_link); std::fflush(stdout); }
    }
    const bool starting = realUs() < starts_until;
    if (!starting) { loopOnce(); millis(); }
    usbFlush();
    simUsbPoll();
    fd_set in;
    FD_ZERO(&in); if (pty >= 0 && sim_room()) FD_SET(pty, &in); FD_SET(0, &in);
    fd_set out;                              // replies that the host has not taken yet
    FD_ZERO(&out); if (pty >= 0 && hostTakes() && !Serial.tx.empty()) FD_SET(pty, &out);
    const bool waits = Serial.rx.empty() || now_us < busy_until || serial.lastResponseStatus() != 0xFF;   // for input, or for the host to read
    timeval wait = {0, starting ? 1000 : waits && realUs() < now_us + 100 ? 50 : 0};   // us
    // The standard input takes settings while the controller runs, one a line, and "state".
    const bool ready = ::select(std::max(pty, 0) + 1, &in, &out, nullptr, &wait) > 0 && FD_ISSET(0, &in);
    const bool ended = ready && !readTyped();
    for (std::string line; !resetDue() && takeLine(line);) {
      const std::string e = line == "state" ? sim_state() : sim_setting(line.c_str());
      if (resetDue() && pty >= 0) closePort();   // `power-cycle`: the port is gone when the answer comes
      std::printf("%s\n", e.empty() ? "ok" : e.c_str());
      std::fflush(stdout);
    }
    if (ended && !resetDue()) {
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

// The lines of the standard input are for sim_line().
static int runLines(bool first) {
  const auto print = [](const std::string &out) {
    if (out.compare(0, 6, "error:") == 0) { std::fprintf(stderr, "%s\n", out.c_str()); return false; }
    if (!out.empty()) { std::printf("%s\n", out.c_str()); std::fflush(stdout); }
    return true;
  };
  if (!first && !print(sim_line("+"))) return 1;
  for (std::string line;;) {
    if (resetDue()) return restart();
    if (!takeLine(line)) {
      if (readTyped()) continue;
      if (typed.empty()) return 0;
      typed += '\n';                         // the last line has no end
      continue;
    }
    if (!print(sim_line(line.c_str()))) return 1;
  }
}

// arena-sim [--port [--cold]] [--world FILE] [--rows N] [pattern files for the card]
// Without --port, each line of the standard input is one for sim_line(). --resume is for restart() alone.
int main(int argc, char **argv) {
  bool port = false, cold = false, first = true;
  for (int i = 1; i < argc; ++i) {
    const std::string p = argv[i];
    if (p == "--port") port = true;
    else if (p == "--cold") cold = true;
    else if (p == "--resume" && i + 1 < argc) { first = false; if (!resumeFrom(std::atoi(argv[++i]))) return 1; }
    else if (p == "--world" && i + 1 < argc) { if (!settingsFile(argv[++i])) return 1; }
    else if (p == "--rows" && i + 1 < argc) { if (!setting(std::string("rows ") + argv[++i], "--rows")) return 1; }
    else if (!cardFile(p)) return 1;
  }
  if (port) {
    const int status = servePort(first, cold);
    removeLink();
    return status;
  }
  if (first) sim_begin();
  return runLines(first);
}
#endif
