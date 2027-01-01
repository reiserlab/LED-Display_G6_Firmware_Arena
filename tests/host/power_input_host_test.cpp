// Host build of the USB-C power input: src/PowerInput.cpp itself, compiled on the host with a
// fake clock, a fake I2C bus with a fake FUSB302 on it, and a fake USB-C source behind that.
// Driven by tests/test_power_input_host.py, one scenario per run (the module keeps its state
// in file-level variables, so every scenario needs a fresh process). A scenario prints "ok";
// a failed check prints its line and makes the exit status 1.
//
// What it is for: the order of things at start-up. A source offers its capabilities only for
// the first seconds after it turns the power on; this sink never sends a hard reset, so an
// offer it misses does not come back.
//
// What it does not show: how a real supply behaves. The source here follows the PD
// specification as this file's author read it (capabilities every 150 ms while nobody
// acknowledges them, a hard reset when a Request does not come within 30 ms, and after the
// offering time no answer to anything but a hard reset: its receiver still acknowledges). The
// bench decides whether a given supply does the same.
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <functional>
#include <string>
#include <vector>

#include "Arduino.h"
#include "Wire.h"

// ---- the fake clock: it moves in the waits and in every I2C transfer ----
static uint64_t now_us = 0;
static void advance(uint32_t us);
uint32_t millis() { return (uint32_t)(now_us / 1000); }
uint32_t micros() { return (uint32_t)now_us; }
void delayMicroseconds(uint32_t us) { advance(us); }
void delay(uint32_t ms) { advance(ms * 1000); }

// ---- pins and the second converter (IMON) ----
#define INPUT 0
#define INPUT_DISABLE 5
inline void pinMode(uint8_t, uint8_t) {}
inline bool digitalReadFast(uint8_t) { return true; }   // eFuse power-good
struct CountedReg {   // counts the conversions the firmware starts: none, the metronome owns the converter
  uint32_t v = 0;
  int writes = 0;
  CountedReg &operator=(uint32_t x) { v = x; ++writes; return *this; }
};
static CountedReg ADC2_HC0;
static int supply_reads = 0;   // supply current taken from the metronome
#define ADC_HS_COCO0 1u
static uint32_t ADC2_HS = ADC_HS_COCO0;   // a conversion is always finished
static uint32_t ADC2_R0 = 600;

static int failures = 0;
#define CHECK(cond) do { if (!(cond)) { std::printf("FAILED line %d: %s\n", __LINE__, #cond); ++failures; } } while (0)

// ---- timed events (the source's side) ----
struct Event { uint64_t due; std::function<void()> run; };
static std::vector<Event> events;
static void at(uint64_t due_us, std::function<void()> f) { events.push_back({due_us, std::move(f)}); }
static void advance(uint32_t us) {
  const uint64_t target = now_us + us;
  for (;;) {
    size_t best = events.size();
    for (size_t i = 0; i < events.size(); ++i)
      if (events[i].due <= target && (best == events.size() || events[i].due < events[best].due)) best = i;
    if (best == events.size()) break;
    Event e = events[best];
    events.erase(events.begin() + (long)best);
    if (e.due > now_us) now_us = e.due;
    e.run();
  }
  now_us = target;
}

// ---- the fake FUSB302 (registers and tokens as in the datasheet) ----
struct Source;
static Source *source = nullptr;
static bool sourceTakes(uint16_t hdr, const uint32_t *objs);   // a message of the sink; true = acknowledged
static void sourceHardReset();

struct Chip {
  uint8_t reg[0x44] = {};
  std::deque<uint8_t> rx;
  std::vector<uint8_t> tx;
  uint8_t source_cc = 2;      // the CC line the source's pull-up is on (0 = no source)
  int tx_fifo_writes = 0;
  int enables = 0;            // writes that turn the automatic GoodCRC or a transmitter on
  std::vector<uint8_t> sent;  // types of the messages that went out, in order (0x80 = with objects)

