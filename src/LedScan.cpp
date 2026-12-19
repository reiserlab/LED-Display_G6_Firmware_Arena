#include "LedScan.h"

#ifdef LED_SCAN_ENABLED

#include "ArenaRows.h"
#include "G6PanelProtocol.h"
#include "IspController.h"

namespace LedScan {
namespace {

enum Phase : uint8_t {
  kPhDarkSettle,   // new panel (or start): let the supply settle, then a first dark window
  kPhDark0,
  kPhSend,         // send HOLD
  kPhLitSettle,
  kPhLit,
  kPhOffWait,      // until the hold has run out, plus settle
  kPhDark,
  kPhPanelEnd,     // ask the panel for the bank-window record: ends any hold, proves the panel answers
};

State    state_ = kIdle;
Phase    phase_ = kPhDarkSettle;
uint8_t  mode_ = 0, first_ = 0, last_ = 0;       // panels 1-based
uint8_t  hold_ = 0, lit_ms_ = 0, dark_ms_ = 0, settle_ms_ = 0;
uint8_t  panel_ = 0;                             // panel being scanned (the only one that can hold an LED)
uint16_t led_ = 0;
uint32_t done_ = 0, t_start_ms_ = 0, t_end_ms_ = 0, t_phase_us_ = 0, t_send_us_ = 0;
uint64_t no_answer_ = 0;
uint16_t n_lit_min_ = 0xFFFF, n_lit_max_ = 0;
uint8_t  error_ = 0;
uint8_t  late_ = 0;                              // lit windows that ran past the hold (value stored as kInvalid)
bool     lit_late_ = false;
bool     have_results_ = false;                  // val_ is DMAMEM: not initialized until the first start()
float    d0_ = 0, lit_ = 0;
DMAMEM int16_t val_[(uint32_t)kMaxPanels * kLedsPerPanel];

bool elapsed(uint32_t now_us, uint32_t t0_us, uint32_t ms) { return (uint32_t)(now_us - t0_us) >= ms * 1000UL; }

// Mean of the IMON conversions since the previous take, in counts; false if none.
bool takeMean(float &mean, uint32_t *n_out = nullptr) {
  uint32_t n, sum;
  PowerInput::imonFastTake(n, sum);
  if (n_out) *n_out = n;
  if (n == 0) return false;
  mean = (float)sum / (float)n;
  return true;
}

constexpr uint8_t kCmdHoldSingleLed = 0x04;   // panel v3 message, "-led" panel images only: [hdr 04 row col hold_10ms]

bool sendHold(IspController &isp, uint8_t panel, uint16_t led) {
  uint8_t msg[5] = {G6::header_version_v3, kCmdHoldSingleLed, (uint8_t)(led / 20), (uint8_t)(led % 20), hold_};
  G6::stamp_header_parity(msg, sizeof(msg));
  return isp.panelRaw((uint8_t)(panel - 1), msg, sizeof(msg), nullptr, 0);
}

// GET bank windows: any message ends a hold, and a reply with a good CRC shows
// that the panel is alive. The same exchange as GET_PANEL_BANK_WINDOWS (0xDC).
bool queryPanel(IspController &isp, uint8_t panel) {
  uint8_t reply[G6::panel_diag_reply_byte_count], raw[G6::panel_diag_read_byte_count];
  const char *err = nullptr;
  return isp.readPanelRecord((uint8_t)(panel - 1), G6::cmd_panel_get_bank_windows, reply, raw, &err);
}

void finish(State s) {
  PowerInput::imonFast(false);
  t_end_ms_ = millis();
  state_ = s;
}

void fail(IspController &isp, uint8_t code) {
  error_ = code;
  (void)queryPanel(isp, panel_);
  finish(kError);
}

void storeValue(float counts) {
  float v = PowerInput::imonCountsToMa(counts) * 100.0f;   // 0.01 mA per LED
  if (v > 32767.0f) v = 32767.0f;
  if (v < -32767.0f) v = -32767.0f;
  val_[(uint32_t)(panel_ - 1) * kLedsPerPanel + led_] = lit_late_ ? kInvalid : (int16_t)lroundf(v);
  ++done_;
}

}  // namespace

bool running() { return state_ == kRunning; }

const char *start(uint8_t mode, uint8_t first_panel, uint8_t last_panel, uint8_t hold_10ms,
                  uint8_t lit_ms, uint8_t dark_ms, uint8_t settle_ms) {
  if (state_ == kRunning) return "LED scan already running";
  if (mode != kModePanelFirst && mode != kModePositionFirst) return "mode: 1 panel by panel, 2 position by position";
  const uint8_t panels = ArenaRows::panels() < kMaxPanels ? ArenaRows::panels() : kMaxPanels;
  if (first_panel < 1 || last_panel < first_panel || last_panel > panels) return "panel range";
  if (hold_10ms == 0) hold_10ms = 2;
  if (lit_ms == 0) lit_ms = 15;
  if (dark_ms == 0) dark_ms = 12;
  if (settle_ms == 0) settle_ms = 3;
  if (hold_10ms > 100) return "hold above 1 s";
  // The lit window must end before the hold runs out.
  if ((uint32_t)settle_ms + lit_ms + 1 > 10UL * hold_10ms) return "hold too short for settle + lit window";
  mode_ = mode; first_ = first_panel; last_ = last_panel;
  hold_ = hold_10ms; lit_ms_ = lit_ms; dark_ms_ = dark_ms; settle_ms_ = settle_ms;
  panel_ = first_; led_ = 0; done_ = 0; no_answer_ = 0; error_ = 0; late_ = 0;
  have_results_ = true;
  n_lit_min_ = 0xFFFF; n_lit_max_ = 0;
  for (uint32_t i = 0; i < (uint32_t)kMaxPanels * kLedsPerPanel; ++i) val_[i] = kInvalid;   // not measured
  PowerInput::imonFast(true);
  t_start_ms_ = t_end_ms_ = millis();
  t_phase_us_ = micros();
  phase_ = kPhDarkSettle;
  state_ = kRunning;
  return nullptr;
}

void stop(IspController &isp) {
  if (state_ != kRunning) return;
  (void)queryPanel(isp, panel_);
  finish(kStopped);
}

void service(IspController &isp) {
  if (state_ != kRunning) return;
  PowerInput::imonFastService();
  const uint32_t now = micros();
  float m;
  uint32_t n;
  switch (phase_) {
    case kPhDarkSettle:
      if (!elapsed(now, t_phase_us_, settle_ms_)) break;
      (void)takeMean(m);
      t_phase_us_ = now; phase_ = kPhDark0;
      break;
    case kPhDark0:
      if (!elapsed(now, t_phase_us_, dark_ms_)) break;
      if (!takeMean(d0_)) { fail(isp, 1); break; }
      phase_ = kPhSend;
      break;
    case kPhSend:
      if (!sendHold(isp, panel_, led_)) { fail(isp, 2); break; }
      t_send_us_ = t_phase_us_ = micros();
      phase_ = kPhLitSettle;
      break;
    case kPhLitSettle:
      if (!elapsed(now, t_phase_us_, settle_ms_)) break;
      (void)takeMean(m);
      t_phase_us_ = now; phase_ = kPhLit;
      break;
    case kPhLit:
      if (!elapsed(now, t_phase_us_, lit_ms_)) break;
      if (!takeMean(lit_, &n)) { fail(isp, 1); break; }
      // A loop pass that ran long (another service step) can carry the window
      // past the end of the hold: the mean then includes dark samples.
      lit_late_ = (uint32_t)(now - t_send_us_) >= 10000UL * hold_;
      if (lit_late_ && late_ != 0xFF) ++late_;
      if (n < n_lit_min_) n_lit_min_ = (uint16_t)(n > 0xFFFF ? 0xFFFF : n);
      if (n > n_lit_max_) n_lit_max_ = (uint16_t)(n > 0xFFFF ? 0xFFFF : n);
      phase_ = kPhOffWait;
      break;
    case kPhOffWait:
      if (!elapsed(now, t_send_us_, 10UL * hold_ + settle_ms_)) break;
      (void)takeMean(m);
      t_phase_us_ = now; phase_ = kPhDark;
      break;
    case kPhDark:
      if (!elapsed(now, t_phase_us_, dark_ms_)) break;
      if (!takeMean(m)) { fail(isp, 1); break; }
      storeValue(lit_ - 0.5f * (d0_ + m));
      d0_ = m;
      if (mode_ == kModePositionFirst) {
        // Same LED on the next panel; after the last panel, the next LED.
        if (panel_ < last_) { ++panel_; phase_ = kPhSend; }
        else if (++led_ < kLedsPerPanel) { panel_ = first_; phase_ = kPhSend; }
        else { led_ = kLedsPerPanel - 1; panel_ = first_; phase_ = kPhPanelEnd; }
      } else if (++led_ < kLedsPerPanel) {
        phase_ = kPhSend;
      } else {
        led_ = kLedsPerPanel - 1;
        phase_ = kPhPanelEnd;
      }
      break;
    case kPhPanelEnd:
      // Panel by panel: after each panel. Position by position: all panels at the end, one per call.
      if (!queryPanel(isp, panel_)) no_answer_ |= (uint64_t)1 << (panel_ - 1);
      if (panel_ < last_) {
        ++panel_;
        if (mode_ == kModePanelFirst) { led_ = 0; t_phase_us_ = micros(); phase_ = kPhDarkSettle; }
      } else {
        finish(kDone);
      }
      break;
  }
}

uint8_t status(uint8_t *out) {
  uint8_t k = 0;
  auto u16 = [&](uint16_t v) { out[k++] = (uint8_t)v; out[k++] = (uint8_t)(v >> 8); };
  auto u32 = [&](uint32_t v) { for (uint8_t j = 0; j < 4; ++j) out[k++] = (uint8_t)(v >> (8 * j)); };
  out[k++] = 1; out[k++] = state_; out[k++] = mode_; out[k++] = first_; out[k++] = last_;
  out[k++] = panel_;
  u16(led_);
  u32(done_);
  u32((state_ == kRunning ? millis() : t_end_ms_) - t_start_ms_);
  for (uint8_t j = 0; j < 8; ++j) out[k++] = (uint8_t)(no_answer_ >> (8 * j));
  u16(n_lit_min_ == 0xFFFF ? 0 : n_lit_min_);
  u16(n_lit_max_);
  out[k++] = hold_; out[k++] = lit_ms_; out[k++] = dark_ms_; out[k++] = settle_ms_;
  float d = PowerInput::imonCountsToMa(d0_) * 10.0f;
  u16((uint16_t)(d < 0 ? 0 : d > 65535.0f ? 65535 : lroundf(d)));
  out[k++] = error_; out[k++] = late_;
  return k;   // kStatusBytes
}

uint8_t row(uint8_t panel, uint8_t r, uint8_t *out) {
  if (!have_results_ || r >= 20 || panel < 1 || panel > kMaxPanels) return 0;
  const uint32_t base = (uint32_t)(panel - 1) * kLedsPerPanel + (uint32_t)r * 20;
  for (uint8_t c = 0; c < 20; ++c) {
    out[2 * c] = (uint8_t)val_[base + c];
    out[2 * c + 1] = (uint8_t)((uint16_t)val_[base + c] >> 8);
  }
  return kRowBytes;
}

}  // namespace LedScan
#endif
