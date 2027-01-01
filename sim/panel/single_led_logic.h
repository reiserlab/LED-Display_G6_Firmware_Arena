#ifndef SINGLE_LED_LOGIC_H
#define SINGLE_LED_LOGIC_H

#include <stdint.h>

// Arduino-free logic for the v3 debug command that holds ONE LED on without
// scanning. Shared with the host unit tests (test/test_single_led_logic/).
//
// Purpose: an external tester steps through the LEDs of a panel and reads the
// supply current of each one. A scanned LED is on for at most a few percent of
// the time, too little to measure; here the LED's row and column are simply
// held on (direct current, no multiplexing) so the supply current is the
// current of that one LED.
//
// WIRE PROTOCOL (the controller side must match).
//   HOLD_SINGLE_LED  0x04, v3 header, 3-byte payload (5 bytes in all):
//     [0] row   0..19, the pixel row of a display frame (pixel = row*20 + col)
//     [1] col   0..19
//     [2] hold  longest on-time in units of 10 ms: 1..100 = 10 ms .. 1.0 s;
//               0 = the default (100 ms); above 100 is taken as 100.
//     Reply: the normal 3-byte confirmation. It is read on the panel's next
//     transaction, and that transaction ends the hold: measure first, then
//     send the next command and check the confirmation it returns. A hold
//     that could not start (display queue full) gives no other sign.
//   The LED goes dark at the first of:
//     - the next message this panel receives, whatever it is (a new
//       HOLD_SINGLE_LED moves the light; a display frame replaces it; a
//       malformed message ends it and shows its error glyph). A chip-select
//       pulse without clocks (the bus-paired panel being addressed) is not a
//       message and does not end it.
//     - the hold time running out. The panel then stays dark until the next
//       display command.
//   A row or column above 19 lights nothing and shows the PE05 glyph.
//
//   The hold time is a hardware guard, not a convenience. The LED carries its
//   full peak current continuously, where the scan gives it a few percent
//   duty, and its column resistor dissipates several times its scanned power.
//   Keep holds as short as the current measurement allows. The limit is per
//   command: the firmware keeps no running total, so a tester that steps
//   through LEDs should walk along pixel rows (neighbors two apart share a
//   column resistor, so it carries at most half of any four steps) and not
//   hold one LED or one pixel column again and again.
//   The panel does no flash work while the LED is lit (display.h,
//   wait_static_led_dark), so the time limit is not stretched by a parked
//   scan core; it still depends on that core running.
namespace SingleLed {

constexpr uint8_t  kPayloadLen     = 3;
constexpr uint8_t  kPanelSize      = 20;
constexpr uint8_t  kHoldUnitMs     = 10;
constexpr uint8_t  kHoldMaxUnits   = 100;    // 1.0 s
constexpr uint8_t  kHoldDefaultUnits = 10;   // 100 ms

inline bool position_ok(uint8_t row, uint8_t col) {
  return row < kPanelSize && col < kPanelSize;
}

// Hold byte -> milliseconds, with the default and the upper limit applied.
inline uint16_t hold_ms(uint8_t units) {
  if (units == 0) units = kHoldDefaultUnits;
  if (units > kHoldMaxUnits) units = kHoldMaxUnits;
  return (uint16_t)(units * kHoldUnitMs);
}

}  // namespace SingleLed

#endif