  Chip() {
    reg[0x01] = 0x91;   // DEVICE_ID
    reg[0x02] = 0x03;   // SWITCHES0: Rd on both lines
    reg[0x03] = 0x20;   // SWITCHES1
    reg[0x06] = 0x24;   // CONTROL0
    reg[0x0B] = 0x01;   // POWER
  }
  bool receiverOn() const {
    const uint8_t meas = source_cc == 1 ? 0x04 : 0x08;
    return source_cc && (reg[0x03] & 0x04) && (reg[0x02] & meas) && (reg[0x0B] & 0x07) == 0x07;
  }
  // A message from the source. True = acknowledged by the automatic GoodCRC.
  bool deliver(uint16_t hdr, const uint32_t *objs) {
    if (!receiverOn()) return false;
    push(hdr, objs);
    reg[0x3F] |= 0x01;   // I_GCRCSENT
    return true;
  }
  void push(uint16_t hdr, const uint32_t *objs) {
    rx.push_back(0xE0);   // SOP
    rx.push_back((uint8_t)hdr);
    rx.push_back((uint8_t)(hdr >> 8));
    const uint8_t n = (hdr >> 12) & 7;
    for (uint8_t i = 0; i < n; ++i)
      for (uint8_t j = 0; j < 4; ++j) rx.push_back((uint8_t)(objs[i] >> (8 * j)));
    for (uint8_t j = 0; j < 4; ++j) rx.push_back(0xCC);   // CRC, not checked by the firmware
  }
  uint8_t read(uint8_t r) {
    if (r == 0x43) {
      if (rx.empty()) return 0;
      uint8_t b = rx.front();
      rx.pop_front();
      return b;
    }
    if (r == 0x40) {   // STATUS0: VBUSOK, and the level of the measured line
      uint8_t lvl = 0;
      if (source_cc == 1 && (reg[0x02] & 0x04)) lvl = 3;
      if (source_cc == 2 && (reg[0x02] & 0x08)) lvl = 3;
      return (uint8_t)(0x80 | lvl);
    }
    if (r == 0x41) return rx.empty() ? 0x20 : 0x00;   // STATUS1: RX_EMPTY
    if (r == 0x3E || r == 0x3F || r == 0x42) {         // interrupt registers clear when read
      uint8_t v = reg[r];
      reg[r] = 0;
      return v;
    }
    return r < sizeof(reg) ? reg[r] : 0;
  }
  void write(uint8_t r, uint8_t v) {
    enables += r == 0x03 && (v & 0x07);
    if (r == 0x43) {
      tx.push_back(v);
      // SOP1 SOP1 SOP1 SOP2 PACKSYM|n, n bytes, JAM_CRC EOP TXOFF TXON: the last token, by the
      // length in PACKSYM (a payload byte may have the value of TXON).
      if (tx.size() >= 5 && tx.size() == (size_t)(5 + (tx[4] & 0x1F) + 4)) transmit();
      return;
    }
    if (r == 0x0C) {               // RESET
      if (v & 0x02) { rx.clear(); tx.clear(); reg[0x3E] = reg[0x3F] = reg[0x42] = 0; }
      return;
    }
    if (r == 0x06 && (v & 0x40)) { tx.clear(); v &= (uint8_t)~0x40; }   // TX_FLUSH
    if (r == 0x07 && (v & 0x04)) { rx.clear(); v &= (uint8_t)~0x04; }   // RX_FLUSH
    if (r == 0x09 && (v & 0x40)) {                                       // SEND_HARD_RESET
      v &= (uint8_t)~0x40;
      reg[0x3E] |= 0x08;   // I_HARDSENT
      sourceHardReset();
    }
    if (r < sizeof(reg)) reg[r] = v;
  }
  void transmit() {
    // SOP1 SOP1 SOP1 SOP2 PACKSYM|n, n bytes, JAM_CRC EOP TXOFF TXON
    std::vector<uint8_t> t;
    t.swap(tx);
    const bool framed = t.size() >= 11 && t[0] == 0x12 && t[1] == 0x12 && t[2] == 0x12 && t[3] == 0x13 &&
                        (t[4] & 0xE0) == 0x80 && (t[4] & 0x1F) >= 2 &&
                        t[t.size() - 4] == 0xFF && t[t.size() - 3] == 0x14 && t[t.size() - 2] == 0xFE && t.back() == 0xA1;
    CHECK(framed);
    if (!framed) return;
    const uint8_t len = t[4] & 0x1F;
    const uint16_t hdr = (uint16_t)(t[5] | (t[6] << 8));
    uint32_t objs[7] = {};
    const uint8_t n = (hdr >> 12) & 7;
    CHECK(len == 2 + 4 * n);
    if (len != 2 + 4 * n) return;
    sent.push_back((uint8_t)((hdr & 0x1F) | (n ? 0x80 : 0)));
    // The transmitter must be on the source's line, with the oscillator on: otherwise nothing
    // reaches the source and the chip reports the retries as failed.
    const bool on_line = source_cc == 0 || ((reg[0x03] & (source_cc == 1 ? 0x01 : 0x02)) && reg[0x0B] == 0x0F);
    CHECK(on_line);
    if (!on_line || source_cc == 0) { reg[0x3E] |= 0x10; return; }   // nobody there: no acknowledge
    for (uint8_t i = 0; i < n && i < 7; ++i)
      for (uint8_t j = 0; j < 4; ++j) objs[i] |= (uint32_t)t[7 + 4 * i + j] << (8 * j);
    if (sourceTakes(hdr, objs)) {
      reg[0x3E] |= 0x04;   // I_TXSENT
      const uint16_t good = (uint16_t)(0x0001 | 0x0100 | 0x0080 | (hdr & 0x0E00));   // GoodCRC with the same MessageID
      push(good, nullptr);
    } else {
      reg[0x3E] |= 0x10;   // I_RETRYFAIL
    }
  }
};
static Chip chip;

// ---- the fake I2C bus: 25 us for every byte ----
HostWire Wire;
static uint8_t wire_addr = 0, wire_ptr = 0;
static std::vector<uint8_t> wire_out;
static std::deque<uint8_t> wire_in;
static std::function<bool(uint8_t reg, bool write)> bus_fault;   // true = this transfer is not acknowledged
static int faults = 0;
void HostWire::beginTransmission(uint8_t addr) { wire_addr = addr; wire_out.clear(); }
size_t HostWire::write(uint8_t b) { wire_out.push_back(b); return 1; }
size_t HostWire::write(const uint8_t *buf, size_t len) { wire_out.insert(wire_out.end(), buf, buf + len); return len; }
uint8_t HostWire::endTransmission(bool) {
  advance((uint32_t)(25 * (1 + wire_out.size())));
  if (wire_addr != 0x22 || wire_out.empty()) return 2;
  if (bus_fault && bus_fault(wire_out[0], wire_out.size() > 1)) { ++faults; return 3; }
  wire_ptr = wire_out[0];
  if (wire_ptr == 0x43 && wire_out.size() > 1) ++chip.tx_fifo_writes;
  for (size_t i = 1; i < wire_out.size(); ++i) {
    chip.write(wire_ptr, wire_out[i]);
    if (wire_ptr != 0x43) ++wire_ptr;
  }
  return 0;
}
uint8_t HostWire::requestFrom(uint8_t addr, uint8_t n) {
  advance((uint32_t)(25 * (1 + n)));
  wire_in.clear();
  if (addr != 0x22) return 0;
  for (uint8_t i = 0; i < n; ++i) {
    wire_in.push_back(chip.read(wire_ptr));
    if (wire_ptr != 0x43) ++wire_ptr;
  }
  return n;
}
int HostWire::read() {
  if (wire_in.empty()) return -1;
  int b = wire_in.front();
  wire_in.pop_front();
  return b;
}
int HostWire::available() { return (int)wire_in.size(); }

