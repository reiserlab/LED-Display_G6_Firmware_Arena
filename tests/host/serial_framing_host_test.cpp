// Host build of the host link: src/SerialManager.cpp and src/FrameLink.h themselves, compiled
// on the computer with a fake clock and a fake USB port, driven by
// tests/test_serial_framing_host.py. That test writes the wire-format vectors
// (tests/data/host_link_vectors.json) to standard input, one per line:
//
//   in  <request> <opcode> <body> <frame>          a frame a host sends
//   out <request> <opcode> <body> <frame>          a frame the controller sends
//   seq <last_by_ms> <n> n x <ms> <bytes> <m> m x <request> <opcode> <body>
//
// (bytes in hex, "-" for none; the body is before the escaping, the frame is on the wire). Each check prints nothing; a failed check prints its line and
// makes the exit status 1.
//
// What it does not show: what the command code does with a command, and anything about the USB
// interrupt: the three instructions that mask it are removed.
#include <algorithm>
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
static bool tx_fills = false;           // written bytes take room, as when the host does not read
static bool usb_gone = false;
size_t HostSerial::write(const uint8_t *buf, size_t len) {
  if (usb_gone) return 0;
  usb_tx.insert(usb_tx.end(), buf, buf + len);
  if (tx_fills) tx_room -= (int)len;
  return len;
}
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

volatile bool g_dbg_on = false;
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
static Bytes escaped(const Bytes &b) {
  Bytes f = { 0xF5 };
  for (uint8_t x : b) { if (x == 0xF5 || x == 0xF6) { f.push_back(0xF6); f.push_back(x == 0xF5 ? 1 : 2); } else f.push_back(x); }
  return f;
}
static Bytes frame(int request, int opcode, const Bytes &body = {}) {
  const size_t n = 1 + body.size();
  Bytes f = { (uint8_t)n, (uint8_t)(n >> 8), (uint8_t)request, (uint8_t)opcode };
  f.insert(f.end(), body.begin(), body.end());
  const uint16_t c = crc_bitwise(f.data(), f.size());
  f.push_back((uint8_t)c); f.push_back((uint8_t)(c >> 8));
  return escaped(f);
}
static Bytes operator+(Bytes a, const Bytes &b) { a.insert(a.end(), b.begin(), b.end()); return a; }
static Bytes head(const Bytes &b, size_t n) { return Bytes(b.begin(), b.begin() + n); }

