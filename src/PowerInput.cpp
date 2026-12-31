#include "PowerInput.h"

#include <Wire.h>

#include "Metronome.h"
#include "constants.h"

// See PowerInput.h. Register and token names follow the FUSB302B datasheet.

namespace PowerInput {

// Only arena_10-10 v2 builds (-DARENA_10_10_V2) have the module; every other
// build gets the stubs at the end of this file: no I2C to the FUSB302, no ADC
// or pin access. -DPOWER_INPUT_OFF does the same on a v2 build (the "before"
// build for bench A/B comparisons).
#if defined(POWER_INPUT_COMPILED)

namespace {

constexpr uint8_t kPgPin   = 38;
constexpr uint8_t kImonPin = 20;  // A6
// A6 is input 15 of both converters of the processor (GPIO_AD_B1_10: ADC1_IN15
// and ADC2_IN15). IMON is converted on ADC2. In the blocking builds nothing
// else uses ADC2 (analogRead() and the analog-in sampler work on ADC1). In
// the metronome builds ADC2 also converts Analog In 2, and IMON has every
// seventh conversion slot (one a millisecond, two in one millisecond of
// seven: Metronome.h); the LED scan takes ADC2 with Metronome::supplyHold().
// The core switches ADC2 on, calibrates it at startup and gives it the same
// resolution and averaging as ADC1 (analogReadResolution / analogReadAveraging).
constexpr uint8_t kImonAdc2Channel = 15;
constexpr uint8_t kAddr    = 0x22;

// IMON: 246 uA/A into R221 2 k.
constexpr float kImonVoltsPerAmp = 0.492f;
constexpr float kAdcRefVolts     = 3.3f;

constexpr uint8_t REG_DEVICE_ID  = 0x01;
constexpr uint8_t REG_SWITCHES0  = 0x02;
constexpr uint8_t REG_SWITCHES1  = 0x03;
constexpr uint8_t REG_CONTROL0   = 0x06;
constexpr uint8_t REG_CONTROL1   = 0x07;
constexpr uint8_t REG_CONTROL3   = 0x09;
constexpr uint8_t REG_MASK       = 0x0A;
constexpr uint8_t REG_POWER      = 0x0B;
constexpr uint8_t REG_RESET      = 0x0C;
constexpr uint8_t REG_MASKA      = 0x0E;
constexpr uint8_t REG_MASKB      = 0x0F;
constexpr uint8_t REG_STATUS0A   = 0x3C;  // 0x3C..0x42: status0a status1a interrupta interruptb status0 status1 interrupt
constexpr uint8_t REG_STATUS0    = 0x40;
constexpr uint8_t REG_STATUS1    = 0x41;
constexpr uint8_t REG_FIFOS      = 0x43;

constexpr uint8_t SW0_PDWN       = 0x03;  // Rd on CC1 and CC2: must stay set in every write
constexpr uint8_t SW0_MEAS_CC1   = 0x04;
constexpr uint8_t SW0_MEAS_CC2   = 0x08;
constexpr uint8_t SW1_TXCC1      = 0x01;
constexpr uint8_t SW1_TXCC2      = 0x02;
constexpr uint8_t SW1_AUTO_CRC   = 0x04;
constexpr uint8_t SW1_SPECREV_2  = 0x20;  // PD revision 2.0 in the GoodCRC header; also the reset value
constexpr uint8_t CTL0_HOST_CUR  = 0x04;  // reset value of HOST_CUR, interrupts unmasked
constexpr uint8_t CTL0_TX_FLUSH  = 0x40;
constexpr uint8_t CTL1_RX_FLUSH  = 0x04;
constexpr uint8_t CTL3_RETRY     = 0x07;  // AUTO_RETRY, 3 retries
constexpr uint8_t CTL3_HARDRESET = 0x40;
constexpr uint8_t PWR_MEASURE    = 0x07;  // bandgap, receiver, measure block
constexpr uint8_t PWR_ALL        = 0x0F;  // + internal oscillator (needed to transmit)
constexpr uint8_t RST_PD         = 0x02;

constexpr uint8_t INTA_HARDRST   = 0x01;
constexpr uint8_t INTA_TXSENT    = 0x04;
constexpr uint8_t INTA_HARDSENT  = 0x08;
constexpr uint8_t INTA_RETRYFAIL = 0x10;
constexpr uint8_t INTB_GCRCSENT  = 0x01;  // our automatic GoodCRC went out: a whole message is in the RX FIFO
constexpr uint8_t INT_COLLISION  = 0x02;  // INTERRUPT (0x42): our transmission was not sent
constexpr uint8_t ST0_BC_LVL     = 0x03;
constexpr uint8_t ST0_ACTIVITY   = 0x40;
constexpr uint8_t ST0_VBUSOK     = 0x80;
constexpr uint8_t ST1_RX_EMPTY   = 0x20;

constexpr uint8_t TOK_SOP1 = 0x12, TOK_SOP2 = 0x13, TOK_PACKSYM = 0x80, TOK_JAM_CRC = 0xFF,
                  TOK_EOP = 0x14, TOK_TXOFF = 0xFE, TOK_TXON = 0xA1;

// PD message types.
constexpr uint8_t CTRL_GOODCRC = 1, CTRL_ACCEPT = 3, CTRL_REJECT = 4, CTRL_PS_RDY = 6,
                  CTRL_GET_SOURCE_CAP = 7, CTRL_GET_SINK_CAP = 8, CTRL_DR_SWAP = 9,
                  CTRL_PR_SWAP = 10, CTRL_VCONN_SWAP = 11, CTRL_WAIT = 12, CTRL_SOFT_RESET = 13;
constexpr uint8_t DATA_SOURCE_CAP = 1, DATA_REQUEST = 2, DATA_SINK_CAP = 4;
constexpr uint16_t HDR_REV_2 = 0x0040;  // sink, UFP, revision 2.0

constexpr uint32_t kBusyPollUs      = 1000;   // during a negotiation
constexpr uint32_t kIdlePollMs      = 10;     // contract in force, or listening
constexpr uint32_t kCcMeasureMs     = 250;    // PD off: alternate the measured CC line
constexpr uint32_t kCcRetryMs       = 20;     // PD start: no further try of a CC line after this (a stuck bus)
constexpr uint32_t kImonPeriodMs    = 100;
constexpr uint32_t kImonFreshMs     = 500;
constexpr uint32_t kAskCapsMs       = 200;    // no Source_Capabilities yet: ask once (see service())
constexpr uint8_t  kResendLimit     = 2;      // resends of one message after a collision or failed retries
constexpr uint32_t kAskResetMs      = 600;    // still none: send Soft_Reset once
constexpr uint32_t kWaitCapsMs      = 2000;
constexpr uint32_t kWaitAcceptMs    = 700;
constexpr uint8_t  kBusErrorLimit   = 5;

bool     chip_ = false;
uint8_t  device_id_ = 0;
uint8_t  state_ = kPdOff;
bool     off_owed_ = false;   // PD was turned off, but the chip did not take it (state bus error): service() tries again
uint32_t off_try_ms_ = 0, off_wait_ms_ = 0;   // end of the last try, and the pause after it
uint32_t state_ms_ = 0;
bool     asked_caps_ = false;   // no (further) opener will be sent in this wait
uint8_t  ask_step_ = 0;         // openers sent so far: 0 none, 1 Get_Source_Cap, 2 Soft_Reset
bool     caps_seen_ = false;
uint8_t  cc_ = 0;           // 0 none, 1, 2
uint8_t  bc_lvl_ = 0;
uint8_t  cc_lvl_[2] = {0, 0};
bool     cc_ok_[2] = {false, false};   // the last try to read this line worked (else cc_lvl_ is 0 after
                                       // measureCcBlocking(), an older level with PD off)
bool     cc_sel_ok_ = false;           // the chip took the selection of line cc_meas_
uint8_t  cc_meas_ = 0;      // PD off: line currently measured (0 = CC1, 1 = CC2)
bool     vbus_ok_ = false;
uint8_t  msg_id_ = 0;
uint16_t want_ma_ = kDefaultMaxMa;
uint32_t pdo_[7];
uint8_t  pdo_count_ = 0;
uint8_t  req_pos_ = 0;
uint16_t req_mv_ = 0, req_ma_ = 0;
uint16_t contract_mv_ = 0, contract_ma_ = 0;
uint16_t rx_msgs_ = 0;
uint8_t  tx_fail_ = 0, hard_resets_ = 0, last_rx_ = 0;
uint16_t i2c_errors_ = 0;
uint8_t  bus_error_run_ = 0;
uint32_t poll_us_ = 0, poll_ms_ = 0, cc_ms_ = 0;
int8_t   last_rx_id_ = -1;   // MessageID of the last message handled (-1 none): drops retransmissions
bool     rx_waiting_ = false; // RX FIFO was not empty at the last poll, with no completion flag yet
// Last message sent, kept until the chip reports it acknowledged, for a resend.
bool     tx_pending_ = false;
uint8_t  tx_type_ = 0, tx_n_ = 0, tx_resends_ = 0;
uint32_t tx_objs_[1];        // this sink never sends more than one object

bool     pg_ = false;
uint8_t  pg_drops_ = 0;
uint16_t imon_x16_ = 0;
bool     imon_init_ = false;
uint32_t imon_ms_ = 0, imon_read_ms_ = 0;

// IMON window average (0x9B form 2). A query returns the sum of the single
// readings taken since the previous query and starts the next window; it also
// arms fast sampling for kWindowArmMs, so sampling stops when the host stops
// asking. The interval is dithered around 1 ms so that the samples do not
// lock to the panels' roughly 1 kHz scan (the IMON filter is only about 1 ms).
constexpr uint32_t kWindowArmMs = 2000;
bool     win_armed_ = false;
uint32_t win_arm_ms_ = 0, win_next_us_ = 0, win_n_ = 0, win_sum_ = 0;
uint16_t win_min_ = 0xFFFF, win_max_ = 0;
uint32_t win_lcg_ = 12345;

// One IMON conversion on ADC2 (16 averaged samples, about 40 us). False on a
// timeout (never seen; a guard against a stuck converter): the callers then
// take no sample, so the IMON value goes stale (kFlagImon clears).
// While the LED scan converts IMON back to back (imonFast), this returns the
// scan's latest conversion and starts none of its own.
// Metronome builds: once the metronome runs it owns ADC2 (Metronome.h) and
// this returns the mean of its conversions of the last millisecond; false
// while none is fresh.
bool              fast_on_ = false;
uint16_t          fast_last_ = 0;
uint32_t          fast_n_ = 0, fast_sum_ = 0;

#ifdef PERF_ASYNC_FRAME
uint32_t          win_last_no_ = 0;      // the metronome sample the window took last
bool              win_no_valid_ = false;
#endif

bool readImon(uint16_t &value) {
  if (fast_on_) { value = fast_last_; return true; }
#ifdef PERF_ASYNC_FRAME
  if (Metronome::running()) return Metronome::latestSupply(value);
#endif
  ADC2_HC0 = kImonAdc2Channel;
  const uint32_t t0 = micros();
  while (!(ADC2_HS & ADC_HS_COCO0)) {
    if ((uint32_t)(micros() - t0) > 2000) return false;
  }
  value = (uint16_t)ADC2_R0;
  return true;
}

void serviceWindow(uint32_t now) {
  if (!win_armed_) return;
  if (now - win_arm_ms_ >= kWindowArmMs) {
    // The host stopped asking: drop the unread window, so the first query
    // after a pause returns n = 0 and not readings from before it.
    win_armed_ = false;
    win_n_ = 0; win_sum_ = 0; win_min_ = 0xFFFF; win_max_ = 0;
    return;
  }
#ifdef PERF_ASYNC_FRAME
  // Metronome builds: the readings are the metronome's 1 ms means, each taken
  // once (a main-loop pass longer than 1 ms leaves some out) and counted with
  // the number of conversions behind it, so that the window mean weights
  // every conversion the same. Minimum and maximum are of the 1 ms means.
  // During the LED scan the path below runs, as in the blocking builds.
  if (Metronome::running() && !fast_on_) {
    uint16_t mean;
    uint32_t no;
    uint8_t n = 1;
    if (!Metronome::latestSupply(mean, &no, &n) || (win_no_valid_ && no == win_last_no_)) return;
    win_last_no_ = no;
    win_no_valid_ = true;
    if (n == 0) n = 1;
    win_n_ += n;
    win_sum_ += (uint32_t)mean * n;
    if (mean < win_min_) win_min_ = mean;
    if (mean > win_max_) win_max_ = mean;
    return;
  }
#endif
  uint32_t us = micros();
  if ((int32_t)(us - win_next_us_) < 0) return;
  win_lcg_ = win_lcg_ * 1664525u + 1013904223u;
  win_next_us_ = us + 700 + ((win_lcg_ >> 16) % 600);   // 0.7 to 1.3 ms
  uint16_t raw;
  if (!readImon(raw)) return;
  ++win_n_;
  win_sum_ += raw;
  if (raw < win_min_) win_min_ = raw;
  if (raw > win_max_) win_max_ = raw;
}

// Bench trace (0x9B form 3): the first kTraceMax - 1 events after pdStart(), and one last
// entry (kind 8) for all that came after them.
// Entry: ms since pdStart (u16), kind, a, b, c.
//   1 I2C error      a = register, b = 1 write / 0 read
//   2 interrupts     a = INTERRUPTA, b = INTERRUPTB, c = INTERRUPT
//   3 received       a, b = header low, high; c = state
//   4 sent           a = type, b = object count, c = MessageID; an I2C error on register
//                    0x43 right after it = the chip did not take it (it is tried again)
//   5 state          a = new state (0 = PD turned off: at start-up because no contract came
//                    in time, later by a command)
//   6 PD start       a, b, c = time since the controller started, ms (24 bits, low byte
//                    first; 0xFFFFFF = that or longer). Also written by a start that is
//                    then refused for want of a source: only the states 0 and 7 (bus
//                    error: the chip did not take the PD off yet) can follow it.
//   7 CC lines       a = level on CC1, b = level on CC2 (0 none, 1 default, 2 1.5 A, 3 3 A),
//                    c = input voltage present; 0xFF in any of them = not read (I2C error).
//                    At a PD start both lines. With PD off one line, when its level came or
//                    went or it can be read again; the other one is then 0xFE. Each line is
//                    read every 2 x kCcMeasureMs, later when the main loop is held up.
//   8 trace full     a, b = events not kept (low byte first; 0xFFFF = that or more),
//                    c = state at the last of them, whose time this entry has
constexpr uint8_t kNotRead = 0xFF, kOtherLine = 0xFE;
uint8_t  trace_[kTraceMax][6];
uint8_t  trace_n_ = 0;
uint32_t trace_t0_ = 0;
uint8_t  bus_reg_ = 0, bus_wr_ = 0;

void trace(uint8_t kind, uint8_t a, uint8_t b = 0, uint8_t c = 0) {
  uint32_t dt = millis() - trace_t0_;
  if (dt > 0xFFFF) dt = 0xFFFF;
  if (trace_n_ >= kTraceMax - 1) {   // full: the last entry counts what is not kept
    uint8_t *f = trace_[kTraceMax - 1];
    uint16_t lost = trace_n_ == kTraceMax ? (uint16_t)(f[3] | (f[4] << 8)) : 0;
    if (lost != 0xFFFF) ++lost;
    trace_n_ = kTraceMax;
    f[0] = (uint8_t)dt; f[1] = (uint8_t)(dt >> 8); f[2] = 8;
    f[3] = (uint8_t)lost; f[4] = (uint8_t)(lost >> 8); f[5] = state_;
    return;
  }
  uint8_t *e = trace_[trace_n_++];
  e[0] = (uint8_t)dt; e[1] = (uint8_t)(dt >> 8); e[2] = kind; e[3] = a; e[4] = b; e[5] = c;
}

void busResult(bool ok) {
  if (ok) { bus_error_run_ = 0; return; }
  trace(1, bus_reg_, bus_wr_);
  if (i2c_errors_ != 0xFFFF) ++i2c_errors_;
  if (bus_error_run_ != 0xFF) ++bus_error_run_;
}

bool wrN(uint8_t reg, const uint8_t *data, uint8_t n) {
  bus_reg_ = reg; bus_wr_ = 1;
  Wire.beginTransmission(kAddr);
  Wire.write(reg);
  Wire.write(data, n);
  bool ok = Wire.endTransmission() == 0;
  busResult(ok);
  return ok;
}

bool wr(uint8_t reg, uint8_t value) { return wrN(reg, &value, 1); }

bool rdN(uint8_t reg, uint8_t *out, uint8_t n) {
  bus_reg_ = reg; bus_wr_ = 0;
  Wire.beginTransmission(kAddr);
  Wire.write(reg);
  bool ok = Wire.endTransmission(false) == 0;
  if (ok) {
    uint8_t got = Wire.requestFrom(kAddr, n);
    for (uint8_t i = 0; i < n; ++i) out[i] = (i < got) ? Wire.read() : 0;
    while (Wire.available()) Wire.read();
    ok = got == n;
  }
  busResult(ok);
  return ok;
}

void setState(uint8_t s) {
  state_ = s;
  state_ms_ = millis();
  trace(5, s);
}

inline void sat8(uint8_t &v) { if (v != 0xFF) ++v; }

void traceCc() {
  trace(7, cc_ok_[0] ? cc_lvl_[0] : kNotRead, cc_ok_[1] ? cc_lvl_[1] : kNotRead,
        (cc_ok_[0] || cc_ok_[1]) ? (uint8_t)vbus_ok_ : kNotRead);
}

// The line in use, by the levels in cc_lvl_.
void chooseCc() {
  if (cc_lvl_[0] == 0 && cc_lvl_[1] == 0) cc_ = 0;
  else cc_ = (cc_lvl_[0] >= cc_lvl_[1]) ? 1 : 2;
  bc_lvl_ = cc_ ? cc_lvl_[cc_ - 1] : 0;
}

// Measure both CC lines (blocking, about 1 ms; a transfer on a stuck bus ends
// after at most 50 ms). Rd stays on both. A line that could not be selected or
// read in three tries (fewer when they take long) counts as level 0 and is
// marked in cc_ok_: a PD start must not go by a level from before.
void measureCcBlocking() {
  uint8_t st0 = 0;
  for (uint8_t line = 0; line < 2; ++line) {
    const uint32_t t0 = millis();
    cc_ok_[line] = false;
    for (uint8_t attempt = 0; attempt < 3 && !cc_ok_[line]; ++attempt) {
      if (attempt && millis() - t0 >= kCcRetryMs) break;
      cc_sel_ok_ = wr(REG_SWITCHES0, SW0_PDWN | (line == 0 ? SW0_MEAS_CC1 : SW0_MEAS_CC2));
      if (!cc_sel_ok_) continue;
      delayMicroseconds(300);
      cc_ok_[line] = rdN(REG_STATUS0, &st0, 1);
    }
    cc_lvl_[line] = cc_ok_[line] ? (uint8_t)(st0 & ST0_BC_LVL) : 0;
    if (cc_ok_[line]) vbus_ok_ = st0 & ST0_VBUSOK;
  }
  cc_meas_ = 1;
  chooseCc();
}

constexpr uint8_t kTxWriteTries = 8;
uint8_t tx_write_tries_ = 0;   // > 0: a queued message is waiting to be written
bool    tx_new_ = false;       // the queued message was queued during this poll

bool sendRaw(uint8_t type, const uint32_t *objs, uint8_t n) {
  uint8_t b[4 + 1 + 2 + 4 * 7 + 4];
  uint8_t k = 0;
  b[k++] = TOK_SOP1; b[k++] = TOK_SOP1; b[k++] = TOK_SOP1; b[k++] = TOK_SOP2;
  b[k++] = TOK_PACKSYM | (uint8_t)(2 + 4 * n);
  uint16_t hdr = (uint16_t)(type | HDR_REV_2 | ((uint16_t)msg_id_ << 9) | ((uint16_t)n << 12));
  b[k++] = (uint8_t)hdr; b[k++] = (uint8_t)(hdr >> 8);
  for (uint8_t i = 0; i < n; ++i)
    for (uint8_t j = 0; j < 4; ++j) b[k++] = (uint8_t)(objs[i] >> (8 * j));
  trace(4, type, n, msg_id_);
  b[k++] = TOK_JAM_CRC; b[k++] = TOK_EOP; b[k++] = TOK_TXOFF; b[k++] = TOK_TXON;
  return wrN(REG_FIFOS, b, k);
}

// Queue a message. It is written to the TX FIFO by the next pollChip(), about
// 1 ms later, not here: a message is often handled while the chip is still
// sending the automatic GoodCRC for it, and the chip refuses (NAKs) a TX FIFO
// write during that time. Bench 2026-12-15: a Request written straight away
// was lost that way, and the source answered the silence with a hard reset.
bool send(uint8_t type, const uint32_t *objs, uint8_t n) {
  tx_type_ = type; tx_n_ = n; tx_resends_ = 0;
  if (n) tx_objs_[0] = objs[0];
  tx_pending_ = true;
  tx_write_tries_ = kTxWriteTries;
  tx_new_ = true;
  return true;
}

// Write the queued message once the CC line is quiet. A refused write is
// tried again on the next poll.
void writeQueued(uint8_t status0) {
  if (!tx_write_tries_) return;
  if (status0 & ST0_ACTIVITY) {
    if (--tx_write_tries_ == 0) { tx_pending_ = false; sat8(tx_fail_); }
    return;
  }
  if (sendRaw(tx_type_, tx_objs_, tx_n_)) { tx_write_tries_ = 0; return; }
  wr(REG_CONTROL0, CTL0_HOST_CUR | CTL0_TX_FLUSH);   // drop a partly written message
  if (--tx_write_tries_ == 0) { tx_pending_ = false; sat8(tx_fail_); }
}

// PD logic reset. Receive and the automatic GoodCRC are written again in
// case the reset clears them (the datasheet does not say).
void resetPdLogic() {
  wr(REG_RESET, RST_PD);
  wr(REG_SWITCHES1, SW1_SPECREV_2 | SW1_AUTO_CRC | (cc_ == 1 ? SW1_TXCC1 : SW1_TXCC2));
  msg_id_ = 0;
  last_rx_id_ = -1;
  tx_pending_ = false;
  tx_write_tries_ = 0;
  contract_mv_ = contract_ma_ = 0;
  // The source starts over: its old objects must not be requested by position.
  caps_seen_ = false;
  pdo_count_ = 0;
}

bool pdoUsable(uint32_t pdo, uint16_t &mv, uint16_t &ma) {
  if ((pdo >> 30) != 0) return false;                // fixed supply only
  mv = (uint16_t)(((pdo >> 10) & 0x3FF) * 50);
  ma = (uint16_t)((pdo & 0x3FF) * 10);
  return mv >= 4750 && mv <= kMaxRequestMv;
}

const char *sendRequest(uint8_t position, uint16_t ma) {
  if (position < 1 || position > pdo_count_) return "no such source object";
  uint16_t mv, max_ma;
  if (!pdoUsable(pdo_[position - 1], mv, max_ma)) return "object is not a fixed supply of 4.75 to 5.25 V";
  if (ma > max_ma) ma = max_ma;
  uint32_t units = ma / 10;
  ma = (uint16_t)(units * 10);   // what goes on the wire, and what the status reports
  uint32_t rdo = ((uint32_t)position << 28) | (1ul << 24) /* no USB suspend */ | (units << 10) | units;
  if (!send(DATA_REQUEST, &rdo, 1)) return "I2C error sending the request";
  req_pos_ = position; req_mv_ = mv; req_ma_ = ma;
  setState(kPdRequested);
  return nullptr;
}

void requestBest() {
  uint8_t best = 0;
  uint16_t best_ma = 0, mv, ma;
  for (uint8_t i = 0; i < pdo_count_; ++i)
    if (pdoUsable(pdo_[i], mv, ma) && ma > best_ma) { best = i + 1; best_ma = ma; }
  if (!best || sendRequest(best, want_ma_) != nullptr) setState(kPdRejected);
}

void handle(uint16_t hdr, const uint32_t *objs) {
  uint8_t type = hdr & 0x1F;
  uint8_t n = (hdr >> 12) & 7;
  trace(3, (uint8_t)hdr, (uint8_t)(hdr >> 8), state_);
  if (n == 0 && type == CTRL_GOODCRC) return;   // the source's acknowledge of our message
  int8_t id = (int8_t)((hdr >> 9) & 7);
  bool soft_reset = n == 0 && type == CTRL_SOFT_RESET;
  if (id == last_rx_id_ && !soft_reset) return;   // a retransmission the chip acknowledged again
  last_rx_id_ = id;
  if (rx_msgs_ != 0xFFFF) ++rx_msgs_;
  last_rx_ = type | (n ? 0x80 : 0);
  if (n) {
    if (type == DATA_SOURCE_CAP) {
      pdo_count_ = n;
      for (uint8_t i = 0; i < n; ++i) pdo_[i] = objs[i];
      caps_seen_ = true;
      requestBest();
    }
    return;   // vendor-defined, BIST: ignored
  }
  switch (type) {
    case CTRL_ACCEPT:
      if (state_ == kPdRequested) setState(kPdAccepted);
      break;
    case CTRL_PS_RDY:
      if (state_ == kPdAccepted) {
        contract_mv_ = req_mv_; contract_ma_ = req_ma_;
        setState(kPdContract);
      }
      break;
    case CTRL_REJECT:
    case CTRL_WAIT:
      if (state_ == kPdRequested) setState(kPdRejected);
      break;
    case CTRL_GET_SINK_CAP: {
      uint32_t pdo = ((uint32_t)(5000 / 50) << 10) | (uint32_t)(want_ma_ / 10);
      send(DATA_SINK_CAP, &pdo, 1);
      break;
    }
    case CTRL_SOFT_RESET:
      msg_id_ = 0;
      last_rx_id_ = -1;   // the source's counter starts over too: its next message may repeat this ID
      send(CTRL_ACCEPT, nullptr, 0);
      contract_mv_ = contract_ma_ = 0;
      asked_caps_ = true;   // the source sends its capabilities next
      setState(kPdWaitCaps);
      break;
    case CTRL_GET_SOURCE_CAP:
    case CTRL_DR_SWAP:
    case CTRL_PR_SWAP:
    case CTRL_VCONN_SWAP:
      send(CTRL_REJECT, nullptr, 0);
      break;
    default:
      break;
  }
}

void drainRx() {
  for (uint8_t guard = 0; guard < 8; ++guard) {
    uint8_t st1;
    if (!rdN(REG_STATUS1, &st1, 1) || (st1 & ST1_RX_EMPTY)) return;
    uint8_t head[3];
    if (!rdN(REG_FIFOS, head, 3)) {
      wr(REG_CONTROL1, CTL1_RX_FLUSH);                            // the FIFO may be out of step now
      return;
    }
    uint16_t hdr = (uint16_t)(head[1] | (head[2] << 8));
    uint8_t n = (hdr >> 12) & 7;
    uint8_t body[4 * 7 + 4];
    if (!rdN(REG_FIFOS, body, (uint8_t)(4 * n + 4))) {          // objects + CRC
      wr(REG_CONTROL1, CTL1_RX_FLUSH);                            // the FIFO is out of step now
      return;
    }
    if ((head[0] & 0xE0) != 0xE0) {                             // not an SOP token: the FIFO is out of step
      wr(REG_CONTROL1, CTL1_RX_FLUSH);
      return;
    }
    uint32_t objs[7];
    for (uint8_t i = 0; i < n; ++i)
      objs[i] = (uint32_t)body[4 * i] | ((uint32_t)body[4 * i + 1] << 8) |
                ((uint32_t)body[4 * i + 2] << 16) | ((uint32_t)body[4 * i + 3] << 24);
    handle(hdr, objs);
  }
}

void pollChip() {
  uint8_t r[7];   // status0a status1a interrupta interruptb status0 status1 interrupt
  if (!rdN(REG_STATUS0A, r, 7)) {
    // Keep the chip as it is (receiver on the active line) and keep trying.
    if (bus_error_run_ >= kBusErrorLimit && state_ != kPdBusError) {
      setState(kPdBusError);
      contract_mv_ = contract_ma_ = 0;
      // What was queued and what the source offered are out of date by the
      // time the bus is back: a request needs fresh Source_Capabilities.
      tx_pending_ = false;
      tx_write_tries_ = 0;
      caps_seen_ = false;
      pdo_count_ = 0;
    }
    return;
  }
  if (state_ == kPdBusError) setState(kPdNoResponse);   // the bus is back; the contract is unknown
  if (r[2] | r[3] | (r[6] & 0x1E)) trace(2, r[2], r[3], r[6]);
  vbus_ok_ = r[4] & ST0_VBUSOK;
  if (!(r[4] & ST0_ACTIVITY)) bc_lvl_ = r[4] & ST0_BC_LVL;
  if (r[2] & (INTA_HARDRST | INTA_HARDSENT)) {
    // Hard reset, received or sent by us: the source is about to drop VBUS.
    if (r[2] & INTA_HARDRST) sat8(hard_resets_);
    resetPdLogic();
    asked_caps_ = true;
    setState(kPdWaitCaps);
    return;
  }
  if (r[2] & INTA_TXSENT) {
    msg_id_ = (msg_id_ + 1) & 7;
    tx_pending_ = false;
  }
  bool failed = (r[2] & INTA_RETRYFAIL) || (r[6] & INT_COLLISION);
  if (failed) {
    sat8(tx_fail_);
    if (r[2] & INTA_RETRYFAIL) msg_id_ = (msg_id_ + 1) & 7;
    wr(REG_CONTROL0, CTL0_HOST_CUR | CTL0_TX_FLUSH);
  }
  // Read the RX FIFO only once a whole message is in it: after our automatic
  // GoodCRC went out, or after a transmission finished (the partner's GoodCRC
  // is queued too). A FIFO that is still not empty one poll later is read anyway.
  tx_new_ = false;
  bool rx_now = !(r[5] & ST1_RX_EMPTY);
  bool complete = (r[3] & INTB_GCRCSENT) || (r[2] & (INTA_TXSENT | INTA_RETRYFAIL));
  if (rx_now && (complete || rx_waiting_)) {
    rx_waiting_ = false;
    drainRx();
  } else {
    rx_waiting_ = rx_now;
  }
  // A message that did not go out is sent again, unless handling the
  // received messages has already queued a newer one.
  if (failed && tx_pending_ && !tx_write_tries_ && tx_resends_ < kResendLimit) {
    ++tx_resends_;
    tx_write_tries_ = kTxWriteTries;
    return;
  }
  // A message queued on an earlier poll (not one queued or replaced just now,
  // whose GoodCRC may still be going out) is written here.
  if (!tx_new_) writeQueued(r[4]);
}

void serviceImonPg(uint32_t now) {
  bool pg = digitalReadFast(kPgPin);
  if (pg_ && !pg) sat8(pg_drops_);
  pg_ = pg;
  serviceWindow(now);
  if (now - imon_read_ms_ < kImonPeriodMs) return;
  imon_read_ms_ = now;
  uint16_t raw;
  if (!readImon(raw)) return;
  const uint16_t x16 = (uint16_t)(raw << 4);
  if (!imon_init_) { imon_x16_ = x16; imon_init_ = true; }
  else imon_x16_ = (uint16_t)(imon_x16_ + (((int32_t)x16 - (int32_t)imon_x16_) >> 2));
  imon_ms_ = now;
}

}  // namespace

bool compiledIn() { return true; }
bool present() { return chip_; }
bool contract() { return state_ == kPdContract; }

void begin() {
  pinMode(kPgPin, INPUT);            // external 10 k pull-up
  pinMode(kImonPin, INPUT_DISABLE);  // analog: no keeper
  pg_ = digitalReadFast(kPgPin);
  uint8_t id = 0;
  // Two tries: one failed read at power-up must not make a board look chipless until the next restart.
  for (uint8_t attempt = 0; attempt < 2 && !chip_; ++attempt)
    chip_ = rdN(REG_DEVICE_ID, &id, 1) && id != 0x00 && id != 0xFF;
  device_id_ = chip_ ? id : 0;
  if (!chip_) { i2c_errors_ = 0; bus_error_run_ = 0; return; }   // a v2 build on a board without the chip
  // The chip keeps its registers across a Teensy-only restart. If PD was on,
  // it would go on acknowledging the source's messages with nobody answering:
  // turn the automatic GoodCRC and the transmitter off and drop what is queued.
  wr(REG_SWITCHES1, SW1_SPECREV_2);
  wr(REG_CONTROL1, CTL1_RX_FLUSH);
  wr(REG_POWER, PWR_MEASURE);
  measureCcBlocking();
}

void service() {
  uint32_t now = millis();
  serviceImonPg(now);
  if (!chip_) return;
  if (state_ == kPdOff) {
    // Keep the CC picture current: read the line measured since the last
    // tick, then switch to the other one.
    if (now - cc_ms_ < kCcMeasureMs) return;
    cc_ms_ = now;
    uint8_t st0;
    const bool was_ok = cc_ok_[cc_meas_];
    cc_ok_[cc_meas_] = cc_sel_ok_ && rdN(REG_STATUS0, &st0, 1);   // not selected: it would be the other line's level
    if (cc_ok_[cc_meas_]) {
      const uint8_t lvl = st0 & ST0_BC_LVL;
      const bool news = !was_ok || (lvl != 0) != (cc_lvl_[cc_meas_] != 0);
      cc_lvl_[cc_meas_] = lvl;
      vbus_ok_ = st0 & ST0_VBUSOK;
      chooseCc();
      // Only what was read now: the other line's level is from another time.
      if (news) trace(7, cc_meas_ == 0 ? lvl : kOtherLine, cc_meas_ == 1 ? lvl : kOtherLine, vbus_ok_);
    }
    cc_meas_ ^= 1;
    cc_sel_ok_ = wr(REG_SWITCHES0, SW0_PDWN | (cc_meas_ == 0 ? SW0_MEAS_CC1 : SW0_MEAS_CC2));
    return;
  }
  if (off_owed_) {
    // The chip may still acknowledge messages. Nothing else is done with it
    // (no poll, no answer, no reset of its PD logic) until it is off.
    if (now - off_try_ms_ >= off_wait_ms_) pdStop(true);
    return;
  }
  bool busy = state_ == kPdWaitCaps || state_ == kPdRequested || state_ == kPdAccepted || tx_write_tries_;
  if (busy) {
    uint32_t us = micros();
    if (us - poll_us_ < kBusyPollUs) return;
    poll_us_ = us;
  } else {
    if (now - poll_ms_ < kIdlePollMs) return;
    poll_ms_ = now;
  }
  pollChip();
  now = millis();
  if (state_ == kPdWaitCaps) {
    if (!asked_caps_ && ask_step_ == 0 && now - state_ms_ >= kAskCapsMs) {
      // No capabilities on their own: ask, mildly first. Bench 2026-12-15, one
      // charger: it acknowledged Get_Source_Cap but did not answer it when it
      // still held a session from before a Teensy restart (the MessageID
      // repeated its last one, so it took the message for a retransmission),
      // and it answered Soft_Reset with a hard reset. That charger kept VBUS
      // up; a source that follows the standard drops VBUS on a hard reset,
      // which restarts the arena. So Soft_Reset is the second step only.
      ask_step_ = 1;
      msg_id_ = 0;
      last_rx_id_ = -1;
      send(CTRL_GET_SOURCE_CAP, nullptr, 0);
    } else if (!asked_caps_ && ask_step_ == 1 && now - state_ms_ >= kAskResetMs) {
      // Soft_Reset clears the MessageID counters on both sides; the source
      // answers Accept and then sends its capabilities.
      ask_step_ = 2;
      asked_caps_ = true;
      msg_id_ = 0;
      last_rx_id_ = -1;
      send(CTRL_SOFT_RESET, nullptr, 0);
    } else if (now - state_ms_ >= kWaitCapsMs) {
      setState(kPdNoResponse);
    }
  } else if ((state_ == kPdRequested || state_ == kPdAccepted) && now - state_ms_ >= kWaitAcceptMs) {
    setState(kPdNoResponse);
  }
}

void serviceUntilSettled(uint32_t timeout_ms) {
  uint32_t t0 = millis();
  while (millis() - t0 < timeout_ms) {
    service();
    if (state_ != kPdWaitCaps && state_ != kPdRequested && state_ != kPdAccepted) return;
    delayMicroseconds(200);
  }
}

const char *pdStart(uint16_t max_ma) {
  if (!chip_) return "no FUSB302 on this board";
  if (max_ma < 100 || max_ma > 5000) return "current must be 100 to 5000 mA";
  // Same risk as pdStop(): starting again stops the acknowledges for a moment.
  if (caps_seen_ && state_ != kPdOff && state_ != kPdBusError)
    return "the source is in a PD session: request an object (action 2), or stop PD first (action 0 with A5)";
  // The trace starts here, before the CC lines are measured, so that a start
  // refused for want of a source shows when it was tried and what the CC
  // lines read, and an I2C error in the measurement is in it too.
  trace_n_ = 0;
  trace_t0_ = millis();
  const uint32_t up = trace_t0_ > 0xFFFFFF ? 0xFFFFFF : trace_t0_;
  trace(6, (uint8_t)up, (uint8_t)(up >> 8), (uint8_t)(up >> 16));
  off_owed_ = false;   // this start ends with PD on, or with pdStop()
  wr(REG_SWITCHES1, SW1_SPECREV_2);   // stop answering while reconfiguring
  wr(REG_POWER, PWR_MEASURE);
  measureCcBlocking();
  traceCc();
  if (cc_ == 0) {
    // PD may have been on (a second start before the source answered), and the
    // writes above may have failed: off only when the chip took it.
    if (const char *err = pdStop(true)) return err;
    if (!cc_ok_[0] || !cc_ok_[1]) return "I2C error reading the CC lines";
    return "no source on CC1 or CC2 (power is not arriving on USB-C)";
  }
  want_ma_ = max_ma;
  msg_id_ = 0;
  pdo_count_ = 0;
  caps_seen_ = false;
  asked_caps_ = false;
  ask_step_ = 0;
  req_pos_ = 0;
  contract_mv_ = contract_ma_ = 0;
  last_rx_id_ = -1;
  rx_waiting_ = false;
  tx_pending_ = false;
  tx_write_tries_ = 0;
  bool ok = wr(REG_RESET, RST_PD);
  ok &= wr(REG_POWER, PWR_ALL);
  ok &= wr(REG_SWITCHES0, SW0_PDWN | (cc_ == 1 ? SW0_MEAS_CC1 : SW0_MEAS_CC2));
  ok &= wr(REG_CONTROL3, CTL3_RETRY);
  ok &= wr(REG_MASK, 0x00);
  ok &= wr(REG_MASKA, 0x00);
  ok &= wr(REG_MASKB, 0x00);
  ok &= wr(REG_CONTROL0, CTL0_HOST_CUR | CTL0_TX_FLUSH);
  ok &= wr(REG_CONTROL1, CTL1_RX_FLUSH);
  uint8_t clear[7];
  ok &= rdN(REG_STATUS0A, clear, 7);   // reading clears the interrupt registers
  ok &= wr(REG_SWITCHES1, SW1_SPECREV_2 | SW1_AUTO_CRC | (cc_ == 1 ? SW1_TXCC1 : SW1_TXCC2));
  if (!ok) {
    pdStop(true);
    return "I2C error configuring the FUSB302";
  }
  setState(kPdWaitCaps);
  return nullptr;
}

const char *pdStop(bool force) {
  if (!chip_) return nullptr;
  // Once the source has talked PD to this sink it expects every message to be
  // acknowledged and answered. With PD off it gets neither, and may reset the
  // link, which drops VBUS.
  if (caps_seen_ && state_ != kPdOff && !force)
    return "the source is in a PD session: stopping can make it cut power; add A5 to force";
  const uint32_t t0 = millis();
  bool ok = wr(REG_SWITCHES1, SW1_SPECREV_2);   // first: stop acknowledging
  ok &= wr(REG_SWITCHES0, SW0_PDWN | SW0_MEAS_CC1);
  ok &= wr(REG_POWER, PWR_MEASURE);             // each one is tried: without the oscillator nothing is sent
  // After a failure the pause is ten times what the try took: a stuck bus
  // (50 ms a transfer) gets at most a tenth of the main loop.
  off_owed_ = !ok;
  off_try_ms_ = millis();
  off_wait_ms_ = kIdlePollMs + 10 * (off_try_ms_ - t0);
  contract_mv_ = contract_ma_ = 0;
  tx_pending_ = false;
  tx_write_tries_ = 0;
  if (!ok) {
    // The chip may still be acknowledging: do not claim PD is off. service()
    // tries again until the chip takes it; until then the host sees bus_error.
    if (state_ != kPdBusError) setState(kPdBusError);
    return "I2C error turning PD off, trying again: the chip may still acknowledge messages";
  }
  cc_meas_ = 0;
  cc_sel_ok_ = true;
  if (state_ != kPdOff) setState(kPdOff);
  return nullptr;
}

const char *pdRequest(uint8_t position, uint16_t ma) {
  if (!chip_) return "no FUSB302 on this board";
  if (state_ != kPdContract && state_ != kPdRejected && state_ != kPdNoResponse)
    return (state_ == kPdOff || state_ == kPdBusError) ? "PD is off" : "negotiation in progress";
  if (!caps_seen_) return "no Source_Capabilities received yet";
  if (ma < 100 || ma > 5000) return "current must be 100 to 5000 mA";
  return sendRequest(position, ma);
}

const char *pdHardReset() {
  if (!chip_) return "no FUSB302 on this board";
  if (state_ == kPdOff || state_ == kPdBusError) return "PD is off";
  // The local cleanup follows when the chip reports the reset as sent (pollChip).
  return wr(REG_CONTROL3, CTL3_RETRY | CTL3_HARDRESET) ? nullptr : "I2C error";
}

uint8_t status(uint8_t *out) {
  uint32_t now = millis();
  bool imon_fresh = imon_init_ && (now - imon_ms_) < kImonFreshMs;
  float volts = ((float)imon_x16_ / 16.0f) * kAdcRefVolts / (float)AC::constants::adc_full_scale_counts;
  uint16_t ma = (uint16_t)(volts / kImonVoltsPerAmp * 1000.0f + 0.5f);
  uint8_t flags = (uint8_t)((chip_ ? kFlagChip : 0) | (pg_ ? kFlagPg : 0) | (imon_fresh ? kFlagImon : 0) |
                            (vbus_ok_ ? kFlagVbusOk : 0) | (state_ == kPdContract ? kFlagContract : 0) |
                            ((state_ != kPdOff && state_ != kPdBusError) ? kFlagPdOn : 0) |
                            (caps_seen_ ? kFlagCaps : 0));
  uint8_t k = 0;
  auto u16 = [&](uint16_t v) { out[k++] = (uint8_t)v; out[k++] = (uint8_t)(v >> 8); };
  out[k++] = kStatusVersion;
  out[k++] = flags;
  out[k++] = state_;
  out[k++] = cc_;
  out[k++] = bc_lvl_;
  out[k++] = device_id_;
  u16(imon_x16_);
  u16(ma);
  u16(contract_mv_);
  u16(contract_ma_);
  out[k++] = req_pos_;
  out[k++] = pdo_count_;
  u16(rx_msgs_);
  out[k++] = tx_fail_;
  out[k++] = hard_resets_;
  u16(i2c_errors_);
  out[k++] = pg_drops_;
  out[k++] = last_rx_;
  for (uint8_t i = 0; i < pdo_count_; ++i)
    for (uint8_t j = 0; j < 4; ++j) out[k++] = (uint8_t)(pdo_[i] >> (8 * j));
  return k;
}

uint8_t window(uint8_t *out) {
  // Expired but not yet noticed by serviceWindow() (a query right after a long
  // blocking operation): the same rule, n = 0.
  if (win_armed_ && millis() - win_arm_ms_ >= kWindowArmMs) {
    win_armed_ = false;
    win_n_ = 0; win_sum_ = 0; win_min_ = 0xFFFF; win_max_ = 0;
  }
  uint8_t k = 0;
  auto u32 = [&](uint32_t v) { for (uint8_t j = 0; j < 4; ++j) out[k++] = (uint8_t)(v >> (8 * j)); };
  u32(win_n_);
  u32(win_sum_);
  out[k++] = (uint8_t)win_min_; out[k++] = (uint8_t)(win_min_ >> 8);
  out[k++] = (uint8_t)win_max_; out[k++] = (uint8_t)(win_max_ >> 8);
  win_n_ = 0; win_sum_ = 0; win_min_ = 0xFFFF; win_max_ = 0;
  uint32_t now = millis();
  if (!win_armed_) win_next_us_ = micros();
  win_armed_ = true;
  win_arm_ms_ = now;
  return k;
}

uint8_t registers(uint8_t *out) {
  if (!chip_) return 0;
  if (!rdN(REG_DEVICE_ID, out, 16)) return 0;
  if (state_ == kPdOff) {
    if (!rdN(REG_STATUS0A, out + 16, 7)) return 0;
    return kRegisterDumpBytes;
  }
  // PD is on: INTERRUPTA, INTERRUPTB and INTERRUPT clear when read and belong
  // to pollChip() (a swallowed TXSENT or hard reset breaks the session). Read
  // only the status registers; the three interrupt registers are reported as 0.
  memset(out + 16, 0, 7);
  if (!rdN(REG_STATUS0A, out + 16, 2)) return 0;
  if (!rdN(REG_STATUS0, out + 20, 2)) return 0;
  return kRegisterDumpBytes;
}

uint8_t traceDump(uint8_t *out) {
  out[0] = trace_n_;
  memcpy(out + 1, trace_, (size_t)trace_n_ * 6);
  return (uint8_t)(1 + trace_n_ * 6);
}

void imonFast(bool on) {
  if (on == fast_on_) return;
  if (on) {
    if (!readImon(fast_last_)) fast_last_ = 0;
    fast_n_ = 0; fast_sum_ = 0;
#ifdef PERF_ASYNC_FRAME
    Metronome::supplyHold(true);   // the scan converts ADC2 itself from here
#endif
    fast_on_ = true;
    ADC2_HC0 = kImonAdc2Channel;
  } else {
    // Let the conversion in flight finish and drop it, so the next single
    // reading starts on an idle converter.
    const uint32_t t0 = micros();
    while (!(ADC2_HS & ADC_HS_COCO0) && (uint32_t)(micros() - t0) < 2000) {}
    (void)ADC2_R0;
    fast_on_ = false;
#ifdef PERF_ASYNC_FRAME
    Metronome::supplyHold(false);
#endif
  }
}

void imonFastService() {
  if (!fast_on_ || !(ADC2_HS & ADC_HS_COCO0)) return;
  fast_last_ = (uint16_t)ADC2_R0;
  ADC2_HC0 = kImonAdc2Channel;
  ++fast_n_;
  fast_sum_ += fast_last_;
}

void imonFastTake(uint32_t &n, uint32_t &sum) {
  n = fast_n_; sum = fast_sum_;
  fast_n_ = 0; fast_sum_ = 0;
}

float imonCountsToMa(float counts) {
  return counts * (kAdcRefVolts / 4095.0f / kImonVoltsPerAmp * 1000.0f);
}

#else  // no power-input hardware on this variant

bool compiledIn() { return false; }
bool present() { return false; }
bool contract() { return false; }
void begin() {}
void service() {}
void serviceUntilSettled(uint32_t) {}
const char *pdStart(uint16_t) { return "no power-input hardware on this variant"; }
const char *pdStop(bool) { return nullptr; }
const char *pdRequest(uint8_t, uint16_t) { return "no power-input hardware on this variant"; }
const char *pdHardReset() { return "no power-input hardware on this variant"; }
uint8_t status(uint8_t *out) {
  memset(out, 0, 24);
  out[0] = kStatusVersion;
  return 24;
}
uint8_t window(uint8_t *out) { memset(out, 0, 12); return 12; }
uint8_t registers(uint8_t *) { return 0; }
uint8_t traceDump(uint8_t *out) { out[0] = 0; return 1; }

#endif

}  // namespace PowerInput