// ---- the fake source ----
// PD message types the test uses.
enum : uint8_t { kAccept = 3, kPsRdy = 6, kGetSourceCap = 7, kGetSinkCap = 8, kSoftReset = 13 };
enum : uint8_t { kSourceCap = 1, kRequest = 2, kSinkCap = 4 };

struct Source {
  enum State { kOffering, kWaitRequest, kReady, kStopped } state = kOffering;
  uint64_t offer_end_us = 3000000;        // after this, with nobody answering: no PD on this port
  bool answers_get_source_cap = true;     // false: acknowledged, not answered (bench 2026-12-15, charger in a session)
  uint8_t id = 0;
  int offers_sent = 0, offers_acked = 0, hard_resets = 0, hard_resets_from_sink = 0;
  uint32_t request = 0;
  uint64_t request_us = 0, get_sink_cap_us = 0, sink_cap_us = 0;
  uint32_t sink_cap = 0;
  // 5 V 5 A, 9 V 3 A, 12 V 2.25 A, 15 V 1.8 A: what both 27 W supplies offered on 2026-12-15.
  uint32_t pdo[4] = {(100u << 10) | 500, (180u << 10) | 300, (240u << 10) | 225, (300u << 10) | 180};

  uint16_t header(uint8_t type, uint8_t n) const {
    return (uint16_t)(type | 0x0080 /* revision 3.0 */ | 0x0100 /* source */ | 0x0020 /* DFP */ |
                      ((uint16_t)id << 9) | ((uint16_t)n << 12));
  }
  bool send(uint8_t type, uint8_t n, const uint32_t *objs) {
    bool acked = chip.deliver(header(type, n), objs);
    if (acked) id = (uint8_t)((id + 1) & 7);
    return acked;
  }
  void offer() {
    if (state == kStopped) return;
    ++offers_sent;
    if (send(kSourceCap, 4, pdo)) {
      ++offers_acked;
      state = kWaitRequest;
      const int serial = offers_acked;
      at(now_us + 30000, [this, serial] {   // SenderResponseTimer
        if (state == kWaitRequest && offers_acked == serial) { ++hard_resets; state = kOffering; }
      });
    } else if (state == kOffering) {
      if (now_us + 150000 > offer_end_us) state = kStopped;
      else at(now_us + 150000, [this] { if (state == kOffering) offer(); });
    }
  }
  bool takes(uint16_t hdr, const uint32_t *objs) {
    // Stopped: the receiver still sends its GoodCRC, the port answers nothing. (Bench record of
    // 2026-12-31 11:41, Raspberry Pi 27 W supply: no message received and no failed send.)
    if (state == kStopped) return true;
    const uint8_t type = hdr & 0x1F, n = (hdr >> 12) & 7;
    if (n == 1 && type == kRequest) {
      request = objs[0];
      request_us = now_us;
      state = kReady;
      at(now_us + 3000, [this] { send(kAccept, 0, nullptr); });
      at(now_us + 30000, [this] { send(kPsRdy, 0, nullptr); });
    } else if (n == 1 && type == kSinkCap) {
      sink_cap = objs[0];
      sink_cap_us = now_us;
    } else if (n == 0 && type == kGetSourceCap) {
      if (answers_get_source_cap || state != kReady) at(now_us + 3000, [this] { offer(); });
    } else if (n == 0 && type == kSoftReset) {
      id = 0;
      state = kOffering;
      at(now_us + 3000, [this] { send(kAccept, 0, nullptr); });
      at(now_us + 10000, [this] { offer(); });
    }
    return true;
  }
};
static bool sourceTakes(uint16_t hdr, const uint32_t *objs) { return source && source->takes(hdr, objs); }
static void sourceHardReset() { if (source) ++source->hard_resets_from_sink; }

// ---- the firmware ----
#include "Metronome.h"
namespace Metronome {
bool running() { return true; }   // setup() starts it before PD
bool latestSupply(uint16_t &counts, uint32_t *, uint8_t *) { ++supply_reads; counts = 600; return true; }
void supplyHold(bool) {}
}  // namespace Metronome
#include "PowerInput.cpp"

struct Status {
  uint8_t flags, state, cc, level, position, offers;
  uint16_t contract_mv, contract_ma, messages;
  uint8_t failed, hard_resets;
  uint16_t i2c_errors;
};
static Status readStatus() {
  uint8_t b[PowerInput::kStatusBytesMax];
  const uint8_t len = PowerInput::status(b);
  CHECK(len >= 24 && b[0] == PowerInput::kStatusVersion);
  Status s;
  s.flags = b[1]; s.state = b[2]; s.cc = b[3]; s.level = b[4];
  s.contract_mv = (uint16_t)(b[10] | (b[11] << 8));
  s.contract_ma = (uint16_t)(b[12] | (b[13] << 8));
  s.position = b[14]; s.offers = b[15];
  s.messages = (uint16_t)(b[16] | (b[17] << 8));
  s.failed = b[18]; s.hard_resets = b[19];
  s.i2c_errors = (uint16_t)(b[20] | (b[21] << 8));
  return s;
}

// What setup() does in a build with -DPOWER_INPUT_PD_AT_BOOT (src/main.cpp): the blink and the
// wait for the USB port (the chip is not touched; here until 3.7 s after power-up), begin(),
// the rest of setup() (here until start_us), then the start, 1.5 s for it to settle with
// service() (which also reads the supply current), and PD off again unless there is a contract.
static const char *startAsSetupDoes(uint64_t start_us) {
  if (now_us < 3700000) advance((uint32_t)(3700000 - now_us));
  PowerInput::begin();
  if (now_us < start_us) advance((uint32_t)(start_us - now_us));
  const char *refused = PowerInput::pdStart(PowerInput::kDefaultMaxMa);
  if (refused == nullptr) {
    PowerInput::serviceUntilSettled(1500);
    if (!PowerInput::contract()) PowerInput::pdStop(true);
  }
  return refused;
}

