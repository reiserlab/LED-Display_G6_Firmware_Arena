// Host build of the USB serial framing: src/SerialManager.cpp itself, compiled on the host
// with a fake clock and a fake USB port, driven by tests/test_serial_framing_host.py. Each
// check prints nothing; a failed check prints the line and makes the exit status 1.
//
// What it is for: the receive recovery (a command left unfinished, SerialManager.h) and the
// KNOWN FAULT that goes with it (README.md, "A command left unfinished takes the next
// bytes"). The tests named known_fault_* describe what the firmware does today, not what it
// should do: a fix of the framing changes them, and that is their purpose.
//
// What it does not show: what the command code then does with the bytes. That part was run
// on the simulated controller (the firmware's command code built for the host, branch
// claude/one-simulator-trial) on 2026-12-31 and is written down in the README. Nor does it
// show anything about the USB interrupt: the three instructions that mask it are removed.
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <initializer_list>
#include <vector>

#include "Arduino.h"

// ---- the fakes: clock, USB serial port, health and telemetry hooks ----
static uint32_t now_ms = 1000;
uint32_t millis() { return now_ms; }

static std::deque<uint8_t> usb_rx;      // bytes the host has written, not yet read by the firmware
static std::vector<uint8_t> usb_tx;     // bytes the firmware has written to the host
HostSerial Serial;
int HostSerial::available() { return (int)usb_rx.size(); }
int HostSerial::availableForWrite() { return 4096; }
size_t HostSerial::write(const uint8_t *buf, size_t len) { usb_tx.insert(usb_tx.end(), buf, buf + len); return len; }
extern "C" int usb_serial_read(void *buffer, uint32_t size) {
  uint32_t n = 0;
  while (n < size && !usb_rx.empty()) { static_cast<uint8_t *>(buffer)[n++] = usb_rx.front(); usb_rx.pop_front(); }
  return (int)n;
}

// The firmware's own headers first, so that the two macros below reach only the text of
// SerialManager.cpp. That file masks the USB interrupt with three ARM instructions
// (`__asm__ volatile("...")`), which no host compiler accepts; they do nothing here.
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

static std::vector<uint16_t> drops;   // first byte of each input the firmware dropped (record 0xED)
namespace Telemetry {
void state(uint8_t kind, uint8_t code, uint16_t arg) {
  if (kind == ST_TELEMETRY && code == 0xED) drops.push_back(arg);
}
}  // namespace Telemetry

static int failures = 0;
#define CHECK(cond) do { if (!(cond)) { std::printf("FAILED line %d: %s\n", __LINE__, #cond); ++failures; } } while (0)

// ---- a controller's serial side and a host ----
using Bytes = std::vector<uint8_t>;
struct Rig {
  SerialManager *sm = new SerialManager();   // about 12 kB: not on the stack
  std::vector<Bytes> commands;               // every command the parser handed over, in order
  bool busy = false;                         // the command code keeps the last command pending
  Rig() { usb_rx.clear(); usb_tx.clear(); drops.clear(); }
  // The command code is not part of this build and nothing here answers a command, so every
  // byte sent to the host would come from the framing itself. It sends none: a dropped
  // command and discarded input get no reply (a framed reply could land in a file download).
  ~Rig() { CHECK(usb_tx.empty()); delete sm; }
  Rig(const Rig &) = delete;
  Rig &operator=(const Rig &) = delete;

  void host_writes(std::initializer_list<uint8_t> bytes) { usb_rx.insert(usb_rx.end(), bytes.begin(), bytes.end()); }
  // One pass of the main loop: read, parse, run (here: note and release) a command, send.
  void pass() {
    sm->serviceUsb();
    if (sm->hasCommand() && !busy) {
      const ParsedCommand &c = sm->command();
      commands.emplace_back(c.data, c.data + c.data_len);
      CHECK(c.data_len < 2 || c.cmd == c.data[1]);   // short commands: the opcode is the second byte
      CHECK(!c.is_stream && !c.is_bulk);             // and they go to the short-command code
      sm->commandConsumed();
    }
    sm->flushResponses();
  }
  // The main loop runs freely for `ms`: one pass every millisecond.
  void runs(uint32_t ms) { for (uint32_t i = 0; i < ms; ++i) { ++now_ms; pass(); } }
  // The main loop is held up for `ms` (a panel scan, a card write): time passes, nothing is read.
  void held_up(uint32_t ms) { now_ms += ms; }
};

