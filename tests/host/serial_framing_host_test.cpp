// Host build of the host link: src/SerialManager.cpp and src/FrameLink.h themselves, compiled
// on the computer with a fake clock and a fake USB port, driven by
// tests/test_serial_framing_host.py. That test writes the wire-format vectors
// (tests/data/host_link_vectors.json) to standard input, one per line:
//
//   in  <request> <opcode> <body> <frame>          a frame a host sends
//   out <request> <opcode> <body> <frame>          a frame the controller sends
//   seq <last_by_ms> <n> n x <ms> <bytes> <m> m x <request> <opcode> <body>
//
// (bytes in hex, "-" for none). Each check prints nothing; a failed check prints its line and
// makes the exit status 1.
//
// What it does not show: what the command code does with a command, and anything about the USB
// interrupt: the three instructions that mask it are removed.
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <iostream>
#include <random>
#include <string>
#include <vector>

#include "Arduino.h"

// ---- the fakes: clock, USB serial port, health and telemetry hooks ----
static uint32_t now_ms = 1000;
uint32_t millis() { return now_ms; }

static std::deque<uint8_t> usb_rx;      // bytes the host has written, not yet read by the firmware
static std::vector<uint8_t> usb_tx;     // bytes the firmware has written to the host
static int tx_room = 6144;
HostSerial Serial;
int HostSerial::available() { return (int)usb_rx.size(); }
int HostSerial::availableForWrite() { return tx_room; }
size_t HostSerial::write(const uint8_t *buf, size_t len) { usb_tx.insert(usb_tx.end(), buf, buf + len); return len; }
extern "C" int usb_serial_read(void *buffer, uint32_t size) {
  uint32_t n = 0;
  while (n < size && !usb_rx.empty()) { static_cast<uint8_t *>(buffer)[n++] = usb_rx.front(); usb_rx.pop_front(); }
  return (int)n;
}

// The firmware's own headers first, so that the two macros below reach only the text of
// SerialManager.cpp. That file masks the USB interrupt with three ARM instructions
// (`__asm__ volatile("...")`), which no host compiler accepts; they do nothing here.
#include "BootDiag.h"
#include "Health.h"
#include "SerialManager.h"
#include "Telemetry.h"
#include "commands.h"
#define __asm__
#define volatile(...)
#include "SerialManager.cpp"
#undef volatile
#undef __asm__

namespace Health {
void mark(uint8_t, uint8_t) {}
void clear() {}
void watchdogKick() {}
}  // namespace Health

static uint32_t drop_records = 0;
namespace Telemetry {
void state(uint8_t kind, uint8_t code, uint16_t) {
  if (kind == ST_TELEMETRY && code == 0xED) ++drop_records;
}
}  // namespace Telemetry

static int failures = 0;
static std::string context;
#define CHECK(cond) do { if (!(cond)) { std::printf("FAILED line %d: %s  %s\n", __LINE__, #cond, context.c_str()); ++failures; } } while (0)

using Bytes = std::vector<uint8_t>;
struct Command {
  int request, opcode; Bytes body; uint32_t at_ms;
  bool operator==(const Command &o) const { return request == o.request && opcode == o.opcode && body == o.body; }
};

// What a host sends, made by hand here and not with the firmware's encoder.
static uint16_t crc_bitwise(const uint8_t *p, size_t n) {
  uint16_t c = 0xFFFF;
  while (n--) { c ^= (uint16_t)(*p++ << 8); for (int i = 0; i < 8; ++i) c = (c & 0x8000) ? (uint16_t)((c << 1) ^ 0x1021) : (uint16_t)(c << 1); }
  return c;
}
static Bytes frame(int request, int opcode, const Bytes &body = {}) {
  const size_t n = 1 + body.size();
  Bytes f = { 0xF5, (uint8_t)n, (uint8_t)(n >> 8), (uint8_t)request, (uint8_t)opcode };
  f.insert(f.end(), body.begin(), body.end());
  const uint16_t c = crc_bitwise(f.data() + 1, f.size() - 1);
  f.push_back((uint8_t)c); f.push_back((uint8_t)(c >> 8));
  return f;
}
static Bytes operator+(Bytes a, const Bytes &b) { a.insert(a.end(), b.begin(), b.end()); return a; }
static Bytes head(const Bytes &b, size_t n) { return Bytes(b.begin(), b.begin() + n); }