// The trace of the last start: entry i as {kind, a, b, c}; ms = its time since the start.
struct TraceEntry { uint16_t ms; uint8_t kind, a, b, c; };
static std::vector<TraceEntry> readTrace() {
  uint8_t b[PowerInput::kTraceBytesMax];
  const uint8_t len = PowerInput::traceDump(b);
  std::vector<TraceEntry> t;
  CHECK(len == 1 + 6 * b[0]);
  for (uint8_t i = 0; i < b[0]; ++i) {
    const uint8_t *e = b + 1 + 6 * i;
    t.push_back({(uint16_t)(e[0] | (e[1] << 8)), e[2], e[3], e[4], e[5]});
  }
  return t;
}

// A source MODEL that stops offering 3 s after it turned the power on and then answers nothing
// (the PD specification allows it; the RasTech supply of 2026-12-31 did not do it: it was still
// offering after 10 s). PD starts at the end of setup(), here 4.5 s after power-up: no
// contract, PD off again, no failed send (the openers are acknowledged), and no hard reset sent
// (it would cut the power).
static void late_start_misses_a_source_that_stopped_offering() {
  Source src;
  source = &src;
  at(250000, [&src] { src.offer(); });
  advance(400000);
  CHECK(startAsSetupDoes(4500000) == nullptr);
  CHECK(src.state == Source::kStopped && src.offers_sent > 10 && src.offers_acked == 0);
  CHECK(!PowerInput::contract());
  CHECK(now_us >= 6000000 && now_us < 6020000);   // the 1.5 s of setup() and no more
  Status s = readStatus();
  CHECK(s.state == PowerInput::kPdOff && !(s.flags & PowerInput::kFlagPdOn) && !(s.flags & PowerInput::kFlagCaps));
  CHECK(s.messages == 0 && s.offers == 0 && s.contract_mv == 0 && s.contract_ma == 0);
  CHECK(s.failed == 0 && s.hard_resets == 0 && s.i2c_errors == 0 && s.cc == 2 && s.level == 3);
  CHECK(chip.tx_fifo_writes == 2);                 // both openers went out, once each, the mild one first
  CHECK(chip.sent == (std::vector<uint8_t>{kGetSourceCap, kSoftReset}));
  CHECK(src.hard_resets_from_sink == 0);
  CHECK(!(chip.reg[0x03] & 0x04));                 // the automatic GoodCRC is off again
  CHECK(supply_reads > 0 && ADC2_HC0.writes == 0); // the settle is service(): the supply current is read
  // The trace says when the start was and what the CC lines showed.
  std::vector<TraceEntry> t = readTrace();
  const uint32_t started_ms = t.empty() ? 0 : (uint32_t)(t[0].a | (t[0].b << 8) | (t[0].c << 16));
  CHECK(t.size() >= 2 && t[0].kind == 6 && started_ms >= 4500 && started_ms <= 4505);
  CHECK(t.size() >= 2 && t[1].kind == 7 && t[1].a == 0 && t[1].b == 3 && t[1].c == 1);
  // And it says that the start was given up.
  CHECK(t.back().kind == 5 && t.back().a == PowerInput::kPdOff && t.back().ms >= 1500 && t.back().ms < 1520);
}

// The same source and the same late start, but the source keeps offering (as the RasTech
// supply did): the contract is there within one offer period.
static void contract_from_a_source_that_keeps_offering(uint8_t cc) {
  Source src;
  source = &src;
  chip.source_cc = cc;
  src.offer_end_us = 60000000;
  at(250000, [&src] { src.offer(); });
  advance(400000);
  CHECK(startAsSetupDoes(4500000) == nullptr);
  CHECK(PowerInput::contract());
  CHECK(now_us < 4500000 + 400000);
  Status s = readStatus();
  CHECK(s.state == PowerInput::kPdContract && s.contract_mv == 5000 && s.contract_ma == 5000 && s.position == 1);
  CHECK((s.flags & PowerInput::kFlagContract) && (s.flags & PowerInput::kFlagPdOn) && (s.flags & PowerInput::kFlagCaps));
  CHECK(s.cc == cc && s.level == 3 && s.offers == 4);
  CHECK(s.messages == 3 && s.failed == 0 && s.hard_resets == 0 && s.i2c_errors == 0);
  // The request: object 1, 5 A operating and maximum, no USB suspend.
  CHECK(src.request == ((1u << 28) | (1u << 24) | (500u << 10) | 500u));
  std::vector<TraceEntry> t = readTrace();
  CHECK(t.size() > 2 && t[0].kind == 6);
  CHECK(t.size() > 2 && t[1].kind == 7 && t[1].a == (cc == 1 ? 3 : 0) && t[1].b == (cc == 2 ? 3 : 0) && t[1].c == 1);

  // loop(), here with passes of 1 ms: a source that asks for the sink's capabilities gets them
  // within the 30 ms it waits.
  at(now_us + 500000, [&src] { src.get_sink_cap_us = now_us; src.send(kGetSinkCap, 0, nullptr); });
  for (int i = 0; i < 1000; ++i) { PowerInput::service(); advance(1000); }
  CHECK(src.sink_cap_us != 0 && src.sink_cap_us - src.get_sink_cap_us < 30000);
  CHECK(src.sink_cap == ((100u << 10) | 500u));   // 5 V, 5 A
  CHECK(PowerInput::contract());
  CHECK(src.hard_resets == 0 && src.hard_resets_from_sink == 0);
}
static void late_start_gets_the_contract_from_a_source_that_keeps_offering() { contract_from_a_source_that_keeps_offering(2); }
static void late_start_gets_the_contract_on_cc1() { contract_from_a_source_that_keeps_offering(1); }

