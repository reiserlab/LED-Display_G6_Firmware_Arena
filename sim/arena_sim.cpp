// A simulated G6 arena controller: the firmware's own command code (src/), with
// stand-ins for the hardware. TRIAL (LAB-399), not a finished simulator.
//
// One source, two builds (sim/build.py):
//   native  a program: hex commands on stdin, replies on stdout
//   web     a WebAssembly module with the functions at the end of this file
//
// Time is virtual. It moves only when the host calls sim_step(), plus 1 us for
// each clock read, so that the firmware's wait loops end. The same input gives
// the same bytes in both builds.
//
// Not modeled: panel replies (no panel is found), analog and digital inputs,
// supply current, Qwiic, watchdog, Ethernet, and how long SPI and SD take.
#include "CommandProcessor.h"
#include "ArenaRows.h"
#include "DioPair.h"
#include "Health.h"
#include "Metronome.h"
#include "PanelReply.h"
#include "PowerInput.h"
#include "QwiicBus.h"
#include "Telemetry.h"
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
static uint64_t next_tick_us = 0;
static uint32_t ticks = 0;
static bool     metronome_on = false;
static bool     in_interrupt = false;
static std::vector<EventResponder *> spi_done;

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
  finishSpi();
  constexpr uint64_t period = 1000000u / Metronome::kHz;
  while (metronome_on && next_tick_us <= end) {
    now_us = next_tick_us;
    next_tick_us += period;
    ++ticks;
    SpiManager::metroTick();
    finishSpi();                             // a transfer takes no time
  }
  now_us = end;
  in_interrupt = false;
}

extern "C" {
uint32_t micros() { advance(1); return (uint32_t)now_us; }
uint32_t millis() { advance(1); return (uint32_t)(now_us / 1000); }
char *__brkval = nullptr;
int usb_serial_read(void *b, uint32_t n) { return (int)Serial.readBytes((char *)b, n); }
}
void delay(uint32_t ms) { advance(ms * 1000ull); }
void delayMicroseconds(uint32_t us) { advance(us); }
void delayNanoseconds(uint32_t) {}
void yield() {}

static uint64_t spi_bytes = 0;
static uint32_t spi_hash = 2166136261u;      // FNV-1a of every byte sent to the panels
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

// ---- pins, ADC, EEPROM, buses: present, and do nothing --------------------------

EEPROMClass EEPROM;
SDClass SD;
usb_serial_class Serial;
TwoWire Wire, Wire1, Wire2;
SPIClass SPI, SPI1, SPI2;
static volatile uint32_t pad_;
PinInfo digital_pin_to_info_PGM[64];
volatile uint32_t SCB_AIRCR, ARM_DWT_CYCCNT;
uint32_t F_CPU_ACTUAL = 600000000;
volatile bool g_dbg_on = false;

void pinMode(uint8_t, uint8_t) {}
void digitalWrite(uint8_t, uint8_t) {}
uint8_t digitalRead(uint8_t) { return 0; }
void digitalWriteFast(uint8_t, uint8_t) {}
uint8_t digitalReadFast(uint8_t) { return 0; }
int analogRead(uint8_t) { return 2048; }
void analogReadResolution(unsigned) {}
void analogReadAveraging(unsigned) {}
void analogWrite(uint8_t, int) {}
void analogWriteFrequency(uint8_t, float) {}
void analogWriteResolution(unsigned) {}
void attachInterrupt(uint8_t, void (*)(), int) {}
void detachInterrupt(uint8_t) {}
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
bool SDClass::exists(const char *p) { return d.count(path(p)) || f.count(path(p)); }
bool SDClass::mkdir(const char *p) { d[path(p)] = true; return true; }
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
void mark(uint8_t, uint8_t) {} void clear() {}
uint8_t isrEnter(uint8_t) { return 0; } void isrExit(uint8_t) {}
uint8_t slowOp() { return 0; } uint32_t slowUs() { return 0; }
uint8_t isrLast() { return 0; } uint32_t isrCount() { return 0; }
void watchdogKick() {} bool watchdogSetEnabled(bool) { return true; }
bool watchdogSuspend() { return true; } bool watchdogResume() { return true; } void watchdogStarve(bool) {}
uint8_t watchdogFlags() { return 0; } uint32_t watchdogCsAtBoot() { return 0; } uint32_t watchdogCsNow() { return 0; }
uint32_t watchdogTickHz() { return 128; } uint32_t watchdogTovalNow() { return 0; } uint8_t watchdogVerify() { return 0; }
uint16_t watchdogCntBeforeMax() { return 0; } uint16_t watchdogCntAfterMin() { return 0; }
uint16_t watchdogCntAfterMax() { return 0; } uint16_t watchdogCntNow() { return 0; }
}

