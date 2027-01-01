// Operating modes: one table sets the panel display mode, the refresh rate and
// the tick source together (SET_OPERATING_MODE 0x1D, GET_OPERATING_MODE 0x1E).
//
//   0  Standard    One-shot,  400 frames/s   (after boot)
//   1  2P imaging  Triggered, 400 frames/s, tick from the controller clock
//
// Two modes only (decision of 2026-12-21): the brightness range 0..6 is the
// one way to dim, and there is no Dim or High brightness mode.
//
// The send schedule follows from the refresh rate: the frame's panel pairs
// are spread evenly over the frame period (SpreadSchedule.h).
//
// The low-level commands stay open: SET_PANEL_DISPLAY_MODE (0x1B) and
// SET_REFRESH_RATE (0x16) still work. After one of them the settings in force
// no longer match the selected row, and the mode reads back as custom. That is
// the only way to Persistent and Gated, and to any other refresh rate.
//
// THE TICK SOURCE IS KEPT HERE, in the table, and nowhere else: a line clock
// for 2P imaging is a new kTick value in that row, plus its handling where the
// metronome starts a frame.
//
// Pure logic (no hardware): tests/host/stage1_host_test.cpp runs it.
#pragma once

#include <stdint.h>

namespace OpMode {

enum : uint8_t {
  kStandard  = 0,
  kTwoPhoton = 1,
  kCount     = 2,
  kCustom    = 0xFF,   // read-back only
};
constexpr uint8_t kBootMode = kStandard;

enum : uint8_t {
  kTickController = 0,      // the controller's own clock (the metronome)
};

// Panel display modes (the low 2 bits of a display opcode, G6PanelProtocol.h).
enum : uint8_t { kDispOneshot = 0, kDispPersist = 1, kDispTriggered = 2, kDispGated = 3 };

struct Row {
  uint8_t  panel_disp_mode;
  uint16_t refresh_hz;
  uint8_t  tick_source;
  bool     dark_on_error;   // go dark instead of showing the controller's error glyph
};

constexpr Row table[kCount] = {
  /* Standard   */ { kDispOneshot,   400, kTickController, false },
  /* 2P imaging */ { kDispTriggered, 400, kTickController, true  },
};

constexpr bool valid(uint8_t mode) { return mode < kCount; }

// The mode to report: `selected` while the settings in force are its row's,
// else custom.
constexpr uint8_t effective(uint8_t selected, uint8_t panel_disp_mode, uint32_t refresh_hz) {
  return (valid(selected) && table[selected].panel_disp_mode == panel_disp_mode &&
          table[selected].refresh_hz == refresh_hz)
             ? selected : (uint8_t)kCustom;
}

}  // namespace OpMode