// ---- a controller's serial side and a host ----
struct Rig {
  SerialManager *sm = new SerialManager();   // about 12 kB: not on the stack
  std::vector<Command> commands;             // every command handed over, in order
  bool answer = false;                       // the command code answers every command (status 0, no payload)
  uint32_t t0 = now_ms;
  Rig() { usb_rx.clear(); usb_tx.clear(); drop_records = 0; tx_room = 6144; }
  ~Rig() { delete sm; }
  Rig(const Rig &) = delete;
  Rig &operator=(const Rig &) = delete;

  void host_writes(const Bytes &b) { usb_rx.insert(usb_rx.end(), b.begin(), b.end()); }
  // One pass of the main loop: read, parse, run (here: note and release) a command, send.
  void pass() {
    sm->serviceUsb();
    if (sm->hasCommand()) {
      const ParsedCommand &c = sm->command();
      if (sm->commandTooLong()) {
        sm->refuseCommand();
        sm->sendResponse(c.cmd, 1, "Command too long");
      } else {
        sm->startCommand();
        // The request number is not in ParsedCommand: read it from a reply.
        sm->sendResponse(c.cmd, 0, "");
        if (c.data) {   // the short form is the same command: [length, opcode, arguments]
          CHECK(c.data[0] == c.body_len + 1 && c.data[1] == c.cmd && c.data + 2 == c.body && c.data_len == c.body_len + 2);
        } else {
          CHECK(c.cmd == AC::STREAM_FRAME_CMD || c.cmd == AC::UPLOAD_CHUNK_CMD);
        }
        const uint8_t *reply = sm->replyPayload() - 6;
        commands.push_back({ reply[3], c.cmd, Bytes(c.body, c.body + c.body_len), now_ms - t0 });
      }
      sm->commandConsumed();
    }
    sm->flushResponses();
    if (!answer) usb_tx.clear();
  }
  // The main loop runs freely for `ms`: a few passes every millisecond.
  void runs(uint32_t ms) { for (uint32_t i = 0; i < ms; ++i) { ++now_ms; for (int k = 0; k < 4; ++k) pass(); } }
  // The main loop is held up for `ms` (a panel scan, a card write): time passes, nothing is read.
  void held_up(uint32_t ms) { now_ms += ms; }
  bool ran_only(const Bytes &f) const { return commands.size() == 1 && frame(commands[0].request, commands[0].opcode, commands[0].body) == f; }
};

static const Bytes kStop   = frame(9, AC::STOP_DISPLAY_CMD);
static const Bytes kAllOn3 = frame(8, AC::ALL_ON_CMD, { 3 });
static const Bytes kStream = frame(7, AC::STREAM_FRAME_CMD, Bytes(8124, 0x5A));

// ---- the vectors ----
static Bytes unhex(const std::string &s) {
  Bytes b;
  if (s != "-") for (size_t i = 0; i + 1 < s.size(); i += 2) b.push_back((uint8_t)std::stoi(s.substr(i, 2), nullptr, 16));
  return b;
}
static void test_vectors(int &frames, int &sequences) {
  std::string kind, body, bytes;
  while (std::cin >> kind) {
    if (kind == "in" || kind == "out") {
      int request, opcode;
      std::cin >> request >> opcode >> body >> bytes;
      const Bytes b = unhex(body), f = unhex(bytes);
      context = kind + " " + bytes.substr(0, 40);
      CHECK(frame(request, opcode, b) == f);
      if (kind == "in") {
        Rig r; r.host_writes(f); r.runs(2);
        CHECK(r.commands.size() == 1 && (r.commands[0] == Command{ request, opcode, b, 0 }));
      } else {
        uint8_t out[8200];
        if (!b.empty()) memcpy(out + FrameLink::kBodyAt, b.data(), b.size());
        const size_t n = FrameLink::seal(out, (uint8_t)request, (uint8_t)opcode, b.size());
        CHECK(Bytes(out, out + n) == f);
        if (request != 0) {   // the same through sendResponse(), as the answer to a command
          Rig r; r.answer = true;
          r.host_writes(frame(request, 0x1E)); r.sm->serviceUsb(); r.sm->startCommand();
          r.sm->sendResponse((uint8_t)opcode, b[0], b.data() + 1, b.size() - 1);
          CHECK(r.sm->lastResponseStatus() == b[0]);
          r.sm->flushResponses();
          CHECK(usb_tx == f);
        }
      }
      ++frames;
    } else {
      uint32_t last_by; int n, m;
      std::cin >> last_by >> n;
      Rig r;
      context = "sequence " + std::to_string(sequences);
      for (int i = 0; i < n; ++i) {
        uint32_t at; std::cin >> at >> bytes;
        if (now_ms - r.t0 < at) r.runs(at - (now_ms - r.t0));
        r.host_writes(unhex(bytes));
        for (int k = 0; k < 4; ++k) r.pass();
      }
      r.runs(600);
      std::cin >> m;
      CHECK((int)r.commands.size() == m);
      for (int i = 0; i < m; ++i) {
        int request, opcode; std::cin >> request >> opcode >> body;
        if (i < (int)r.commands.size()) CHECK((r.commands[i] == Command{ request, opcode, unhex(body), 0 }));
      }
      if (!r.commands.empty()) CHECK(r.commands.back().at_ms <= last_by);
      ++sequences;
    }
    context.clear();
  }
}