static const Bytes kStop   = { 0x01, AC::STOP_DISPLAY_CMD };
static const Bytes kAllOn1 = { 0x02, AC::ALL_ON_CMD, 0x01 };   // all on at range 1 (0 = full, 6 = dimmest)

// Whole commands arrive as they were written.
static void test_whole_commands() {
  Rig r;
  r.host_writes({ 0x01, 0x30 });
  r.runs(5);
  r.host_writes({ 0x02, 0xFF, 0x03, 0x01, 0x1E });   // two commands in one write
  r.runs(5);
  CHECK(r.commands.size() == 3);
  if (r.commands.size() == 3) {
    CHECK(r.commands[0] == kStop);
    CHECK(r.commands[1] == (Bytes{ 0x02, 0xFF, 0x03 }));
    CHECK(r.commands[2] == (Bytes{ 0x01, 0x1E }));
  }
  CHECK(r.sm->resyncCount() == 0 && drops.empty());
}

// The recovery as designed: a command left unfinished is dropped once more than 250 ms have
// passed since its last byte was read, with no reply, and counted. A Stop written after that
// (and after the 20 ms of discarding) is taken.
static void test_unfinished_command_is_dropped_after_the_timeout() {
  for (uint32_t wait_ms : { 300u, 350u, 1000u }) {
    Rig r;
    r.host_writes({ 0x02, 0xFF });   // all on, the range byte never comes
    r.runs(wait_ms);
    CHECK(r.commands.empty());
    CHECK(r.sm->resyncCount() == 1);
    CHECK(drops.size() == 1 && drops[0] == 0x02);
    r.host_writes({ 0x01, 0x30 });
    r.runs(5);
    CHECK(r.commands.size() == 1 && r.commands[0] == kStop);
  }
}

// The numbers of the recovery: no drop at 250 ms, the drop at 251 ms, then input is discarded
// until 20 ms have passed with no byte. A byte in that time starts the 20 ms again.
static void test_timeout_and_discard_boundaries() {
  {
    Rig r;
    r.host_writes({ 0x02, 0xFF });
    r.runs(1);                           // read at this pass
    r.runs(250);
    CHECK(r.sm->resyncCount() == 0);     // 250 ms after the read: still waiting
    r.runs(1);
    CHECK(r.sm->resyncCount() == 1);     // 251 ms: dropped
    r.runs(19);
    r.host_writes({ 0x01, 0x30 });       // read at the pass 20 ms after the drop: discarded
    r.runs(40);
    CHECK(r.commands.empty());
  }
  {
    Rig r;
    r.host_writes({ 0x02, 0xFF });
    r.runs(252);                         // dropped at the last pass
    r.runs(20);                          // 20 ms with no byte: the discarding ends
    r.host_writes({ 0x01, 0x30 });
    r.runs(5);
    CHECK(r.commands.size() == 1 && r.commands[0] == kStop);
  }
  {
    Rig r;
    r.host_writes({ 0x02, 0xFF });
    r.runs(252);
    r.runs(10);
    r.host_writes({ 0x55 });             // a byte during the discarding: the 20 ms start again
    r.runs(15);
    r.host_writes({ 0x01, 0x30 });       // 25 ms after the drop, 15 ms after that byte: discarded
    r.runs(40);
    CHECK(r.commands.empty());
    CHECK(r.sm->resyncCount() == 1);
  }
}

