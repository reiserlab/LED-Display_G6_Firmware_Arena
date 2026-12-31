// Power input of the arena_10-10 v2 board (LAB-365): eFuse power-good,
// eFuse current monitor and the USB-C PD controller.
//
//   PG    TPS25982 power-good -> D38 (10 k pull-up to 3.3 V), high = output up.
//   IMON  TPS25982 current monitor -> D20/A6. 246 uA/A into 2 k = 0.492 V/A
//         nominal, RC filtered (10 k / 100 nF), clamped to 3.3 V. Not
//         calibrated: the reported mA is the nominal conversion.
//   PD    FUSB302B on Wire (0x22, the bus of the Analog Out DAC). INT_N is
//         not wired to the Teensy, so the chip is polled.
//
// Bench record: bench-10-10-v2/validation-record.md (2026-12-15/16). The
// opcodes (0x9A set, 0x9B get) are not in g6_03 yet.
//
// The board has no regulator: the input goes to the panels through the eFuse,
// and an over-voltage comparator cuts it off above 5.40 V. So this sink only
// ever asks for a fixed supply of at most kMaxRequestMv, and takes the highest
// current the source offers there. It refuses every other object.
//
// What the chip does without this code: it presents Rd on both CC lines (also
// when unpowered), so a USB-C source turns on 5 V at its Type-C current (3 A
// at most). begin() only identifies the chip and measures the CC lines; it
// leaves that state in place. PD communication starts with pdStart() (0x9A
// action 1), or at the end of setup() in a build with -DPOWER_INPUT_PD_AT_BOOT
// (there it is turned off again if no contract is reached in time).
// -DPOWER_INPUT_OFF compiles the whole module out (bench "before" build).
//
// Timing. A source expects the Request about 25 ms after its
// Source_Capabilities, and an answer to Get_Sink_Cap or Soft_Reset as fast.
// If it gets no answer it sends a hard reset, which drops VBUS: on USB-C
// power that restarts the arena. service() polls every loop pass during a
// negotiation and every kIdlePollMs otherwise, so a loop pass that blocks for
// longer than about 15 ms while PD is on can cause that restart. This is the
// main thing the bench has to show.
//
// A hard reset is never sent unless asked for (0x9A action 3), for the same
// reason.
//
// Everything runs in the main loop. Wire is shared with the DAC, which is
// also written from the main loop only.
//
// Only builds with -DARENA_HW_10_10 -DARENA_10_10_V2 have the module. Every
// other build (arena_10-10 v1.1.7 boards, which have no FUSB302 and leave
// D20/D38 open, and the other variants) compiles it to stubs.
#pragma once

#include <Arduino.h>