// ---- a controller's serial side and a host ----
struct Rig {
  SerialManager *sm = new SerialManager();   // about 12 kB: not on the stack
  std::vector<Command> commands;             // every command handed over, in order
  bool answer = false;                       // the command code answers every command (status 0, no payload)
  uint32_t t0 = now_ms;
  Rig() { usb_rx.clear(); usb_tx.clear(); drop_records = 0; tx_room = 6144; tx_fills = usb_gone = false; }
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
static const Bytes kWorst  = frame(7, AC::STREAM_FRAME_CMD, Bytes(8124, 0xF5));   // twice as long on the wire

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
        for (size_t cap : { (size_t)2, (size_t)3, (size_t)512 }) {   // in pieces of any size
          Bytes wire; size_t at = 0;
          while (at < n) { uint8_t piece[512]; const size_t k = FrameLink::escape(out, n, at, piece, cap); CHECK(k > 0 && k <= cap); wire.insert(wire.end(), piece, piece + k); }
          CHECK(wire == f);
        }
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
// A command cut anywhere, then a Stop at any time: the Stop runs at once, the cut command does not.
static void test_cut_command_then_stop() {
  const Bytes on149 = frame(149, AC::ALL_ON_CMD, { 3 });   // its check sum ends in F5
  for (const Bytes &on : { kAllOn3, on149 })
    for (size_t cut = 1; cut < on.size(); ++cut)
      for (uint32_t gap : { 0u, 1u, 100u, 5000u }) {
        context = "cut " + std::to_string(cut) + " gap " + std::to_string(gap);
        Rig r;
        r.host_writes(head(on, cut)); if (gap) { r.pass(); r.runs(gap); }
        const uint32_t at = now_ms - r.t0;
        r.host_writes(kStop); r.pass();
        CHECK(r.ran_only(kStop) && r.commands[0].at_ms == at);
        CHECK(r.sm->rxCounters().unfinished == 1 && r.sm->rxCounters().bad == 0 && r.sm->rxCounters().dropped == cut);
      }
  context.clear();
}
// Pieces of any size, any time apart: the whole frame runs.
static void test_pieces() {
  for (const Bytes &f : { kStream, kWorst })
    for (size_t piece : { (size_t)1, (size_t)511, (size_t)1025, (size_t)5000 }) {
      Rig r;
      for (size_t at = 0; at < f.size(); at += piece) {
        r.host_writes(Bytes(f.begin() + (long)at, f.begin() + (long)std::min(at + piece, f.size())));
        now_ms += 700; r.pass();
      }
      for (int i = 0; i < 4; ++i) r.pass();
      CHECK(r.ran_only(f) && r.sm->rxCounters().dropped == 0);
    }
}
// One pass takes a bounded number of bytes, and a frame of the largest size in at most two.
static void test_work_of_one_pass() {
  Rig r;
  r.host_writes(Bytes(100000, 0xF5)); r.pass();
  CHECK(usb_rx.size() >= 100000 - 2 * 8131 - 1024);
  Rig w; w.host_writes(kWorst); w.pass(); w.pass(); CHECK(w.ran_only(kWorst));
}
// Every single wrong bit of a frame, and every lost or doubled byte: nothing runs but the Stop behind it.
static void test_damaged_frames() {
  for (size_t i = 0; i < kAllOn3.size(); ++i) {
    for (int bit = 0; bit < 8; ++bit) {
      Bytes f = kAllOn3; f[i] ^= (uint8_t)(1 << bit);
      Rig r; r.host_writes(f + kStop); r.runs(3); CHECK(r.ran_only(kStop));
    }
    Bytes lost = kAllOn3;   lost.erase(lost.begin() + (long)i);
    Bytes twice = kAllOn3;  twice.insert(twice.begin() + (long)i, twice[i]);
    Rig a; a.host_writes(lost + kStop);  a.runs(3); CHECK(a.ran_only(kStop));
    Rig b; b.host_writes(twice + kStop); b.runs(3);
    // A doubled first or last byte leaves the frame whole: it runs, once.
    CHECK(i == 0 || i + 1 == kAllOn3.size() ? b.commands.size() == 2 : b.ran_only(kStop));
  }
}
// A file or a picture can hold the bytes of whole frames. Cut or damaged at any place, none of them runs.
static void test_a_frame_inside_a_body() {
  const Bytes inner = kAllOn3 + kStop + kAllOn3;
  const Bytes f = frame(5, AC::UPLOAD_CHUNK_CMD, Bytes{ 0, 0, 0, 0 } + inner);
  for (size_t cut = 1; cut < f.size(); ++cut) {
    Rig r; r.host_writes(head(f, cut) + kStop); r.runs(3); CHECK(r.ran_only(kStop));
  }
  for (size_t i = 1; i < f.size(); ++i)
    for (int bit = 0; bit < 8; ++bit) {
      Bytes d = f; d[i] ^= (uint8_t)(1 << bit);
      Rig r; r.host_writes(d + kStop); r.runs(3); CHECK(r.ran_only(kStop));
    }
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
    r.host_writes(kStop); r.pass();
    CHECK(r.ran_only(kStop));
    if (!r.commands.empty() && r.commands[0].at_ms - at > worst) worst = r.commands[0].at_ms - at;
  }
  CHECK(worst == 0);
  Rig r;
  for (int i = 0; i < 1000; ++i) { Bytes b(4096); for (auto &x : b) x = (uint8_t)rng(); r.host_writes(b); r.pass(); r.runs(1); }
  r.runs(300);
  CHECK(r.commands.empty());   // by chance one could run (see README.md): not with this seed
  r.host_writes(kStop); r.pass(); CHECK(r.ran_only(kStop));
  CHECK(r.sm->rxCounters().dropped == 1000u * 4096u);
  CHECK(drop_records > 0 && drop_records <= 1300 / 250 + 2);   // bounded, however much is dropped
}