// A restart of the Teensy alone (upload, watchdog, restart command): the source still holds
// the contract and offers nothing by itself, and the chip still acknowledges. begin() stops
// that; the openers get a new contract (Get_Source_Cap acknowledged but not answered, then
// Soft_Reset: what the first charger did on 2026-12-15).
static void restart_in_a_session_gets_the_contract_again() {
  Source src;
  source = &src;
  src.state = Source::kReady;
  src.id = 3;
  src.answers_get_source_cap = false;
  chip.reg[0x02] = 0x03 | 0x08;          // as pdStart() left it: receiver on CC2
  chip.reg[0x03] = 0x20 | 0x04 | 0x02;   // automatic GoodCRC, transmitter on CC2
  chip.reg[0x0B] = 0x0F;
  advance(3700000);                  // the blink and the wait for the USB port
  PowerInput::begin();
  CHECK(!(chip.reg[0x03] & 0x04));
  advance(800000);                   // the rest of setup()
  const uint64_t t0 = now_us;
  CHECK(PowerInput::pdStart(PowerInput::kDefaultMaxMa) == nullptr);
  PowerInput::serviceUntilSettled(1500);
  CHECK(PowerInput::contract());
  CHECK(now_us - t0 > 600000 && now_us - t0 < 1000000);   // the Soft_Reset opener goes out at 600 ms
  Status s = readStatus();
  CHECK(s.contract_mv == 5000 && s.contract_ma == 5000 && s.position == 1);
  CHECK(src.hard_resets == 0 && src.hard_resets_from_sink == 0);
}

// Power on the barrel jack, or a USB-C supply that shows no pull-up (RasTech, 3 of 7 starts on
// 2026-12-31): the start is refused at once and says so in the trace, with the time and the
// CC levels.
static void no_source_on_usb_c_costs_no_time() {
  chip.source_cc = 0;
  advance(400000);
  const char *err = startAsSetupDoes(4500000);
  CHECK(err != nullptr);
  CHECK(now_us >= 4500000 && now_us < 4510000);
  Status s = readStatus();
  CHECK(s.state == PowerInput::kPdOff && s.cc == 0 && !(s.flags & PowerInput::kFlagPdOn));
  std::vector<TraceEntry> t = readTrace();
  CHECK(t.size() == 2 && t[0].kind == 6 && t[1].kind == 7 && t[1].a == 0 && t[1].b == 0 && t[1].c == 1);
  CHECK(supply_reads == 0);
}

// A source whose pull-up is there at the start and goes away later (PD off by then): the
// trace gets an entry when the line in use changes, so the bench can see when it went.
static void a_pull_up_that_goes_away_is_traced() {
  Source src;
  source = &src;
  src.state = Source::kStopped;          // never offers: no contract
  advance(400000);
  CHECK(startAsSetupDoes(4500000) == nullptr);
  CHECK(readStatus().state == PowerInput::kPdOff && readStatus().cc == 2);
  const size_t before = readTrace().size();
  chip.source_cc = 0;
  for (int i = 0; i < 1000; ++i) { PowerInput::service(); advance(1000); }
  CHECK(readStatus().cc == 0);
  std::vector<TraceEntry> t = readTrace();
  CHECK(t.size() == before + 1 && t.back().kind == 7 && t.back().a == 0xFE && t.back().b == 0);   // CC2 alone was read
  CHECK(t.back().ms >= 1500 && t.back().ms < 2600);
}

// A cable turned over with PD off, whichever line is read first and with a second PD off in
// between: one entry for each line, with what was read on it then and nothing about the other.
static void a_turned_cable_shows_each_line() {
  chip.source_cc = 2;
  advance(3700000);
  PowerInput::begin();
  size_t n = readTrace().size();
  for (int turn = 0; turn < 8; ++turn) {
    chip.source_cc = chip.source_cc == 1 ? 2 : 1;
    for (int i = 0; i < 900 + 250 * (turn % 2); ++i) {   // the odd ones shift the turn
      PowerInput::service();
      advance(1000);
      if (turn >= 4 && i == 250) PowerInput::pdStop(false);
    }
    std::vector<TraceEntry> t = readTrace();
    CHECK(readStatus().cc == chip.source_cc);
    CHECK(t.size() == n + 2);
    int seen = 0;
    for (size_t k = n; k < t.size(); ++k) {
      const bool one = t[k].b == 0xFE;
      seen |= one ? 1 : 2;
      CHECK(t[k].kind == 7 && (one || t[k].a == 0xFE));
      CHECK((one ? t[k].a : t[k].b) == (chip.source_cc == (one ? 1 : 2) ? 3 : 0));
    }
    CHECK(seen == 3);
    n = t.size();
  }
}

// PD off, the source goes away, the next readings fail, and it is back before they work again:
// the trace has the loss, and the line again when it can be read.
static void a_loss_before_an_i2c_fault_stays_in_the_trace() {
  chip.source_cc = 2;
  advance(3700000);
  PowerInput::begin();
  const size_t n = readTrace().size();
  chip.source_cc = 0;
  for (int i = 0; i < 600; ++i) { PowerInput::service(); advance(1000); }
  bus_fault = [](uint8_t reg, bool write) { return reg == 0x40 && !write; };
  for (int i = 0; i < 600; ++i) { PowerInput::service(); advance(1000); }
  bus_fault = nullptr;
  chip.source_cc = 2;
  for (int i = 0; i < 600; ++i) { PowerInput::service(); advance(1000); }
  std::vector<int> cc2;
  std::vector<TraceEntry> t = readTrace();
  for (size_t i = n; i < t.size(); ++i) if (t[i].kind == 7 && t[i].b != 0xFE) cc2.push_back(t[i].b);
  CHECK(cc2 == (std::vector<int>{0, 3}));
}

