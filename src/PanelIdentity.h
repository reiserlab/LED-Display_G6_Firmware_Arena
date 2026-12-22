#pragma once

#include <Arduino.h>
#include "IspController.h"
#include "G6PanelProtocol.h"
#include "constants.h"

// PanelIdentity: what every panel says about itself, read from the panels and
// kept in RAM: scan mode and standard bank-window table (panel command 0x06
// page 0), Triggered table (page 1), chip id, panel label and configuration
// checksum (page 2). Panel firmware bank_store_logic.h; LAB-286.
//
// A sweep reads the three pages of every panel the inventory found, one page
// per loop() pass (about 5 ms each, CommandProcessor::serviceIdentity), only
// while the display is ALL_OFF and no fingerprint sweep runs. It starts
//   - on PANEL_INVENTORY_SCAN (0xD0) action 2, and
//   - in builds with -DPANEL_IDENTITY_AT_BOOT, when the boot fingerprint
//     sweep ends.
// It is not started at boot by default: panel firmware without the v3 query
// takes it as a wrong protocol version and shows the PE04 glyph.
//
// GET_PANEL_IDENTITY (0xDE), no panel traffic, always allowed:
//   [01 DE]        summary: [ver 1, flags, panel count, panels read in full,
//                  sweep id, panel in progress (1-based, 0 = none),
//                  age_ms u32 since the sweep ended]
//                  flags bit0 a sweep has completed, bit1 a sweep is running
//                  (or paused while the display runs)
//   [02 DE panel]  one panel (1-based): [state, sweep id, page 0 (20 B),
//                  page 1 (20 B), page 2 (20 B)] = 62 bytes. Each page is the
//                  panel's payload starting at its format byte (1, 2, 3);
//                  zeros if not read.
//                  state bit0 page 0 valid, bit1 page 1 valid, bit2 page 2
//                  valid, bit3 the panel was asked in this sweep, bit4 a page
//                  came back with the wrong format (older panel firmware
//                  answers every page with page 0), bit5 the panel answered
//                  with a non-zero status.
class PanelIdentity {
 public:
  static constexpr uint8_t kVersion    = 1;
  static constexpr uint8_t kPages      = 3;
  static constexpr uint8_t kPageBytes  = 20;
  static constexpr uint8_t kRecordBytes = 2 + kPages * kPageBytes;
  static constexpr uint8_t kSummaryBytes = 10;

  enum State : uint8_t {
    kAsked = 1u << 3, kWrongFormat = 1u << 4, kPanelStatus = 1u << 5,
    kStale = 1u << 6,   // a command wrote to this panel (table, label, firmware) after the sweep: pages dropped
  };

  // Arm a sweep over panels [0, count): `present` says which to ask.
  template <typename Pred> void start(uint8_t count, Pred present) {
    clear();
    count_ = count > kPanelsMax ? kPanelsMax : count;
    for (uint8_t i = 0; i < count_; ++i) todo_[i] = present(i);
    next_panel_ = 0;
    next_page_ = 0;
    active_ = true;   // clear() has moved the sweep id on
  }
  void clear();                 // forget everything (active rows changed)
  bool active() const { return active_; }
  // Panels first..last (1-based) were written to: drop their pages, so a stale record cannot pass as current.
  void forget(uint8_t first, uint8_t last) {
    for (uint8_t p = first; p >= 1 && p <= last && p <= kPanelsMax; ++p) {
      if (state_[p - 1] & kAsked) state_[p - 1] = (uint8_t)(kAsked | kStale);
      memset(page_[p - 1], 0, sizeof(page_[p - 1]));
    }
  }
  // One page of one panel. Returns true on the call that ends the sweep.
  bool step(IspController &isp);

  uint8_t summary(uint8_t *out) const;                 // kSummaryBytes
  uint8_t record(uint8_t panel, uint8_t *out) const;   // panel 1-based; kRecordBytes, 0 on a bad number
  void print(Print &out) const;                        // one line per panel that was asked

 private:
  static constexpr uint8_t kPanelsMax = AC::constants::panel_count_per_frame;
  uint8_t  page_[kPanelsMax][kPages][kPageBytes] = {};
  uint8_t  state_[kPanelsMax] = {};
  bool     todo_[kPanelsMax]  = {};
  uint8_t  count_      = 0;
  uint8_t  next_panel_ = 0;
  uint8_t  next_page_  = 0;
  uint8_t  sweep_id_   = 0;
  bool     active_     = false;
  bool     done_       = false;
  uint32_t done_ms_    = 0;
};