namespace Metronome {
bool begin() { metronome_on = true; next_tick_us = now_us; return true; }
bool running() { return metronome_on; }
void pairDone() {} void busBusy(bool) {}
static bool paused_ = false;
void adcPause() { paused_ = true; } void adcResume() { paused_ = false; } bool adcPaused() { return paused_; }
bool readInputDirect(uint8_t, uint16_t &c) { c = 2048; return true; }
bool supplySampled() { return false; } void supplyHold(bool) {}
bool latestSupply(uint16_t &, uint32_t *, uint8_t *) { return false; }
Stats stats() { Stats s{}; s.ticks = ticks; return s; }
uint32_t tickCount() { return ticks; }
void clearCounters() {}
uint32_t readSamples(uint32_t &first, uint32_t, MsAvg::Sample *, uint32_t &next) { first = next = 0; return 0; }
}

namespace DioPair {
static uint8_t mode_ = 0, edges_ = 0;
bool present() { return true; } void begin() {}
const char *configure(uint8_t m, uint8_t e) { mode_ = m; edges_ = e; return nullptr; }
uint8_t mode() { return mode_; } uint8_t edges() { return edges_; } uint8_t level(uint8_t) { return 0; }
uint16_t overflowEpisodes() { return 0; }
const char *setOutput(uint8_t, bool) { return nullptr; }
PwmState pwm() { return PwmState{1000, {0, 0}, false, 0, 10, false, 0}; }
void outputsOff() {} const char *setPwm(bool, uint8_t, uint16_t, bool, uint32_t) { return nullptr; }
void setPwmTimeout(uint8_t) {} void hostActivity() {}
}

namespace QwiicBus {
static uint8_t data_[4];
void begin(uint32_t) {} bool busy() { return false; }
bool startTransfer(uint8_t, const uint8_t *, uint8_t, uint8_t) { return true; }
bool startScan(uint8_t, uint8_t, uint32_t) { return true; }
void poll() {} bool done() { return true; } uint8_t status() { return 0; }
const uint8_t *data() { return data_; } uint8_t dataLen() { return 0; } void release() {}
}

namespace PowerInput {
bool compiledIn() { return true; } bool present() { return true; }
void imonFast(bool) {} void imonFastService() {} void imonFastTake(uint32_t &n, uint32_t &s) { n = s = 0; }
float imonCountsToMa(float c) { return c; } void service() {}
const char *pdStart(uint16_t) { return nullptr; } const char *pdStop(bool) { return nullptr; }
const char *pdRequest(uint8_t, uint16_t) { return nullptr; } const char *pdHardReset() { return nullptr; }
uint8_t status(uint8_t *o) { memset(o, 0, 24); o[0] = kStatusVersion; return 24; }
uint8_t window(uint8_t *) { return 0; } uint8_t registers(uint8_t *) { return 0; } uint8_t traceDump(uint8_t *) { return 0; }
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
  if (sim_was_reset) return;
  arena->cmd.serviceDisconnects();
  arena->serial.serviceUsb();
  arena->cmd.processCommand();
  arena->cmd.serviceDisplay();
  arena->cmd.serviceAnalogIn();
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
API void sim_begin() {
  if (arena) return;
  for (auto &p : digital_pin_to_info_PGM) p.pad = &pad_;
  SD.d["/patterns"] = true;
  arena = new Controller;
  Telemetry::begin();
  ArenaRows::begin();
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

#ifndef __EMSCRIPTEN__
// Each line: hex bytes, or "step <ms>", or "spi"; "#" starts a comment.
// Arguments: pattern files for the card.
#include <fstream>
#include <iostream>
#include <iterator>
#include <sstream>
int main(int argc, char **argv) {
  for (int i = 1; i < argc; ++i) {
    std::ifstream f(argv[i], std::ios::binary);
    if (!f) { std::fprintf(stderr, "cannot read %s\n", argv[i]); return 1; }
    std::vector<uint8_t> b((std::istreambuf_iterator<char>(f)), {});
    const std::string p = argv[i];
    sim_card_file(p.substr(p.rfind('/') + 1).c_str(), b.data(), (uint32_t)b.size());
  }
  sim_begin();
  std::string line;
  while (std::getline(std::cin, line)) {
    std::istringstream is(line.substr(0, line.find('#')));
    std::string w;
    if (!(is >> w)) continue;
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