// A second start while the first still waits for the source, and the I2C bus is gone: the chip
// goes on acknowledging, so PD must not be reported as off. Once the bus is back the firmware
// turns it off by itself, before anything else: also when a hard reset came in between, which
// would otherwise turn the transmitter on again, on a line nobody knows.
static void a_second_start_on_a_dead_bus_does_not_claim_off() {
  Source src;
  source = &src;
  src.state = Source::kStopped;
  chip.source_cc = 1;
  advance(3700000);
  PowerInput::begin();
  CHECK(PowerInput::pdStart(PowerInput::kDefaultMaxMa) == nullptr);
  CHECK(chip.reg[0x03] & 0x04);                       // the automatic GoodCRC is on
  bus_fault = [](uint8_t, bool) { return true; };
  CHECK(PowerInput::pdStart(PowerInput::kDefaultMaxMa) != nullptr);
  for (int i = 0; i < 100; ++i) { PowerInput::service(); advance(1000); }
  CHECK((chip.reg[0x03] & 0x04) && readStatus().state == PowerInput::kPdBusError && !(readStatus().flags & PowerInput::kFlagPdOn));
  chip.reg[0x3E] |= 0x01;                             // I_HARDRST
  bus_fault = nullptr;
  const int enables = chip.enables;
  for (int i = 0; i < 1000; ++i) { PowerInput::service(); advance(1000); }
  CHECK(chip.enables == enables && !(chip.reg[0x03] & 0x07));
  CHECK(readStatus().state == PowerInput::kPdOff && readStatus().cc == 1);   // and the lines are watched again
  // The same second start on a good bus, with the source gone: off, and the chip says so too.
  CHECK(PowerInput::pdStart(PowerInput::kDefaultMaxMa) == nullptr);
  chip.source_cc = 0;
  CHECK(PowerInput::pdStart(PowerInput::kDefaultMaxMa) != nullptr);
  CHECK(!(chip.reg[0x03] & 0x07) && readStatus().state == PowerInput::kPdOff);
  std::vector<TraceEntry> t = readTrace();
  CHECK(t.size() == 3 && t[0].kind == 6 && t[1].kind == 7 && t[2].kind == 5 && t[2].a == PowerInput::kPdOff);
}

// Turning PD off, with each of its three writes failing once in turn: bus error, then off by
// itself, never "PD on", the chip off in the end, and a start after it works.
static void a_stop_that_fails_half_way_is_finished() {
  Source src;
  source = &src;
  src.offer_end_us = 3600000000u;
  at(250000, [&src] { src.offer(); });
  advance(3700000);
  PowerInput::begin();
  for (uint8_t reg_fails : {0x03, 0x02, 0x0B}) {
    CHECK(PowerInput::pdStart(PowerInput::kDefaultMaxMa) == nullptr);
    int n = 0;
    bus_fault = [&](uint8_t reg, bool write) { return write && reg == reg_fails && ++n == 1; };
    CHECK(PowerInput::pdStop(true) != nullptr);
    CHECK(readStatus().state == PowerInput::kPdBusError && !(readStatus().flags & PowerInput::kFlagPdOn));
    for (int i = 0; i < 20; ++i) { PowerInput::service(); advance(1000); CHECK(!(readStatus().flags & PowerInput::kFlagPdOn)); }
    CHECK(n >= 2 && readStatus().state == PowerInput::kPdOff);
    CHECK(!(chip.reg[0x03] & 0x07) && (chip.reg[0x02] & 0x03) == 0x03 && chip.reg[0x0B] != 0x0F);
    bus_fault = nullptr;
  }
  CHECK(PowerInput::pdStart(PowerInput::kDefaultMaxMa) == nullptr);
  PowerInput::serviceUntilSettled(1500);
  CHECK(PowerInput::contract());
}

// A bus that holds every transfer for 50 ms: the start gives up soon, not after all its tries.
static void a_stuck_bus_ends_the_start_soon() {
  advance(3700000);
  PowerInput::begin();
  bus_fault = [](uint8_t, bool) { advance(50000); return true; };
  const uint64_t t0 = now_us;
  CHECK(PowerInput::pdStart(PowerInput::kDefaultMaxMa) != nullptr);
  CHECK(now_us - t0 <= 400000);
  CHECK(readStatus().state == PowerInput::kPdBusError);
  // And while it stays stuck the main loop is held up for a tenth of the time at most.
  const uint64_t t1 = now_us;
  uint64_t held = 0;
  while (now_us - t1 < 20000000) {
    const uint64_t a = now_us;
    PowerInput::service();
    held += now_us - a;
    advance(1000);
  }
  CHECK(held > 0 && held <= (now_us - t1) / 9);
}

// The chip never takes the write that stops the acknowledges: the oscillator is off all the
// same, so nothing is sent, and the state stays bus error.
static void a_register_that_never_works_leaves_the_oscillator_off() {
  Source src;
  source = &src;
  src.state = Source::kStopped;
  advance(3700000);
  PowerInput::begin();
  CHECK(PowerInput::pdStart(PowerInput::kDefaultMaxMa) == nullptr);
  bus_fault = [](uint8_t reg, bool write) { return reg == 0x03 && write; };
  CHECK(PowerInput::pdStop(true) != nullptr);
  for (int i = 0; i < 500; ++i) { PowerInput::service(); advance(1000); }
  CHECK(chip.reg[0x0B] != 0x0F && readStatus().state == PowerInput::kPdBusError);
}

// CC1 is slow to fail (a stuck bus for a moment); CC2, where the source is, fails once: it still
// has its own second try.
static void a_slow_failure_on_one_line_leaves_the_other_its_tries() {
  chip.source_cc = 2;
  advance(3700000);
  PowerInput::begin();
  int n = 0;
  bus_fault = [&](uint8_t reg, bool write) {
    if (reg != 0x02 || !write || ++n > 2) return false;
    if (n == 1) advance(50000);
    return true;
  };
  CHECK(PowerInput::pdStart(PowerInput::kDefaultMaxMa) == nullptr);
  CHECK(faults == 2 && readStatus().cc == 2);
}

