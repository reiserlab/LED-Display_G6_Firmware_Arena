#include "PanelReply.h"

#include "Crc.h"
#include "G6PanelProtocol.h"
#include "PanelTail.h"
#include "Telemetry.h"

namespace PanelReply {

namespace {

enum Kind : uint8_t {
  KIND_UNKNOWN = 0,   // the controller does not know what the panel received last
  KIND_PIXELS  = 1,   // a 53- or 203-byte pixel block
  KIND_PSRAM   = 2,   // a 4- or 5-byte PSRAM index block
};

struct Expected {
  uint8_t hdr, cmd, chk, kind;
};

static_assert(G6::block_byte_count_gs16 <= kRxBytes, "a receive buffer must hold the longest panel block");
static_assert(G6::block_byte_count_psram >= kRawBytes, "the shortest block must supply the 4 bytes the realign reads");

DMAMEM uint8_t rx_[kBuses][kRxBytes] __attribute__((aligned(32)));

bool       enabled_ = true;
Expected   exp_[kPanels];    // what each panel must answer in its next transaction
Expected   pend_[kPanels];   // ...and after the frame that is going out now
Expected   stage_[kPanels];  // ...and after the frame that waits to go out (stageFrame / takeStaged)
Totals     totals_;
PanelStats stats_[kPanels];
LastBad    last_bad_;
uint8_t    raw_[kPanels][kRawBytes];
bool       absent_[kPanels];  // the inventory's last presence scan found no panel here

// Telemetry window, filled by check() and emptied by service(): one slot for
// the bad replies, one for the replies after a PSRAM block.
struct Window {
  volatile uint32_t count;
  uint8_t panel, cls, raw[kReplyBytes];   // the first such reply of the window
};
enum : uint8_t { WIN_BAD = 0, WIN_PSRAM = 1, WIN_COUNT = 2 };
Window   win_[WIN_COUNT];
uint32_t win_last_ms_ = 0;
bool     win_logged_  = false;   // a record was written since boot

// Reply tail (PanelTail.h). `s`, the receive times and the pending flags are
// written by check() (an interrupt with the non-blocking send) and read by
// service() and tail() with interrupts masked; the logged_* fields belong to
// service() alone.
struct TailState {
  TailStats s;
  uint32_t temp_us;         // micros() when the latest temperature / status arrived
  uint32_t status_us;
  uint32_t reply_us;        // micros() of this panel's previous reply (any reply)
  uint16_t temp_candidate;  // a temperature refused as an implausible jump; kTailTempNone if none
  uint8_t  status_seen;     // flags seen since the last status record
  bool     temp_fresh;      // a temperature arrived since the last temperature record
  bool     status_fresh;    // a status arrived since the last status record
  uint16_t logged_temp;
  uint32_t logged_temp_ms;
  uint8_t  logged_status;
  uint32_t logged_status_ms;
};
TailState tail_[kPanels];
uint32_t  tail_last_ms_ = 0;
uint8_t   tail_next_    = 0;       // panel the next logging pass starts with
uint8_t   tail_temp_period_ = kTailTempPeriodDefault;   // temperature log period in 100 ms units; 0 = on change

// Error events wait here, each with its own code and receive time, until
// service() logs them: two errors between two passes stay two records.
struct TailError {
  uint32_t t_us;
  uint8_t  panel, code;
  uint8_t  lost;   // events dropped (queue full) between the previous queued event and this one
};
TailError        tail_err_[kTailErrorQueue];
volatile uint8_t tail_err_head_ = 0;   // next slot check() writes
volatile uint8_t tail_err_tail_ = 0;   // next slot service() reads
uint8_t          tail_err_lost_ = 0;   // events dropped since the last one queued (check() only; saturates)

void resetTail() {
  memset(tail_, 0, sizeof(tail_));
  for (uint8_t i = 0; i < kPanels; ++i) {
    tail_[i].s.temp        = kTailTempNone;
    tail_[i].s.status      = kTailStatusNone;
    tail_[i].s.last_error  = kTailErrorNone;
    tail_[i].temp_candidate = kTailTempNone;
    tail_[i].logged_temp   = kTailTempNone;
    tail_[i].logged_status = kTailStatusNone;
  }
}

// Take the tail of a reply whose first 3 bytes were right at `shift` bits.
// `after_pause`: this is the panel's first reply after a pause on the bus. The
// panel queued it before the pause, so its temperature or status is that old:
// not taken. An error event is still an event, whenever it is delivered.
inline void takeTail(uint8_t panel, const uint8_t *rx, uint8_t shift, uint16_t rx_len, bool after_pause) {
  if (rx_len < PanelTail::kMinReplyBytes) return;   // a 4-byte block: the tail was not clocked out
  const PanelTail::Message m = PanelTail::decode(PanelTail::word(rx, shift));
  if (m.kind == PanelTail::K_NOTHING) return;
  TailState &t = tail_[panel];
  if (after_pause && (m.kind == PanelTail::K_TEMP || m.kind == PanelTail::K_STATUS)) {
    ++t.s.stale;
    return;
  }
  switch (m.kind) {
    case PanelTail::K_TEMP:
      // The 3-bit check misses some 2-bit errors (25.3 C can become a valid
      // 12.4 C). A jump of more than kTailTempMaxJump is taken only when the
      // next value confirms it, so one damaged value is dropped and a real
      // step costs one sample.
      if (t.s.temp != kTailTempNone) {
        const uint16_t jump = m.value > t.s.temp ? (uint16_t)(m.value - t.s.temp) : (uint16_t)(t.s.temp - m.value);
        if (jump > kTailTempMaxJump) {
          const uint16_t c = t.temp_candidate;
          const uint16_t off = c == kTailTempNone ? 0xFFFF
                             : (m.value > c ? (uint16_t)(m.value - c) : (uint16_t)(c - m.value));
          if (off > kTailTempMaxJump) {
            t.temp_candidate = m.value;
            ++t.s.rejected;
            break;
          }
        }
      }
      t.temp_candidate = kTailTempNone;
      t.s.temp     = m.value;
      t.s.temp_ms  = millis();
      t.temp_us    = micros();
      t.temp_fresh = true;
      ++t.s.accepted;
      break;
    case PanelTail::K_STATUS:
      t.s.status      = (uint8_t)m.value;
      t.s.status_ms   = millis();
      t.status_us     = micros();
      t.status_seen  |= (uint8_t)m.value;
      t.status_fresh  = true;
      ++t.s.accepted;
      break;
    case PanelTail::K_ERROR: {
      t.s.last_error = (uint8_t)m.value;
      t.s.error_ms   = millis();
      if (t.s.error_events != 0xFFFF) ++t.s.error_events;
      ++t.s.accepted;
      const uint8_t head = tail_err_head_;
      const uint8_t next = (uint8_t)((head + 1) % kTailErrorQueue);
      if (next == tail_err_tail_) {
        if (tail_err_lost_ != 0xFF) tail_err_lost_ = (uint8_t)(tail_err_lost_ + 1);
      } else {
        tail_err_[head] = { micros(), panel, (uint8_t)m.value, tail_err_lost_ };
        tail_err_lost_ = 0;
        tail_err_head_ = next;
      }
      break;
    }
    case PanelTail::K_UNKNOWN:
      ++t.s.unknown;
      break;
    default:
      ++t.s.rejected;
      break;
  }
}

// Log tail values (see REPLY TAIL in PanelReply.h). Main loop only. Every
// record carries the time its value arrived, not the time of this pass. A
// value that does not fit this pass's budget stays pending for the next one.
void serviceTail() {
  if (!Telemetry::enabled()) return;   // keep everything for when events are switched on
  const uint32_t now = millis();
  if ((uint32_t)(now - tail_last_ms_) < kTailServicePeriodMs) return;
  tail_last_ms_ = now;

  uint8_t budget = kTailRecordsPerPass;

  // Error events first, but never the whole pass: a panel that keeps raising
  // errors must not hold back the status and temperature of the others.
  for (uint8_t n = 0; n < kTailErrorsPerPass; ++n) {
    __disable_irq();
    const uint8_t tail = tail_err_tail_;
    const bool    any  = tail != tail_err_head_;
    const TailError e  = tail_err_[tail];
    if (any) tail_err_tail_ = (uint8_t)((tail + 1) % kTailErrorQueue);
    __enable_irq();
    if (!any) break;
    Telemetry::stateAt(e.t_us, Telemetry::ST_PANEL_ERROR, e.panel, (uint16_t)(e.code | ((uint16_t)e.lost << 8)));
    --budget;
  }

  const uint32_t temp_period_ms = (uint32_t)tail_temp_period_ * 100u;
  uint8_t i = tail_next_ < kPanels ? tail_next_ : 0;
  for (uint8_t n = 0; n < kPanels && budget > 0; ++n, i = (uint8_t)((i + 1) % kPanels)) {
    TailState &t = tail_[i];
    __disable_irq();
    const uint8_t  status    = t.s.status;
    const uint8_t  seen      = t.status_seen;
    const uint32_t status_us = t.status_us;
    const uint16_t temp      = t.s.temp;
    const uint32_t temp_us   = t.temp_us;
    // Status: on a change, and as a heartbeat so a host that lost the older
    // records still learns the panel's state.
    const bool log_status = t.status_fresh &&
                            (status != t.logged_status || (seen & (uint8_t)~status) != 0 ||
                             (uint32_t)(now - t.logged_status_ms) >= kTailStatusLogPeriodMs);
    const uint16_t moved = temp > t.logged_temp ? (uint16_t)(temp - t.logged_temp) : (uint16_t)(t.logged_temp - temp);
    const uint32_t since = (uint32_t)(now - t.logged_temp_ms);
    bool log_temp = t.temp_fresh && budget > (log_status ? 1 : 0);
    if (log_temp && t.logged_temp != kTailTempNone) {
      // Fixed rate: the service period is allowed as slack, so a 100 ms period
      // takes every value of a panel that sends one each 100 ms.
      log_temp = temp_period_ms ? since + kTailServicePeriodMs >= temp_period_ms
                                : (moved >= kTailTempLogDelta || since >= kTailTempLogPeriodMs);
    }
    if (log_status) { t.status_seen = 0; t.status_fresh = false; }
    if (log_temp)   t.temp_fresh = false;
    __enable_irq();

    if (log_status) {
      Telemetry::stateAt(status_us, Telemetry::ST_PANEL_STATUS, i, (uint16_t)(status | ((uint16_t)seen << 8)));
      t.logged_status    = status;
      t.logged_status_ms = now;
      --budget;
    }
    if (log_temp) {
      Telemetry::stateAt(temp_us, Telemetry::ST_PANEL_TEMP, i, temp);
      t.logged_temp    = temp;
      t.logged_temp_ms = now;
      --budget;
    }
  }
  tail_next_ = i;
}

inline bool shifted_equals(const uint8_t *rx, uint8_t bits, uint8_t b0, uint8_t b1, uint8_t b2) {
  if (bits == 0) return rx[0] == b0 && rx[1] == b1 && rx[2] == b2;
  const uint8_t inv = (uint8_t)(8 - bits);
  return (uint8_t)((rx[0] << bits) | (rx[1] >> inv)) == b0 &&
         (uint8_t)((rx[1] << bits) | (rx[2] >> inv)) == b1 &&
         (uint8_t)((rx[2] << bits) | (rx[3] >> inv)) == b2;
}

void resetLastBad() {
  memset(&last_bad_, 0, sizeof(last_bad_));
  last_bad_.panel = 0xFF;
  last_bad_.cls   = CL_NEVER;
  for (uint8_t i = 0; i < kPanels; ++i) stats_[i].last_class = CL_NEVER;
}

// Runs once before main(): the "never" markers are not all-zero.
struct Init {
  Init() { resetLastBad(); resetTail(); }
} init_;

}  // namespace

uint8_t *rxBuffer(uint8_t bus) { return rx_[bus]; }

bool enabled() { return enabled_; }

void setEnabled(bool on) {
  forgetAll();
  enabled_ = on;
}

void clearCounters() {
  memset(&totals_, 0, sizeof(totals_));
  memset(stats_, 0, sizeof(stats_));
  resetLastBad();
  for (uint8_t w = 0; w < WIN_COUNT; ++w) win_[w].count = 0;
  // Tail counts go; the latest temperature and status of each panel stay.
  for (uint8_t i = 0; i < kPanels; ++i) {
    tail_[i].s.accepted = tail_[i].s.rejected = tail_[i].s.unknown = tail_[i].s.stale = 0;
    tail_[i].s.error_events = 0;
  }
}

namespace {
void computeExpected(Expected *dst, const uint8_t *blocks, uint8_t panels, uint16_t block_byte_count);
}

void expectFrame(const uint8_t *blocks, uint8_t panels, uint16_t block_byte_count) {
  computeExpected(pend_, blocks, panels, block_byte_count);
}

void stageFrame(const uint8_t *blocks, uint8_t panels, uint16_t block_byte_count) {
  computeExpected(stage_, blocks, panels, block_byte_count);
}

void takeStaged(uint8_t panels) {
  if (panels > kPanels) panels = kPanels;
  memcpy(pend_, stage_, (size_t)panels * sizeof(Expected));
}

namespace {
void computeExpected(Expected *dst, const uint8_t *blocks, uint8_t panels, uint16_t block_byte_count) {
  if (panels > kPanels) panels = kPanels;
  const uint8_t kind = (block_byte_count == G6::block_byte_count_psram ||
                        block_byte_count == G6::block_byte_count_psram_range) ? KIND_PSRAM : KIND_PIXELS;
  for (uint8_t i = 0; i < panels; ++i, blocks += block_byte_count) {
    // The panel computes its check byte with the header's parity bit cleared.
    const uint8_t version = (uint8_t)(blocks[0] & 0x7F);
    uint8_t crc = G6::crc8_autosar_update(G6::crc8_autosar_init, &version, 1);
    crc = G6::crc8_autosar_update(crc, blocks + 1, (size_t)block_byte_count - 1) ^ G6::crc8_autosar_xorout;
    const uint8_t cmd = blocks[1];
    const unsigned ones = (unsigned)__builtin_popcount(version) + (unsigned)__builtin_popcount(cmd) +
                          (unsigned)__builtin_popcount(crc);
    dst[i] = { (uint8_t)(version | ((ones & 1u) << 7)), cmd, crc, kind };
  }
}
}  // namespace

void check(uint8_t panel, const uint8_t *rx, uint16_t rx_len) {
  if (panel >= kPanels) return;
  const Expected e = exp_[panel];
  exp_[panel] = pend_[panel];
  const uint32_t now_us = micros();
  const bool after_pause = (uint32_t)(now_us - tail_[panel].reply_us) > kTailPauseUs;
  tail_[panel].reply_us = now_us;
  memcpy(raw_[panel], rx, kRawBytes);
  const bool no_reply = (rx[0] == 0x00 && rx[1] == 0x00 && rx[2] == 0x00 && rx[3] == 0x00) ||
                        (rx[0] == 0xFF && rx[1] == 0xFF && rx[2] == 0xFF && rx[3] == 0xFF);
  // A position the inventory found empty that now drives the return line has
  // a panel: from here on its replies are judged like any other panel's. This
  // holds for a reply that is not judged, too.
  if (!no_reply) absent_[panel] = false;
  if (e.kind == KIND_UNKNOWN) {
    ++totals_.unchecked;
    // Not judged, but an empty reply is recognizable without knowing what was
    // sent: its tail (status, error event) still counts.
    if (!no_reply) {
      for (uint8_t bits = 0; bits <= 2; ++bits) {
        if (shifted_equals(rx, bits, G6::header_version_v1_with_parity_bit, 0x00, 0x00)) {
          takeTail(panel, rx, bits, rx_len, after_pause);
          break;
        }
      }
    }
    return;
  }
  PanelStats &ps = stats_[panel];
  ++totals_.checked;
  for (uint8_t bits = 0; bits <= 2; ++bits) {
    if (shifted_equals(rx, bits, e.hdr, e.cmd, e.chk)) {
      ++totals_.match;
      ++totals_.shift[bits];
      ++ps.match;
      takeTail(panel, rx, bits, rx_len, after_pause);
      return;
    }
  }

  uint8_t cls = CL_MISMATCH;
  if (no_reply) {
    cls = CL_NONE;
  } else {
    for (uint8_t bits = 0; bits <= 2; ++bits) {
      if (shifted_equals(rx, bits, G6::header_version_v1_with_parity_bit, 0x00, 0x00)) {
        cls = CL_EMPTY;
        takeTail(panel, rx, bits, rx_len, after_pause);   // a panel in its error lockout still reports
        break;
      }
    }
  }
  if (cls == CL_NONE && absent_[panel]) {
    // An empty position, known from the panel inventory: not an error.
    ++totals_.absent;
    ++ps.absent;
    return;
  }
  const bool after_psram = e.kind == KIND_PSRAM;
  const uint8_t reported = after_psram ? (uint8_t)(cls | kClassAfterPsram) : cls;

  ps.last_class = reported;
  memcpy(ps.last_raw, rx, kRawBytes);
  ps.last_exp[0] = e.hdr;
  ps.last_exp[1] = e.cmd;
  ps.last_exp[2] = e.chk;

  if (after_psram) {
    if (cls == CL_EMPTY)     { ++totals_.psram_empty;    ++ps.psram_empty; }
    else if (cls == CL_NONE) { ++totals_.psram_none;     ++ps.psram_none; }
    else                     { ++totals_.psram_mismatch; ++ps.psram_mismatch; }
  } else {
    if (cls == CL_EMPTY)     { ++totals_.empty;    ++ps.empty; }
    else if (cls == CL_NONE) { ++totals_.none;     ++ps.none; }
    else                     { ++totals_.mismatch; ++ps.mismatch; }
    last_bad_.panel = panel;
    last_bad_.cls   = cls;
    memcpy(last_bad_.raw, rx, kRawBytes);
    memcpy(last_bad_.exp, ps.last_exp, kReplyBytes);
    last_bad_.ms = millis();
  }

  Window &w = win_[after_psram ? WIN_PSRAM : WIN_BAD];
  if (w.count == 0) {
    w.panel = panel;
    w.cls   = reported;
    memcpy(w.raw, rx, kReplyBytes);
  }
  w.count = w.count + 1;
}

void setAbsent(uint8_t panel, bool absent) {
  if (panel < kPanels) absent_[panel] = absent;
}

bool absent(uint8_t panel) { return panel < kPanels && absent_[panel]; }

void forget(uint8_t panel) {
  if (panel >= kPanels) return;
  exp_[panel].kind  = KIND_UNKNOWN;
  pend_[panel].kind = KIND_UNKNOWN;
}

void forgetAll() {
  for (uint8_t i = 0; i < kPanels; ++i) {
    exp_[i].kind  = KIND_UNKNOWN;
    pend_[i].kind = KIND_UNKNOWN;
  }
}

void service() {
  serviceTail();
  if (win_[WIN_BAD].count == 0 && win_[WIN_PSRAM].count == 0) return;
  // The first record goes out at once; after that at most one set per period.
  const uint32_t now = millis();
  if (win_logged_ && (uint32_t)(now - win_last_ms_) < kTelemetryPeriodMs) return;
  win_last_ms_ = now;
  win_logged_  = true;

  for (uint8_t i = 0; i < WIN_COUNT; ++i) {
    // check() can run in the DMA-complete interrupts: take the window with
    // them masked (a few byte moves).
    __disable_irq();
    const uint32_t count = win_[i].count;
    const uint8_t  panel = win_[i].panel;
    const uint8_t  cls   = win_[i].cls;
    const uint8_t  raw[kReplyBytes] = { win_[i].raw[0], win_[i].raw[1], win_[i].raw[2] };
    win_[i].count = 0;
    __enable_irq();
    if (count == 0) continue;
    Telemetry::state(Telemetry::ST_PANEL_REPLY, panel,
                     (uint16_t)(((uint16_t)cls << 12) | (count > 0x0FFF ? 0x0FFF : count)));
    Telemetry::state(Telemetry::ST_PANEL_REPLY_RAW, raw[0], (uint16_t)(raw[1] | ((uint16_t)raw[2] << 8)));
  }
}

Totals totals() {
  __disable_irq();
  const Totals t = totals_;
  __enable_irq();
  return t;
}

PanelStats panel(uint8_t panel) {
  __disable_irq();
  const PanelStats p = stats_[panel < kPanels ? panel : 0];
  __enable_irq();
  return p;
}

uint8_t tailTempPeriod() { return tail_temp_period_; }
void    setTailTempPeriod(uint8_t period_100ms) { tail_temp_period_ = period_100ms; }

TailStats tail(uint8_t panel) {
  __disable_irq();
  const TailStats t = tail_[panel < kPanels ? panel : 0].s;
  __enable_irq();
  return t;
}

LastBad lastBad() {
  __disable_irq();
  const LastBad l = last_bad_;
  __enable_irq();
  return l;
}

void badPerPanel(uint16_t out[kPanels]) {
  for (uint8_t i = 0; i < kPanels; ++i) {
    // Three word reads; a reply counted in between moves one count at most.
    const uint32_t bad = stats_[i].empty + stats_[i].none + stats_[i].mismatch;
    out[i] = (uint16_t)(bad > 0xFFFF ? 0xFFFF : bad);
  }
}

bool           known(uint8_t panel)   { return panel < kPanels && exp_[panel].kind != KIND_UNKNOWN; }
const uint8_t *lastRaw(uint8_t panel) { return raw_[panel < kPanels ? panel : 0]; }

}  // namespace PanelReply
