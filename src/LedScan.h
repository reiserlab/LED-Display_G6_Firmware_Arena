#pragma once
// LED hold-current scan, run by the arena itself (0xDA / 0xDB, feature bit
// 18). In the build for the arena_10-10 v2: it needs the IMON current monitor
// (src/PowerInput.h), which the other boards do not have, and panels with the
// single-LED hold command (panel firmware "-led" images, HOLD_SINGLE_LED
// 0x04). The compile switch is -DBENCH_PANEL_RAW, named for its bench origin.
//
// Every LED of panels first..last, one at a time. Per LED:
// send HOLD (the panel lights that one LED for hold x 10 ms and then goes dark
// by itself), wait settle_ms, average IMON for lit_ms, wait until the hold has
// run out plus settle_ms, average IMON for dark_ms. The value is the lit mean
// minus the mean of the dark windows before and after. The dark window after
// one LED is the dark window before the next.
//
// Mode 1, panel by panel: all 400 LEDs of one panel, then the next panel.
// Mode 2, position by position: one (row, column) on each panel in turn, then
// the next position. Same values and the same time; only the order differs
// (each panel rests for panels x one LED cycle between its LEDs).
//
// IMON is converted back to back on ADC2 while a scan runs
// (PowerInput::imonFast). The scan is a state machine serviced from loop(); it
// blocks for one panel message at a time (about 2 ms). It runs only with the
// display stopped, and CommandProcessor stops it before it handles any command
// that is not a plain status read (stream and bulk commands included).

#include <Arduino.h>

#include "PowerInput.h"

#if defined(BENCH_PANEL_RAW) && defined(POWER_INPUT_HAS_IMON)
#define LED_SCAN_ENABLED 1

class IspController;

namespace LedScan {

constexpr uint8_t kModePanelFirst = 1, kModePositionFirst = 2;
constexpr uint8_t kMaxPanels = 40;
constexpr uint16_t kLedsPerPanel = 400;
constexpr uint8_t kStatusBytes = 36;
constexpr uint8_t kRowBytes = 40;
constexpr int16_t kInvalid = -32768;   // an LED not measured in this scan, or whose lit window ran past the hold

enum State : uint8_t { kIdle = 0, kRunning = 1, kDone = 2, kStopped = 3, kError = 4 };

// Start a scan. 0 for hold / lit / dark / settle takes the default
// (2, 15, 12, 3). Returns nullptr or a message.
const char *start(uint8_t mode, uint8_t first_panel, uint8_t last_panel, uint8_t hold_10ms,
                  uint8_t lit_ms, uint8_t dark_ms, uint8_t settle_ms);
// End a running scan: the panel that may hold an LED gets one message, so
// nothing stays lit. The values measured so far are kept.
void stop(IspController &isp);
bool running();
void service(IspController &isp);   // every loop()

// Status record, kStatusBytes:
//   0  ver (1)        1  state          2  mode           3  first panel   4  last panel
//   5  panel in progress (1-based)      6  LED in progress (u16, row * 20 + col)
//   8  values done (u32)                12 elapsed ms (u32)
//   16 panels that did not answer the query after their scan (u64 bitmap, bit 0 = panel 1)
//   24 IMON conversions in a lit window: lowest, highest (u16 each)
//   28 hold_10ms  29 lit_ms  30 dark_ms  31 settle_ms
//   32 last dark mean, 0.1 mA (u16)     34 error code (0 none, 1 no IMON conversions in a window,
//                                           2 panel not addressable)
//   35 lit windows that ran past the end of the hold (u8, saturates); those LEDs read kInvalid
uint8_t status(uint8_t *out);
// One pixel row of results, 20 x int16 LE in 0.01 mA, panel 1..40. Returns
// kRowBytes, 0 on a bad index or before the first scan since the restart.
uint8_t row(uint8_t panel, uint8_t row, uint8_t *out);

}  // namespace LedScan
#endif