// ---- the faults of the framing before 2026-12-31, gone ----
// A command cut anywhere, then a Stop at any time: the Stop runs, the cut command does not.
static void test_cut_command_then_stop() {
  for (size_t cut = 1; cut < kAllOn3.size(); ++cut)
    for (uint32_t gap : { 0u, 1u, 100u, 250u, 2000u }) {
      context = "cut " + std::to_string(cut) + " gap " + std::to_string(gap);
      Rig r;
      r.host_writes(head(kAllOn3, cut)); r.pass(); r.runs(gap);
      const uint32_t at = now_ms - r.t0;
      r.host_writes(kStop); r.pass(); r.runs(400);
      CHECK(r.ran_only(kStop));
      CHECK(!r.commands.empty() && r.commands[0].at_ms <= at + FrameLink::kGiveUpMs + 1);
    }
  context.clear();
}
// The same when the main loop was held up in between and reads both at once.
static void test_held_up_loop() {
  for (size_t cut = 1; cut < kAllOn3.size(); ++cut) {
    context = "held up, cut " + std::to_string(cut);
    Rig r;
    r.host_writes(head(kAllOn3, cut)); r.pass(); r.held_up(5000);
    r.host_writes(kStop); r.pass(); r.runs(400);
    CHECK(r.ran_only(kStop));
  }
  context = "a whole stream frame whose rest waits in the USB buffers";
  Rig r;
  r.host_writes(head(kStream, 512)); r.pass(); r.held_up(3000);
  r.host_writes(Bytes(kStream.begin() + 512, kStream.begin() + 4600)); r.pass(); r.held_up(3000);
  r.host_writes(Bytes(kStream.begin() + 4600, kStream.end())); r.pass();
  CHECK(r.ran_only(kStream));
  // A loop that is slow in every pass still gives a cut frame up.
  context = "every pass takes 100 ms";
  Rig s;
  s.host_writes(head(kStream, 1000)); s.pass();
  s.host_writes(kStop);
  for (int i = 0; i < 20; ++i) { s.held_up(100); s.pass(); }
  CHECK(s.ran_only(kStop));
  CHECK(!s.commands.empty() && s.commands[0].at_ms <= 1400);
  context.clear();
}
// A host that repeats Stop faster than the time-out is heard (each Stop used to restart the clock).
static void test_repeated_stop() {
  Rig r;
  r.host_writes(head(kStream, 1000)); r.pass();
  for (int i = 0; i < 10; ++i) { r.runs(100); r.host_writes(kStop); r.pass(); }
  r.runs(100);
  CHECK(r.commands.size() == 10);
  CHECK(!r.commands.empty() && r.commands[0].at_ms <= 252);
}
// Every single wrong bit of a frame, and every lost or doubled byte: nothing runs but the Stop behind it.
static void test_damaged_frames() {
  for (size_t i = 0; i < kAllOn3.size(); ++i) {
    for (int bit = 0; bit < 8; ++bit) {
      Bytes f = kAllOn3; f[i] ^= (uint8_t)(1 << bit);
      Rig r; r.host_writes(f + kStop); r.runs(300); CHECK(r.ran_only(kStop));
    }
    Bytes lost = kAllOn3;   lost.erase(lost.begin() + (long)i);
    Bytes twice = kAllOn3;  twice.insert(twice.begin() + (long)i, twice[i]);
    Rig a; a.host_writes(lost + kStop);  a.runs(300); CHECK(a.ran_only(kStop));
    Rig b; b.host_writes(twice + kStop); b.runs(300);
    // A doubled first or last byte leaves the frame whole, with one byte outside it: it runs, once.
    CHECK(i == 0 || i + 1 == kAllOn3.size() ? b.commands.size() == 2 : b.ran_only(kStop));
  }
}
// Each start has its own 250 ms: a good frame that comes in two pieces behind a broken start is not
// given up with it.
static void test_two_pieces_behind_a_cut_command() {
  Rig r;
  r.host_writes(head(kAllOn3, 5)); r.pass(); r.runs(200);
  r.host_writes(head(kStream, 4000)); r.pass(); r.runs(60);
  r.host_writes(Bytes(kStream.begin() + 4000, kStream.end())); r.pass(); r.runs(5);
  CHECK(r.ran_only(kStream));
  // Bytes that trickle in, one read each: more reads than the parser keeps apart.
  Rig s;
  s.host_writes(head(kAllOn3, 5)); s.pass(); s.runs(100);
  for (size_t i = 0; i < 100; ++i) { s.host_writes({ kStream[i] }); s.pass(); s.runs(1); }
  s.runs(100);
  s.host_writes(Bytes(kStream.begin() + 100, kStream.end())); s.pass(); s.runs(5);
  CHECK(s.ran_only(kStream));
  s.host_writes(head(kStream, 100)); s.pass(); s.runs(20); s.host_writes(kStop); s.pass(); s.runs(260);
  CHECK(s.commands.size() == 2 && s.commands[1].opcode == AC::STOP_DISPLAY_CMD);
}
// A frame whose check sum ends in the marker's value, cut before that byte: the marker of the next
// frame completes it. Both run, in the order the host wrote them.
static void test_frame_ending_in_the_marker() {
  const Bytes on = frame(149, AC::ALL_ON_CMD, { 3 });
  CHECK(on.back() == 0xF5);
  for (uint32_t gap : { 0u, 1u, 100u, 249u, 300u, 2000u }) {
    context = "gap " + std::to_string(gap);
    Rig r; r.host_writes(head(on, on.size() - 1)); r.pass(); r.runs(gap);
    r.host_writes(kStop); r.pass(); r.runs(5);
    CHECK(r.commands.size() == (gap < 250 ? 2u : 1u) && r.commands.back().opcode == AC::STOP_DISPLAY_CMD);
    // The whole frame, then a Stop at once or later: nothing waits, nothing is dropped.
    Rig w; w.host_writes(on); if (gap) { w.pass(); w.runs(gap); }
    w.host_writes(kStop); w.pass(); w.pass(); w.runs(1);
    CHECK(w.commands.size() == 2 && w.commands[1].at_ms <= gap + 1 && w.sm->rxCounters().dropped == 0);
    // The largest frame behind it, in one read and in single bytes.
    Rig b; b.host_writes(head(on, on.size() - 1)); b.pass(); b.host_writes(kStream); b.runs(5);
    CHECK(b.commands.size() == 2 && b.commands[1].opcode == AC::STREAM_FRAME_CMD);
    Rig c; c.host_writes(head(on, on.size() - 1));
    for (uint8_t x : kStop) { c.host_writes({ x }); c.pass(); }
    c.runs(2);
    CHECK(c.commands.size() == 2 && c.commands[1].opcode == AC::STOP_DISPLAY_CMD);
  }
  context.clear();
}
// Random pixels cut anywhere, then a Stop: never a command out of the pixels.
static void test_random_input() {
  std::mt19937 rng(1);
  uint32_t worst = 0;
  for (int trial = 0; trial < 300; ++trial) {
    Bytes body(8124); for (auto &b : body) b = (uint8_t)rng();
    if (trial % 3 == 0) for (size_t i = 0; i < body.size(); i += 3) body[i] = 0xF5;   // many false starts
    Rig r;
    r.host_writes(head(frame(10, AC::STREAM_FRAME_CMD, body), 1 + rng() % 8000)); r.pass(); r.runs(20);
    const uint32_t at = now_ms - r.t0;
    r.host_writes(kStop); r.pass(); r.runs(300);
    CHECK(r.ran_only(kStop));
    if (!r.commands.empty() && r.commands[0].at_ms - at > worst) worst = r.commands[0].at_ms - at;
  }
  CHECK(worst <= FrameLink::kGiveUpMs + 1);
  Rig r;
  for (int i = 0; i < 1000; ++i) { Bytes b(4096); for (auto &x : b) x = (uint8_t)rng(); r.host_writes(b); r.pass(); r.runs(1); }
  r.runs(300);
  CHECK(r.commands.empty());
  CHECK(r.sm->rxCounters().dropped >= 1000u * 4096u - 8200u);
  CHECK(drop_records > 0 && drop_records <= 1300 / 250 + 2);   // bounded, however much is dropped
}