// ---- limits ----
static void test_limits() {
  Rig r; r.answer = true;
  r.host_writes(kStream); r.runs(2);                                   // the largest frame
  r.host_writes(frame(3, 0xB1, Bytes(254, 1))); r.runs(2);             // the longest short command (N 255)
  CHECK(r.commands.size() == 2);
  usb_tx.clear();
  r.host_writes(frame(4, 0xB1, Bytes(255, 1))); r.runs(2);             // one more: status 1, not run
  CHECK(r.commands.size() == 2 && usb_tx.size() > 6 && usb_tx[3] == 4 && usb_tx[4] == 0xB1 && usb_tx[5] == 1);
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
  tx_room = 0;                                      // the host does not read for a moment
  r.host_writes(frame(1, 0x1E) + frame(2, 0x17) + kStop); r.runs(900);
  CHECK(r.commands.size() == 1 && usb_tx.empty());  // the Stop waits as well
  tx_room = 6144; r.runs(3);
  CHECK(r.commands.size() == 3);
  CHECK(usb_tx == frame(1, 0x1E, { 0 }) + frame(2, 0x17, { 0 }) + frame(9, AC::STOP_DISPLAY_CMD, { 0 }));
  CHECK(r.sm->repliesSent() == 3 && r.sm->repliesDropped() == 0);
}
// A host that never reads: its Stop runs after 1 s, behind any number of other commands.
static void test_a_host_that_does_not_read() {
  Rig r; r.answer = true; tx_room = 0;
  Bytes many; for (int i = 0; i < 100; ++i) many = many + frame(1 + i, 0x1E);
  r.host_writes(many + kStop); r.runs(999);
  CHECK(r.commands.size() == 1);
  r.runs(60);
  CHECK(r.commands.size() == 101 && r.commands.back().opcode == AC::STOP_DISPLAY_CMD);
  CHECK(r.sm->repliesDropped() == 101 && usb_tx.empty());
  // It reads again: replies go out, and the next one that waits has its whole second.
  tx_room = 6144; r.host_writes(kStop); r.runs(3);
  CHECK(usb_tx == frame(9, AC::STOP_DISPLAY_CMD, { 0 }));
  tx_room = 0; usb_tx.clear(); r.host_writes(kStop); r.runs(900);
  CHECK(r.sm->repliesDropped() == 101); tx_room = 6144; r.runs(2);
  CHECK(usb_tx == frame(9, AC::STOP_DISPLAY_CMD, { 0 }) && r.sm->repliesDropped() == 101);
}
// The largest reply, every byte escaped, is larger than the USB buffers: it goes in pieces, as they empty.
static void test_a_reply_in_pieces() {
  const Bytes payload(4108, 0xF5);
  Bytes body = { 0 }; body.insert(body.end(), payload.begin(), payload.end());
  Rig r; r.answer = true; tx_fills = true;
  r.host_writes(frame(3, 0x8C) + kStop); r.sm->serviceUsb(); r.sm->startCommand();
  r.sm->sendResponse(0x8C, 0, payload.data(), payload.size()); r.sm->commandConsumed();
  r.sm->flushResponses(); CHECK(usb_tx.size() == 6143 || usb_tx.size() == 6144);
  r.runs(900); CHECK(r.commands.empty());
  g_dbg_on = true; tx_room = 6144; const size_t so_far = usb_tx.size();
  DBG_PRINTF("not in the middle of a reply"); CHECK(usb_tx.size() == so_far); g_dbg_on = false;
  r.runs(2);
  CHECK(usb_tx == frame(3, 0x8C, body) + frame(9, AC::STOP_DISPLAY_CMD, { 0 }) && r.sm->repliesDropped() == 0);
  // Given up half way: what follows starts with its own marker.
  Rig c; c.answer = true; tx_fills = true;
  c.host_writes(frame(3, 0x8C) + kStop); c.sm->serviceUsb(); c.sm->startCommand();
  c.sm->sendResponse(0x8C, 0, payload.data(), payload.size()); c.sm->commandConsumed();
  c.runs(1005); CHECK(c.commands.size() == 1 && c.sm->repliesDropped() == 2);
  tx_room = 6144; c.host_writes(kStop); c.runs(2);
  const Bytes last = frame(9, AC::STOP_DISPLAY_CMD, { 0 });
  CHECK(usb_tx == head(frame(3, 0x8C, body), usb_tx.size() - last.size()) + last);
  // A host that reads, but too slowly: the Stop does not wait for the end of the reply.
  Rig s; s.answer = true; tx_fills = true;
  s.host_writes(frame(3, 0x8C) + kStop); s.sm->serviceUsb(); s.sm->startCommand();
  s.sm->sendResponse(0x8C, 0, payload.data(), payload.size()); s.sm->commandConsumed();
  for (int i = 0; i < 12 && s.commands.empty(); ++i) { tx_room += 50; s.runs(100); }
  CHECK(s.commands.size() == 1 && s.commands[0].at_ms <= 1001);
  // USB went away: nothing waits.
  Rig g; g.answer = true; usb_gone = true; g.host_writes(kStop + kStop); g.runs(2);
  CHECK(g.commands.size() == 2 && g.sm->repliesDropped() == 2 && g.sm->repliesSent() == 0);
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

// README "One reply at a time": a command that runs gets at most one reply, a dropped reply is never sent
// later, and replies leave in the order of the commands. Shown over more than 255 commands, so that the numbers
// come again, all with one opcode, with replies made at once or later (as serviceI2c() does) and a host that
// stops reading for up to 1.5 s. The payload starts with the count of the command, which tells copies apart.
static void test_one_reply_each_in_order() {
  std::mt19937 rnd(5);
  Rig r; tx_fills = true;
  constexpr uint32_t n = 3000;
  for (uint32_t i = 0; i < n; ++i) r.host_writes(frame(1 + i % 255, 0x1E, { (uint8_t)i, (uint8_t)(i >> 8) }));
  uint32_t ran = 0, reads_at = 0, owed_until = 0;
  bool owed = false;
  Bytes reply;
  std::vector<Bytes> sent;   // the replies counted as sent, in order, as they must be on the wire
  for (uint32_t end = now_ms + 3000000; now_ms < end && (ran < n || owed || r.sm->lastResponseStatus() != 0xFF); ++now_ms) {
    if (now_ms >= reads_at) { tx_room = 6144; if (rnd() % 8 == 0) reads_at = now_ms + rnd() % 1500; }
    r.sm->serviceUsb();
    if (!owed && r.sm->hasCommand()) {
      const ParsedCommand &c = r.sm->command();
      r.sm->startCommand(); ++ran;
      reply.assign(c.body, c.body + 2);
      reply.resize(2 + rnd() % 4000, 0xF5);
      owed = true; owed_until = now_ms + (rnd() % 4 ? 0 : rnd() % 30);
      r.sm->commandConsumed();
    }
    if (owed && now_ms >= owed_until) { r.sm->sendResponse(0x1E, 0, reply.data(), reply.size()); owed = false; }
    const uint32_t before = r.sm->repliesSent();
    r.sm->flushResponses();
    if (r.sm->repliesSent() != before) {
      Bytes body = { 0 }; body.insert(body.end(), reply.begin(), reply.end());
      sent.push_back(frame(1 + (ran - 1) % 255, 0x1E, body));
    }
  }
  // What the host makes of it: whole frames with the right check sum. A reply dropped half way is none.
  std::vector<Bytes> got;
  for (size_t at = 0; at < usb_tx.size(); ) {
    size_t next = at + 1;
    while (next < usb_tx.size() && usb_tx[next] != 0xF5) ++next;
    const Bytes wire(usb_tx.begin() + (long)at, usb_tx.begin() + (long)next);
    Bytes f; bool good = wire[0] == 0xF5;
    for (size_t i = 1; i < wire.size() && good; ++i) {
      if (wire[i] != 0xF6) { f.push_back(wire[i]); continue; }
      good = ++i < wire.size() && (wire[i] == 1 || wire[i] == 2);
      if (good) f.push_back(wire[i] == 1 ? 0xF5 : 0xF6);
    }
    at = next;
    if (good && f.size() >= 7 && f.size() == (size_t)(f[0] | f[1] << 8) + 5
        && crc_bitwise(f.data(), f.size() - 2) == (f[f.size() - 2] | f[f.size() - 1] << 8)) got.push_back(wire);
  }
  CHECK(got == sent);   // each once, whole, in order, and none of a dropped one
  CHECK(ran == n && sent.size() == r.sm->repliesSent() && sent.size() + r.sm->repliesDropped() == n);
  CHECK(sent.size() > 255 && r.sm->repliesDropped() > 0);   // both happened
}

static void test_debug_text() {
  usb_tx.clear(); tx_room = 6144; tx_fills = usb_gone = false;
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

int main() {
  int frames = 0, sequences = 0;
  test_vectors(frames, sequences);
  test_cut_command_then_stop();
  test_pieces();
  test_work_of_one_pass();
  test_damaged_frames();
  test_a_frame_inside_a_body();
  test_random_input();
  test_limits();
  test_reply_before_the_next_command();
  test_a_host_that_does_not_read();
  test_a_reply_in_pieces();
  test_late_reply();
  test_one_reply_each_in_order();
  test_debug_text();
  if (failures == 0) std::printf("ok %d frames %d sequences\n", frames, sequences);
  return failures ? 1 : 0;
}