// A second start in the same run: the trace is of that start alone, also when it is refused.
static void a_second_start_clears_the_trace() {
  Source src;
  source = &src;
  src.state = Source::kStopped;
  advance(400000);
  CHECK(startAsSetupDoes(4500000) == nullptr);
  CHECK(readTrace().size() > 3);
  chip.source_cc = 0;
  advance(500000);
  const uint32_t second_ms = millis();
  CHECK(PowerInput::pdStart(PowerInput::kDefaultMaxMa) != nullptr);
  std::vector<TraceEntry> t = readTrace();
  CHECK(t.size() == 2 && t[0].kind == 6 && t[1].kind == 7 && t[1].a == 0 && t[1].b == 0);
  CHECK(t.size() == 2 && (uint32_t)(t[0].a | (t[0].b << 8) | (t[0].c << 16)) == second_ms);
}

// The source was on CC1 at begin() and is on CC2 at the start, with the same level, and CC1
// cannot be selected: CC2 it is (with the old level kept, CC1 would win the tie).
static void a_level_from_before_on_cc1_does_not_win() {
  chip.source_cc = 1;
  advance(3700000);
  PowerInput::begin();
  chip.source_cc = 2;
  int selections = 0;
  bus_fault = [&](uint8_t reg, bool write) { return reg == 0x02 && write && ++selections <= 3; };
  CHECK(PowerInput::pdStart(PowerInput::kDefaultMaxMa) == nullptr);
  CHECK(readStatus().cc == 2 && (chip.reg[0x03] & 0x07) == 0x06);   // transmitter on CC2
}

// A source was on CC2 at begin(). At the start the chip does not answer the transfers named by
// `what`; the source is by then on line `now_on` (0 = gone). The old level on CC2 must neither
// look like a measured one nor decide the start.
static void unread_cc(const char *what, uint8_t now_on = 0) {
  Source src;
  source = &src;
  src.state = Source::kStopped;
  advance(3700000);
  PowerInput::begin();
  CHECK(readStatus().cc == 2 && readStatus().level == 3);
  chip.source_cc = now_on;
  advance(800000);
  const std::string w = what;
  int status_reads = 0, selections = 0;
  bus_fault = [&](uint8_t reg, bool write) {
    if (reg == 0x40 && !write) { ++status_reads; return w == "all reads" || (w == "reads of CC2" && status_reads >= 2); }
    if (reg == 0x02 && write) { ++selections; return w == "selections of CC2" && selections >= 2 && selections <= 4; }
    return false;
  };
  const char *refused = PowerInput::pdStart(PowerInput::kDefaultMaxMa);
  bus_fault = nullptr;
  const Status s = readStatus();
  if (now_on == 1) {   // CC1 was read and shows the source: that line is used
    CHECK(refused == nullptr && s.cc == 1 && s.level == 3 && s.state == PowerInput::kPdWaitCaps);
    CHECK((chip.reg[0x03] & 0x07) == 0x05 && (chip.reg[0x02] & 0x0C) == 0x04);   // transmitter and receiver on CC1
  } else {
    CHECK(refused != nullptr && std::string(refused).find("I2C error") == 0);
    CHECK(s.cc == 0 && s.state == PowerInput::kPdOff && !(chip.reg[0x03] & 0x07));
  }
  std::vector<TraceEntry> t = readTrace();
  size_t cc = 0, errors = 0;
  while (cc < t.size() && t[cc].kind != 7) { errors += t[cc].kind == 1; ++cc; }
  CHECK(t[0].kind == 6 && cc < t.size() && errors == (size_t)faults && errors == (w == "all reads" ? 6u : 3u));
  if (cc < t.size()) {
    CHECK(t[cc].b == 0xFF);
    CHECK(w == "all reads" ? (t[cc].a == 0xFF && t[cc].c == 0xFF) : (t[cc].a == (now_on == 1 ? 3 : 0) && t[cc].c == 1));
  }
}
static void a_cc_line_that_cannot_be_read_says_so() { unread_cc("reads of CC2"); }
static void a_cc_line_that_cannot_be_selected_says_so() { unread_cc("selections of CC2"); }
static void a_level_from_before_does_not_pick_the_line() { unread_cc("selections of CC2", 1); }

// One failed reading, of the line the source is on, is tried again: the start works.
static void one_failed_reading_is_tried_again() {
  chip.source_cc = 0;   // it comes after begin(): no level from before can help
  Source src;
  source = &src;
  src.offer_end_us = 60000000;
  at(250000, [&src] { src.offer(); });
  advance(3700000);
  PowerInput::begin();
  chip.source_cc = 1;   // read first
  advance(800000);
  bool done = false;
  bus_fault = [&](uint8_t reg, bool write) { bool f = !done && reg == 0x40 && !write; done |= f; return f; };
  CHECK(PowerInput::pdStart(PowerInput::kDefaultMaxMa) == nullptr);
  PowerInput::serviceUntilSettled(1500);
  CHECK(faults == 1 && PowerInput::contract() && readStatus().cc == 1);
}
static void no_cc_line_can_be_read() {
  unread_cc("all reads");
  const size_t n = readTrace().size();   // the bus is back, and there is no source: each line says so once
  for (int i = 0; i < 1200; ++i) { PowerInput::service(); advance(1000); }
  std::vector<TraceEntry> t = readTrace();
  CHECK(t.size() == n + 2);
  int seen = 0;
  for (size_t i = n; i < t.size(); ++i) {
    CHECK(t[i].kind == 7 && t[i].c == 1);
    seen |= (t[i].a == 0 && t[i].b == 0xFE) ? 1 : (t[i].a == 0xFE && t[i].b == 0) ? 2 : 4;
  }
  CHECK(seen == 3);
}