namespace PowerInput {

constexpr uint16_t kMaxRequestMv  = 5250;   // highest fixed-supply voltage this sink will request
constexpr uint16_t kDefaultMaxMa  = 5000;   // current asked for unless the host says otherwise
constexpr uint8_t  kStatusVersion = 1;
constexpr uint8_t  kStatusBytesMax = 24 + 7 * 4;
constexpr uint8_t  kRegisterDumpBytes = 23;  // 0x01..0x10 and 0x3C..0x42

// pd_state values.
constexpr uint8_t kPdOff        = 0;  // chip in its power-up state (Rd only)
constexpr uint8_t kPdWaitCaps   = 1;  // listening for Source_Capabilities
constexpr uint8_t kPdRequested  = 2;  // Request sent, waiting for Accept
constexpr uint8_t kPdAccepted   = 3;  // Accept received, waiting for PS_RDY
constexpr uint8_t kPdContract   = 4;  // explicit contract
constexpr uint8_t kPdNoResponse = 5;  // no PD answer from the source; still listening
constexpr uint8_t kPdRejected   = 6;  // source sent Reject or Wait; still listening
constexpr uint8_t kPdBusError   = 7;  // I2C to the chip is failing; still trying

// Status flags.
constexpr uint8_t kFlagChip     = 0x01;  // FUSB302 answered at boot
constexpr uint8_t kFlagPg       = 0x02;  // eFuse power-good is high
constexpr uint8_t kFlagImon     = 0x04;  // IMON value is fresh
constexpr uint8_t kFlagVbusOk   = 0x08;  // FUSB302 sees VBUS above about 4 V (power arrives on USB-C)
constexpr uint8_t kFlagContract = 0x10;
constexpr uint8_t kFlagPdOn     = 0x20;
constexpr uint8_t kFlagCaps     = 0x40;  // Source_Capabilities received since PD was started

bool compiledIn();   // this build has the module (arena_10-10 v2)

#if defined(ARENA_HW_10_10) && defined(ARENA_10_10_V2) && !defined(POWER_INPUT_OFF)
#define POWER_INPUT_COMPILED 1
#define POWER_INPUT_HAS_IMON 1
// IMON converted back to back, for the LED scan (src/LedScan.h). imonFast(true)
// starts it; imonFastService() collects a finished conversion and starts the
// next (call it every loop(): the rate is the loop rate, at most about 25 kHz);
// imonFastTake() returns the count and the sum of the conversions (ADC counts)
// since the previous take and clears them. While it runs, the slow IMON value
// and the 0x9B window use the latest of these conversions.
void imonFast(bool on);
void imonFastService();
void imonFastTake(uint32_t &n, uint32_t &sum);
float imonCountsToMa(float counts);   // nominal: 246 uA/A into 2 k
#endif
bool present();      // the FUSB302 answered at boot
bool contract();     // an explicit PD contract is in force

// After Wire.begin() and analogReadResolution(). Sets the pins, looks for the
// chip, measures the CC lines.
void begin();

// Every loop().
void service();

// Blocking variant for setup(): service() until a contract, a failure, or
// timeout_ms. Keep timeout_ms under the watchdog period.
void serviceUntilSettled(uint32_t timeout_ms);

// Start PD communication and ask for up to max_ma. Refused once the source has
// sent its capabilities (use pdRequest, or pdStop first). Returns nullptr or a message.
const char *pdStart(uint16_t max_ma);

// Back to the power-up state (Rd only, no PD answers). Refused, unless
// forced, once the source has sent its capabilities: a source in a PD session
// that gets no acknowledge may reset the link and cut VBUS. Returns nullptr or
// a message. When the chip did not take it (I2C error), the state is
// kPdBusError and service() tries again until it does.
const char *pdStop(bool force);

// Request source object `position` (1-based) at `ma`. Only fixed supplies of
// at most kMaxRequestMv are accepted. Needs Source_Capabilities, and no
// negotiation in progress.
const char *pdRequest(uint8_t position, uint16_t ma);

// Send a PD hard reset. The source drops VBUS: on USB-C power the arena restarts.
const char *pdHardReset();

// Status record, kStatusBytesMax at most. Returns its length.
//   0  ver            1  flags          2  pd_state       3  cc line (0 none, 1, 2)
//   4  Type-C current seen on that line (0 none, 1 default, 2 1.5 A, 3 3 A)
//   5  FUSB302 device id                6  imon filtered counts x16 (u16 LE)
//   8  imon mA, nominal (u16)           10 contract mV (u16)   12 contract mA (u16)
//   14 object position requested        15 source object count (n)
//   16 PD messages received (u16)       18 failed transmissions (u8)
//   19 hard resets received (u8)        20 I2C errors (u16)
//   22 PG high-to-low transitions seen by polling (u8, saturates)
//   23 last message received: type, bit 7 = data message
//   24 n x u32 LE source power data objects
uint8_t status(uint8_t *out);

// IMON window average, 12 bytes: n (u32), sum of n single readings in ADC
// counts (u32), lowest and highest reading (u16 each), all since the previous
// call. Starts the next window and keeps fast sampling (about 1 kHz, each
// reading a 16x hardware average) running for 2 s. The first call after a
// pause returns n = 0. While sampling, loop() spends one ADC read per ms.
uint8_t window(uint8_t *out);

// Raw FUSB302 registers 0x01..0x10 then 0x3C..0x42. Bench only. While PD is on
// the three interrupt registers (0x3E, 0x3F, 0x42) are not read and come back
// as 0: reading clears them, and they belong to the polling.
// Returns the length, 0 if the chip is absent or the read failed.
uint8_t registers(uint8_t *out);

// Bench trace: the first kTraceMax - 1 events after the last pdStart(); a last
// entry then counts the later ones. out[0] = count of entries, then 6 bytes
// each (see PowerInput.cpp). Needs kTraceBytesMax.
constexpr uint8_t kTraceMax = 30;
constexpr uint8_t kTraceBytesMax = 1 + kTraceMax * 6;
uint8_t traceDump(uint8_t *out);

}  // namespace PowerInput