// ---- limits ----
static void test_limits() {
  Rig r; r.answer = true;
  r.host_writes(kStream); r.runs(2);                                   // the largest frame
  r.host_writes(frame(3, 0x83, Bytes(66, 1))); r.runs(2);              // the longest short command (N 67)
  CHECK(r.commands.size() == 2);
  usb_tx.clear();
  r.host_writes(frame(4, 0x83, Bytes(67, 1))); r.runs(2);              // one more: status 1, not run
  CHECK(r.commands.size() == 2 && usb_tx.size() > 6 && usb_tx[3] == 4 && usb_tx[4] == 0x83 && usb_tx[5] == 1);
  usb_tx.clear();
  r.host_writes(frame(0, AC::STOP_DISPLAY_CMD)); r.runs(300);          // request number 0: not run, no reply
  CHECK(r.commands.size() == 2 && usb_tx.empty());
  CHECK(r.sm->refused() == 2 && r.sm->framesRun() == 2);
  r.host_writes(frame(5, AC::UPLOAD_CHUNK_CMD, Bytes(4100, 2))); r.runs(2);
  CHECK(r.commands.size() == 3);
}

// ---- one reply at a time ----
static void test_reply_before_the_next_command() {
  Rig r; r.answer = true;
  tx_room = 0;                                      // the host does not read
  r.host_writes(frame(1, 0x1E) + frame(2, 0x17) + kStop); r.runs(500);
  CHECK(r.commands.size() == 1 && usb_tx.empty());  // the Stop waits as well
  tx_room = 6144; r.runs(3);
  CHECK(r.commands.size() == 3);
  CHECK(usb_tx == frame(1, 0x1E, { 0 }) + frame(2, 0x17, { 0 }) + frame(9, AC::STOP_DISPLAY_CMD, { 0 }));
  CHECK(r.sm->repliesSent() == 3);
}
// A reply that comes later than its command keeps the command's request number.
static void test_late_reply() {
  Rig r; r.answer = true;
  r.host_writes(frame(0x21, 0xB1) + kStop);
  r.sm->serviceUsb(); CHECK(r.sm->hasCommand());
  r.sm->startCommand(); r.sm->commandConsumed();    // its reply is owed
  r.sm->serviceUsb();                               // the Stop is read and waits
  r.sm->sendResponse(0xB1, 0, "x");
  r.sm->flushResponses();
  CHECK(usb_tx == frame(0x21, 0xB1, { 0, 'x' }));
}