// With PD off: a selection the chip did not take must not put one line's level on the other.
static void a_lost_selection_with_pd_off_mixes_no_lines() {
  chip.source_cc = 1;
  advance(3700000);
  PowerInput::begin();
  CHECK(readStatus().cc == 1);
  int n = 0;
  bus_fault = [&](uint8_t reg, bool write) { return reg == 0x02 && write && ++n <= 2; };   // two in a row
  for (int i = 0; i < 2000; ++i) { PowerInput::service(); advance(1000); CHECK(readStatus().cc == 1); }
  CHECK(faults == 2);
  chip.source_cc = 2;
  for (int i = 0; i < 600; ++i) { PowerInput::service(); advance(1000); }
  CHECK(readStatus().cc == 2);
}

// More events than the trace holds: the first 29 stay, the last entry counts the rest and has
// the time and the state of the last one.
static void a_full_trace_says_how_much_is_missing() {
  Source src;
  source = &src;
  src.offer_end_us = 60000000;
  at(250000, [&src] { src.offer(); });
  advance(400000);
  CHECK(startAsSetupDoes(4500000) == nullptr);
  CHECK(PowerInput::contract());
  const std::vector<TraceEntry> before = readTrace();
  bus_fault = [](uint8_t, bool) { return true; };
  for (int i = 0; i < 1000; ++i) { PowerInput::service(); advance(1000); }
  bus_fault = nullptr;
  std::vector<TraceEntry> t = readTrace();
  CHECK(readStatus().state == PowerInput::kPdBusError);
  CHECK(t.size() == 30 && t.back().kind == 8 && t.back().c == PowerInput::kPdBusError);
  size_t bus_error_entries = 0;
  for (size_t i = 0; i < t.size(); ++i) {
    if (i < before.size()) CHECK(t[i].ms == before[i].ms && t[i].kind == before[i].kind);
    bus_error_entries += t[i].kind == 5 && t[i].a == PowerInput::kPdBusError;
  }
  CHECK(bus_error_entries == 1);
  CHECK(29u + t.back().a + 256u * t.back().b == before.size() + (size_t)faults + 1);   // + 1: the state entry
  const uint16_t last_ms = t.back().ms;
  for (int i = 0; i < 20; ++i) { PowerInput::service(); advance(1000); }   // the bus is back
  t = readTrace();
  CHECK(readStatus().state == PowerInput::kPdNoResponse);
  CHECK(t.size() == 30 && t.back().kind == 8 && t.back().c == PowerInput::kPdNoResponse && t.back().ms >= last_ms);
  bus_fault = [](uint8_t, bool) { return true; };                          // and gone for good
  for (int i = 0; i < 70000; ++i) { PowerInput::service(); advance(10000); }
  t = readTrace();
  CHECK(faults > 0xFFFF && t.size() == 30 && t.back().a == 0xFF && t.back().b == 0xFF && t.back().ms == 0xFFFF);
}

int main(int argc, char **argv) {
  const std::string name = argc > 1 ? argv[1] : "";
  if (name == "late_start_misses_a_source_that_stopped_offering") late_start_misses_a_source_that_stopped_offering();
  else if (name == "late_start_gets_the_contract_from_a_source_that_keeps_offering") late_start_gets_the_contract_from_a_source_that_keeps_offering();
  else if (name == "late_start_gets_the_contract_on_cc1") late_start_gets_the_contract_on_cc1();
  else if (name == "restart_in_a_session_gets_the_contract_again") restart_in_a_session_gets_the_contract_again();
  else if (name == "no_source_on_usb_c_costs_no_time") no_source_on_usb_c_costs_no_time();
  else if (name == "a_pull_up_that_goes_away_is_traced") a_pull_up_that_goes_away_is_traced();
  else if (name == "a_second_start_clears_the_trace") a_second_start_clears_the_trace();
  else if (name == "a_cc_line_that_cannot_be_read_says_so") a_cc_line_that_cannot_be_read_says_so();
  else if (name == "a_cc_line_that_cannot_be_selected_says_so") a_cc_line_that_cannot_be_selected_says_so();
  else if (name == "no_cc_line_can_be_read") no_cc_line_can_be_read();
  else if (name == "a_level_from_before_does_not_pick_the_line") a_level_from_before_does_not_pick_the_line();
  else if (name == "one_failed_reading_is_tried_again") one_failed_reading_is_tried_again();
  else if (name == "a_turned_cable_shows_each_line") a_turned_cable_shows_each_line();
  else if (name == "a_loss_before_an_i2c_fault_stays_in_the_trace") a_loss_before_an_i2c_fault_stays_in_the_trace();
  else if (name == "a_level_from_before_on_cc1_does_not_win") a_level_from_before_on_cc1_does_not_win();
  else if (name == "a_stop_that_fails_half_way_is_finished") a_stop_that_fails_half_way_is_finished();
  else if (name == "a_register_that_never_works_leaves_the_oscillator_off") a_register_that_never_works_leaves_the_oscillator_off();
  else if (name == "a_slow_failure_on_one_line_leaves_the_other_its_tries") a_slow_failure_on_one_line_leaves_the_other_its_tries();
  else if (name == "a_stuck_bus_ends_the_start_soon") a_stuck_bus_ends_the_start_soon();
  else if (name == "a_second_start_on_a_dead_bus_does_not_claim_off") a_second_start_on_a_dead_bus_does_not_claim_off();
  else if (name == "a_lost_selection_with_pd_off_mixes_no_lines") a_lost_selection_with_pd_off_mixes_no_lines();
  else if (name == "a_full_trace_says_how_much_is_missing") a_full_trace_says_how_much_is_missing();
  else { std::printf("unknown scenario '%s'\n", name.c_str()); return 2; }
  if (failures) return 1;
  if (argc > 2) {   // any second argument: the trace as the controller would send it, in hex
    uint8_t b[PowerInput::kTraceBytesMax];
    const uint8_t len = PowerInput::traceDump(b);
    for (uint8_t i = 0; i < len; ++i) std::printf("%02x", b[i]);
    std::printf("\n");
  }
  std::printf("ok\n");
  return 0;
}
