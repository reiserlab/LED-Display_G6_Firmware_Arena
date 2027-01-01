// The USB-C side of the power input: the PD chip (FUSB302) as src/PowerInput.cpp sees it on
// the I2C bus, and a power source on the cable. The chip is a shorter form of the one in
// tests/host/power_input_host_test.cpp. The firmware's own code does the rest.
//
// How a real supply behaves is not shown: this one offers every 150 ms until it is answered,
// takes every request it can meet, and keeps the 5 V on, also after a hard reset.
#include "usb_c.h"
#include "kept.h"
#include "PowerInput.h"
#include <algorithm>
#include <deque>
#include <vector>

uint64_t simNowUs();

namespace UsbC {
Cable cable;

namespace {
enum : uint8_t { kAccept = 3, kReject = 4, kPsRdy = 6, kGetSourceCap = 7, kSoftReset = 13, kSourceCap = 1, kRequest = 2 };
uint8_t reg[0x44] = {0, 0x91, 0x03, 0x20, 0, 0, 0x24, 0, 0, 0, 0, 0x01};   // the values after power-on; 0x91: its identity
uint8_t at = 0;                              // the register that the next read starts with
std::deque<uint8_t> rx;
std::vector<uint8_t> tx;

// The source: what it will send, by time. An offer waits for a request, at most 30 ms.
struct Message { uint64_t due; uint8_t type; };
std::deque<Message> to_send = {{0, kSourceCap}};
uint8_t id = 0;                              // number of its next message
uint64_t answer_by = 0;                      // end of the wait for a request; 0: it does not wait

void push(uint16_t header, const std::vector<uint32_t> &objects) {
  for (uint32_t b : {0xE0u, header & 255u, header >> 8 & 255u}) rx.push_back((uint8_t)b);
  for (uint32_t o : objects) for (int i = 0; i < 4; ++i) rx.push_back((uint8_t)(o >> 8 * i));
  rx.insert(rx.end(), 4, 0xCC);              // the CRC: the firmware does not look at it
}
// The chip acknowledges by itself, when it listens on the line of the source.
bool arrives(uint8_t type) {
  if (!(reg[0x03] & 0x04) || !(reg[0x02] & 0x04) || (reg[0x0B] & 7) != 7) return false;
  std::vector<uint32_t> offer;
  if (type == kSourceCap) offer = {100u << 10 | cable.ma / 10u, 180u << 10 | 300, 240u << 10 | 225, 300u << 10 | 180};   // 5, 9, 12, 15 V
  push((uint16_t)(type | 0x01A0 | id << 9 | offer.size() << 12), offer);
  id = (id + 1) & 7;
  reg[0x3F] |= 1;
  return true;
}
void startOver(uint64_t when) { id = 0; answer_by = 0; to_send = {{when, kSourceCap}}; }
// Everything that the source did until now. Nobody sees it between two transfers on the I2C bus.
void catchUp() {
  const uint64_t now = simNowUs();
  while (cable.speaks && cable.source) {
    const uint64_t next = to_send.empty() ? UINT64_MAX : to_send.front().due;
    if (answer_by && answer_by <= std::min(now, next)) {   // no request came: a hard reset
      reg[0x3E] |= 1;
      startOver(answer_by + 150000);
    } else if (next <= now) {
      const uint8_t type = to_send.front().type;
      to_send.pop_front();
      const bool taken = arrives(type);
      if (type == kSourceCap && taken) answer_by = next + 30000;
      else if (type == kSourceCap) to_send.push_back({std::max(next, now - now % 150000) + 150000, kSourceCap});
    } else break;
  }
}
void transmit() {                            // SOP1 SOP1 SOP1 SOP2, length, header, objects, 4 closing tokens
  const uint64_t now = simNowUs();
  const std::vector<uint8_t> t = std::move(tx);
  tx.clear();
  const uint16_t header = (uint16_t)(t[5] | t[6] << 8);
  if (!cable.source || !(reg[0x03] & 1) || reg[0x0B] != 0x0F) { reg[0x3E] |= 0x10; return; }   // nobody acknowledges it
  reg[0x3E] |= 0x04;
  push((uint16_t)(0x0181 | (header & 0x0E00)), {});
  if (!cable.speaks) return;                 // as a supply that stopped to offer: it acknowledges and answers nothing
  const uint8_t type = header & 0x1F, objects = header >> 12 & 7;
  if (objects == 1 && type == kRequest) {
    const uint32_t units = t[7] | (t[8] & 3) << 8, which = t[10] >> 4 & 7;   // 10 mA
    answer_by = 0;
    if (which != 1 || units * 10 > cable.ma) to_send = {{now + 3000, kReject}};
    else to_send = {{now + 3000, kAccept}, {now + 30000, kPsRdy}};
  } else if (objects == 0 && type == kGetSourceCap) {
    to_send = {{now + 3000, kSourceCap}};
  } else if (objects == 0 && type == kSoftReset) {
    startOver(now + 10000);
    to_send.push_front({now + 3000, kAccept});
  }
}
void write(uint8_t r, uint8_t v) {
  if (r == 0x43) {
    tx.push_back(v);
    if (tx.size() >= 7 && tx.size() == (size_t)(5 + (tx[4] & 0x1F) + 4)) transmit();
    return;
  }
  if (r == 0x0C) { if (v & 2) { rx.clear(); tx.clear(); reg[0x3E] = reg[0x3F] = reg[0x42] = 0; } return; }
  if (r == 0x06 && v & 0x40) { tx.clear(); v &= ~0x40; }
  if (r == 0x07 && v & 0x04) { rx.clear(); v &= ~0x04; }
  if (r == 0x09 && v & 0x40) { v &= ~0x40; reg[0x3E] |= 0x08; startOver(simNowUs() + 150000); }   // a hard reset
  if (r > 1 && r < 0x3C) reg[r] = v;
}
uint8_t read(uint8_t r) {
  if (r == 0x43) { if (rx.empty()) return 0; const uint8_t b = rx.front(); rx.pop_front(); return b; }
  if (r == 0x40) return (uint8_t)(0x80 | (cable.source && reg[0x02] & 0x04 ? 3 : 0));   // 5 V; a 3 A pull-up on CC1
  if (r == 0x41) return rx.empty() ? 0x20 : 0;
  const uint8_t v = r < sizeof reg ? reg[r] : 0;
  if (r == 0x3E || r == 0x3F || r == 0x42) reg[r] = 0;
  return v;
}
}  // namespace

bool i2cWrite(const uint8_t *b, size_t n) {
  if (!cable.chip || !cable.answers || n == 0) return false;
  catchUp();
  at = b[0];
  for (size_t i = 1; i < n; ++i) { write(at, b[i]); at += at != 0x43; }
  return true;
}
size_t i2cRead(uint8_t *b, size_t n) {
  if (!cable.chip || !cable.answers) return 0;
  for (size_t i = 0; i < n; ++i) { b[i] = read(at); at += at != 0x43; }
  return n;
}

std::string set(std::istringstream &is, bool running) {
  std::string what, rest;
  is >> what;
  Cable c = cable;
  int ma = 5000;
  c.source = c.speaks = c.answers = true;
  c.pd_on = true;
  if (what == "contract") {
    if (is >> std::ws && !is.eof() && !(is >> ma)) return "power contract: a number of mA is needed";
    if (ma < 100 || ma > 5000 || ma % 10) return "power contract: 100 to 5000 mA, in steps of 10";
    c.ma = (uint16_t)ma;
  } else if (what == "no-contract") c.speaks = false;
  else if (what == "off") c.speaks = c.pd_on = false;
  else if (what == "no-source") c.source = c.speaks = c.pd_on = false;
  else if (what == "no-answer") c.answers = false;
  else if (what != "no-chip") return "power: contract [MA], no-contract, off, no-source, no-answer or no-chip";
  is.clear();
  if (is >> rest) return "power: too much on the line";
  if (running && (what == "no-chip" || !c.chip)) return "power no-chip: only before the start, and for the whole run";
  c.chip = what != "no-chip";
  cable = c;
  if (running) apply();
  return "";
}
// A restart of the controller leaves the chip and the source as they are. Without power the chip starts over as well,
// and the source sees a new connection.
void kept(Kept &k, bool power) {
  k.plain(cable);
  if (power) return startOver(simNowUs());
  k.plain(reg); k.plain(at); k.list(rx); k.list(tx); k.list(to_send); k.plain(id); k.plain(answer_by);
}
// The source starts over, and the firmware is brought to the state that the setting names.
void apply() {
  if (!cable.answers || !cable.chip) return;   // it finds out by itself
  const uint64_t now = simNowUs();
  if (!cable.pd_on) { PowerInput::pdStop(true); return; }
  uint8_t s[PowerInput::kStatusBytesMax];
  PowerInput::status(s);
  const bool waits = s[2] == PowerInput::kPdWaitCaps || s[2] == PowerInput::kPdBusError;
  if (s[1] & PowerInput::kFlagCaps && !waits) reg[0x3E] |= 1;   // its offer was heard: the source takes it back with a hard reset
  startOver(now + 50000);
  if (s[2] == PowerInput::kPdOff || s[2] == PowerInput::kPdBusError) PowerInput::pdStart(PowerInput::kDefaultMaxMa);
}
}  // namespace UsbC