// KNOWN FAULT (README.md): a Stop written before the 250 ms have passed is not a Stop. Its
// first byte, the length 0x01, becomes the missing range byte: all on at range 1. Its second
// byte, 0x30, is left over as the length byte of a command of 48 bytes.
static void test_known_fault_stop_completes_the_unfinished_command() {
  for (uint32_t gap_ms : { 1u, 100u, 250u }) {
    Rig r;
    r.host_writes({ 0x02, 0xFF });
    r.runs(1);                        // the firmware has read the part
    r.runs(gap_ms - 1);
    r.host_writes({ 0x01, 0x30 });    // the host gives up and cleans up
    r.runs(5);
    CHECK(r.commands.size() == 1 && r.commands[0] == kAllOn1);
    CHECK(r.sm->resyncCount() == 0);  // nothing was dropped: to the firmware this was one good command

    // The left-over 0x30 is dropped 250 ms later. Only then is a Stop a Stop.
    r.runs(300);
    CHECK(r.commands.size() == 1);
    CHECK(r.sm->resyncCount() == 1 && drops.size() == 1 && drops[0] == 0x30);
    r.host_writes({ 0x01, 0x30 });
    r.runs(5);
    CHECK(r.commands.size() == 2 && r.commands.back() == kStop);
  }
}

// KNOWN FAULT, what follows: commands a host writes while the left-over 0x30 waits are its
// payload. A host that repeats Stop every 100 ms gets no reply 23 times; the 24th Stop
// completes a command of 49 bytes whose opcode byte is 0x01, the restart.
static void test_known_fault_later_commands_are_swallowed() {
  Rig r;
  r.host_writes({ 0x02, 0xFF });
  r.runs(100);
  r.host_writes({ 0x01, 0x30 });
  r.runs(100);
  CHECK(r.commands.size() == 1 && r.commands[0] == kAllOn1);
  for (int i = 1; i <= 23; ++i) {
    r.host_writes({ 0x01, 0x30 });
    r.runs(100);
    CHECK(r.commands.size() == 1);   // no command, so no reply and no Stop
  }
  r.host_writes({ 0x01, 0x30 });
  r.runs(5);
  CHECK(r.commands.size() == 2);
  if (r.commands.size() == 2) {
    const Bytes &c = r.commands[1];
    CHECK(c.size() == 49 && c[0] == 0x30 && c[1] == AC::SYSTEM_RESET_CMD);
  }
  CHECK(r.sm->resyncCount() == 0);
}

// KNOWN FAULT, the shortest case: a lone length byte. The next command's length byte, 0x01
// for every command without arguments, becomes the opcode: 0x01 is the restart.
static void test_known_fault_lone_length_byte() {
  Rig r;
  r.host_writes({ 0x02 });
  r.runs(100);
  r.host_writes({ 0x01, 0x30 });
  r.runs(5);
  CHECK(r.commands.size() == 1 && r.commands[0] == (Bytes{ 0x02, AC::SYSTEM_RESET_CMD, 0x30 }));
}

// KNOWN FAULT, a Stop cut after its first byte: the next Stop completes `01 01`, a restart
// command of the right length. A length check in the restart command would not refuse it.
static void test_known_fault_stop_cut_short_then_stop() {
  Rig r;
  r.host_writes({ 0x01 });
  r.runs(100);
  r.host_writes({ 0x01, 0x30 });
  r.runs(5);
  CHECK(r.commands.size() == 1 && r.commands[0] == (Bytes{ 0x01, AC::SYSTEM_RESET_CMD }));
}

