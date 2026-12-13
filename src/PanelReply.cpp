#include "PanelReply.h"

#include "Crc.h"
#include "G6PanelProtocol.h"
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
  Init() { resetLastBad(); }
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
}

void expectFrame(const uint8_t *blocks, uint8_t panels, uint16_t block_byte_count) {
  if (panels > kPanels) panels = kPanels;
  const uint8_t kind = (block_byte_count == G6::block_byte_count_psram ||
                        block_byte_count == G6::block_byte_count_psram_duty) ? KIND_PSRAM : KIND_PIXELS;
  for (uint8_t i = 0; i < panels; ++i, blocks += block_byte_count) {
    // The panel computes its check byte with the header's parity bit cleared.
    const uint8_t version = (uint8_t)(blocks[0] & 0x7F);
    uint8_t crc = G6::crc8_autosar_update(G6::crc8_autosar_init, &version, 1);
    crc = G6::crc8_autosar_update(crc, blocks + 1, (size_t)block_byte_count - 1) ^ G6::crc8_autosar_xorout;
    const uint8_t cmd = blocks[1];
    const unsigned ones = (unsigned)__builtin_popcount(version) + (unsigned)__builtin_popcount(cmd) +
                          (unsigned)__builtin_popcount(crc);
    pend_[i] = { (uint8_t)(version | ((ones & 1u) << 7)), cmd, crc, kind };
  }
}

void check(uint8_t panel, const uint8_t *rx) {
  if (panel >= kPanels) return;
  const Expected e = exp_[panel];
  exp_[panel] = pend_[panel];
  memcpy(raw_[panel], rx, kRawBytes);
  const bool no_reply = (rx[0] == 0x00 && rx[1] == 0x00 && rx[2] == 0x00 && rx[3] == 0x00) ||
                        (rx[0] == 0xFF && rx[1] == 0xFF && rx[2] == 0xFF && rx[3] == 0xFF);
  // A position the inventory found empty that now drives the return line has
  // a panel: from here on its replies are judged like any other panel's. This
  // holds for a reply that is not judged, too.
  if (!no_reply) absent_[panel] = false;
  if (e.kind == KIND_UNKNOWN) {
    ++totals_.unchecked;
    return;
  }
  PanelStats &ps = stats_[panel];
  ++totals_.checked;
  for (uint8_t bits = 0; bits <= 2; ++bits) {
    if (shifted_equals(rx, bits, e.hdr, e.cmd, e.chk)) {
      ++totals_.match;
      ++totals_.shift[bits];
      ++ps.match;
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