static void test_debug_text() {
  usb_tx.clear(); tx_room = 6144;
  g_dbg_on = false; DBG_PRINTF("muted\n"); CHECK(usb_tx.empty());
  g_dbg_on = true;  DBG_PRINTF("value %d\n", 5);
  const std::string text = "[" + std::to_string(now_ms) + "] value 5";
  CHECK(usb_tx == frame(0, 1, Bytes(text.begin(), text.end())));
  usb_tx.clear(); DBG_PRINTF("%s", std::string(500, 'a').c_str()); CHECK(usb_tx.size() == 160 + 7);
  usb_tx.clear(); { DebugLines d; for (const char *p = "one\ntwo"; *p; ++p) d.write((uint8_t)*p); }
  CHECK(usb_tx == frame(0, 1, { 'o', 'n', 'e' }) + frame(0, 1, { 't', 'w', 'o' }));
  usb_tx.clear(); { DebugLines d; for (int i = 0; i < 170; ++i) d.write((uint8_t)'b'); }   // cut into two lines
  CHECK(usb_tx == frame(0, 1, Bytes(160, 'b')) + frame(0, 1, Bytes(10, 'b')));
  usb_tx.clear(); tx_room = 10; DBG_PRINTF("no room"); CHECK(usb_tx.empty());   // dropped, never waits
}
volatile bool g_dbg_on = false;

int main() {
  int frames = 0, sequences = 0;
  test_vectors(frames, sequences);
  test_cut_command_then_stop();
  test_held_up_loop();
  test_repeated_stop();
  test_damaged_frames();
  test_two_pieces_behind_a_cut_command();
  test_frame_ending_in_the_marker();
  test_random_input();
  test_limits();
  test_reply_before_the_next_command();
  test_late_reply();
  test_debug_text();
  if (failures == 0) std::printf("ok %d frames %d sequences\n", frames, sequences);
  return failures ? 1 : 0;
}