// KNOWN FAULT, why no wait of the host is a protection. The 250 ms count from the pass that
// read the last byte to a later pass that finds no new byte, not from one arrival to the
// next. While the main loop is held up, a Stop written seconds after the part is read
// together with it.
static void test_known_fault_wait_does_not_help_while_the_loop_is_held_up() {
  {
    Rig r;
    r.host_writes({ 0x02, 0xFF });
    r.runs(1);
    r.held_up(2000);
    r.host_writes({ 0x01, 0x30 });   // 2 s after the part
    r.runs(5);
    CHECK(r.commands.size() == 1 && r.commands[0] == kAllOn1);
  }
  {
    // The order inside one pass: read first, then look at the clock. Bytes that are there at
    // the pass 251 ms after the last read complete the command; an empty pass at 251 ms
    // drops it (test_timeout_and_discard_boundaries).
    Rig r;
    r.host_writes({ 0x02, 0xFF });
    r.runs(1);
    r.held_up(250);
    r.host_writes({ 0x01, 0x30 });
    r.runs(1);                       // this pass is 251 ms after the read
    CHECK(r.commands.size() == 1 && r.commands[0] == kAllOn1);
    CHECK(r.sm->resyncCount() == 0);
  }
  {
    // Two hold-ups in a row (two slow steps of a panel sweep, about 3 s each). The part is
    // written during the first and read between them; the Stop, written 5 s after the part,
    // arrives during the second.
    Rig r;
    r.host_writes({ 0x02, 0xFF });
    r.held_up(3000);
    r.runs(1);                       // the one pass between the hold-ups reads the part
    r.held_up(1999);
    r.host_writes({ 0x01, 0x30 });   // 5 s after the host wrote the part
    r.held_up(1000);
    r.runs(5);
    CHECK(r.commands.size() == 1 && r.commands[0] == kAllOn1);
    CHECK(r.sm->resyncCount() == 0);
  }
  {
    // The clock of an unfinished command also starts again when the command before it is
    // released: here the command code keeps a command pending for 2 s (a file transfer does).
    Rig r;
    r.host_writes({ 0x01, 0x1E, 0x02, 0xFF });   // a whole command and a part, in one write
    r.busy = true;
    r.runs(2000);
    r.busy = false;
    r.runs(100);
    r.host_writes({ 0x01, 0x30 });   // 2.1 s after the part was written
    r.runs(5);
    CHECK(r.commands.size() == 2 && r.commands.back() == kAllOn1);
  }
}

// Right after the drop the firmware discards input until it has seen 20 ms with no byte.
// A Stop written in that time is lost without a reply: nothing runs, and the host must send
// it again. With the main loop held up, "that time" can be seconds.
static void test_stop_written_during_the_discard_is_lost() {
  {
    Rig r;
    r.host_writes({ 0x02, 0xFF });
    r.runs(260);
    r.host_writes({ 0x01, 0x30 });   // 260 ms after the part
    r.runs(300);
    CHECK(r.commands.empty());
    CHECK(r.sm->resyncCount() == 1);
    r.host_writes({ 0x01, 0x30 });
    r.runs(5);
    CHECK(r.commands.size() == 1 && r.commands[0] == kStop);
  }
  {
    Rig r;
    r.host_writes({ 0x02, 0xFF });
    r.runs(1);
    r.held_up(3000);
    r.runs(1);                       // this pass drops the part and starts the discarding
    CHECK(r.sm->resyncCount() == 1);
    r.held_up(3000);
    r.host_writes({ 0x01, 0x30 });   // 3 s after the drop: the firmware has not yet seen the quiet
    r.runs(40);
    CHECK(r.commands.empty());
    r.host_writes({ 0x01, 0x30 });
    r.runs(5);
    CHECK(r.commands.size() == 1 && r.commands[0] == kStop);
  }
}

int main() {
  test_whole_commands();
  test_unfinished_command_is_dropped_after_the_timeout();
  test_timeout_and_discard_boundaries();
  test_known_fault_stop_completes_the_unfinished_command();
  test_known_fault_later_commands_are_swallowed();
  test_known_fault_lone_length_byte();
  test_known_fault_stop_cut_short_then_stop();
  test_known_fault_wait_does_not_help_while_the_loop_is_held_up();
  test_stop_written_during_the_discard_is_lost();
  if (failures == 0) std::printf("ok\n");
  return failures ? 1 : 0;
}
