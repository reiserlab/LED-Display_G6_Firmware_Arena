// "Digital IO 3 (5V)" and "Digital IO 4 (5V)" BNCs (arena_10-14, arena_10-10 v2).
//
// The two ports share ONE direction line (D40 -> DIR of both SN74LVC1T45
// level shifters), so they are configured as a pair:
//   mode 0  both inputs  (boot default)
//   mode 1  both programmable outputs, driven with SET_DIGITAL_OUT (0xAA)
//           channel 3 / 4
// In mode 1 each port is either static (SET_DIGITAL_OUT) or pulse-width
// modulated (SET_DIO34_PWM 0x92, "PWM" below).
// There is no frame-scan or panel-trigger role here: frame scan stays on
// Digital IO 1 and the panel trigger route on Digital IO 2 (CommandProcessor
// DioRole). Boards without the ports (arena_12-18) report present() == false.
//
// Input actions. An input edge can have more than one consumer, and they are
// NOT mutually exclusive:
//   - edge logging (implemented): each selected edge is timestamped in the pin
//     interrupt and written to the telemetry ring as STATE kind ST_DIO_EDGE.
//   - trigger actions (NOT implemented, planned with device support): for
//     example a limit switch on an input that stops or starts something. Add
//     this as a second per-port field handled from the same interrupt, next to
//     logging. Bits 7:4 of the `edges` byte are reserved for it and must be 0
//     today. Do not make it a role that replaces logging.
//
// Edge record (Telemetry STATE, kind ST_DIO_EDGE):
//   t_us  time of the edge (micros() in the interrupt), not the time the
//         record was written. It can be slightly earlier than the record
//         before it in the ring.
//   code  bits 2:0 port (3 or 4), bit 7 level after the edge,
//         bit 6 set = overflow marker (see below; port and level are 0)
//   arg   edge record: low 16 bits of that port's count of ACCEPTED edges
//         since boot. Consecutive counts show that no accepted edge was
//         dropped later; edges missed during an overflow gap are not counted.
//         overflow marker: number of overflow episodes since boot
//
// Limits (this is event logging, not waveform capture):
//   - Rate budget: at most kWindowBudget edges, both ports together, in any
//     kThrottleMs window (1000 per second). A floating or chattering input
//     must not starve the display loop, and edge records share the telemetry
//     ring with the frame and crash history (14 B each: 1000 per second fills
//     the 64 KiB ring in about 4.7 s if the host does not drain it). Enough
//     for a limit switch or a camera sync up to 500 Hz with both edges logged.
//   - Over budget, or the main loop has not drained kQueueLen - 1 queued edges
//     (a long SD read can do that): both pin interrupts are switched off for
//     at least kThrottleMs, the episode is counted at once, and one overflow
//     marker is written. Edges in the gap are lost on BOTH ports.
//   - The timestamp is taken at interrupt entry, so it is late by the
//     interrupt latency (normally about 1 us, more while another interrupt
//     runs). Two edges closer together than that can merge into one.
//   - Edges still in the interrupt queue at a reset are lost.
//   - Nothing is recorded while telemetry events are off (SET_TELEMETRY 0xA8).
//     GET_DIO34 flags bit 1 reports whether edges are being recorded.
//
// PWM (mode 1 only). For slow loads: a heater through a MOSFET, LED power.
//   - One period for both ports, kPwmPeriodMinUs..kPwmPeriodMaxUs
//     (10 kHz..1 Hz), kPwmPeriodDefaultUs after a reset. Duty per port in
//     thousandths, 0..kPwmDutyMax. Duty 0 is a static LOW and kPwmDutyMax a
//     static HIGH (no timer); SET_DIGITAL_OUT on a port is the same as
//     setting its duty to 0 or kPwmDutyMax.
//   - Both ports go HIGH at the start of the period (same phase).
//   - The Teensy pins of these ports (D41, D39) have no hardware PWM output,
//     so the edges are written in the GPT1 interrupt: GPT1 counts the 24 MHz
//     peripheral clock, restarts at compare 1 (the period), and compares 2
//     and 3 end the HIGH time of port 3 and port 4. The interrupt has a
//     priority above the display's, so an edge is normally late by the
//     interrupt latency only (well under 1 us); it is later by the length of
//     any section that masks interrupts. A HIGH or LOW time shorter than
//     about 1 us (duty 1 or 999 at 1 kHz) is not accurate and can be skipped.
//   - A new duty takes effect at once (the level is corrected for the new
//     value in the running period). A new period restarts the period.
//   - PWM stops, and both duties return to 0, when the pair goes back to
//     inputs (mode 0), at a reset, and at Stop (STOP_DISPLAY 0x30), which
//     turns every output off: both ports go LOW, static levels included.
//     ALL_OFF (0x00) blanks the display only and does not touch them.
//   - HOST TIMEOUT. A duty set with SET_DIO34_PWM (any value above 0,
//     1000 included) is dropped to 0 when the controller has received no
//     command from any host, on USB or Ethernet, for the timeout:
//     kPwmTimeoutDefaultS after a reset, settable 1..255 s, 0 = no timeout.
//     Counted as "heard from a host": a complete command when it ARRIVES
//     (accepted or refused), and bytes that really move in a file transfer.
//     A transfer that stalls and a command that keeps the controller busy
//     longer than the timeout (formatting the SD card) do not renew it: the
//     duty drops during them. The check runs with every watchdog refresh,
//     so also inside those long operations. A host that polls anything
//     keeps the output alive; any second client does too. The drop sets a
//     flag (cleared by the next accepted SET_DIO34_PWM duty or a mode
//     change), counts, and writes STATE kind ST_PWM_TIMEOUT to the telemetry
//     ring. A level set with SET_DIGITAL_OUT is NOT subject to the timeout:
//     it is a static output as before. The timeout does not protect against
//     a host that keeps talking with a stuck duty, or against a controller
//     that hangs before its watchdog resets it (about a second); a heater
//     that can overheat needs its own thermal cutoff.
#pragma once

#include <Arduino.h>

namespace DioPair {

constexpr uint8_t kModeInputs  = 0;
constexpr uint8_t kModeOutputs = 1;

// Per-port edge selection, 2 bits each in the `edges` byte:
// bits 1:0 = port 3, bits 3:2 = port 4. Bits 7:4 reserved (trigger actions).
constexpr uint8_t kEdgeOff     = 0;
constexpr uint8_t kEdgeRising  = 1;
constexpr uint8_t kEdgeFalling = 2;
constexpr uint8_t kEdgeBoth    = 3;
constexpr uint8_t kEdgesMask   = 0x0F;

constexpr uint8_t  kEdgeCodeLevel    = 0x80;
constexpr uint8_t  kEdgeCodeOverflow = 0x40;
constexpr uint8_t  kQueueLen         = 64;   // power of two; holds kQueueLen - 1 edges
constexpr uint8_t  kWindowBudget     = 10;   // edges accepted per kThrottleMs window (1000 per second); also the drain budget per service()
constexpr uint32_t kThrottleMs       = 10;

// GET_DIO34 (0xAF) reply byte 0.
constexpr uint8_t kFlagPresent   = 0x01;  // this build drives the ports (see present())
constexpr uint8_t kFlagRecording = 0x02;  // telemetry events are on, so selected edges are recorded

// True when this BUILD drives the ports. The arena_10-10 build runs on both
// board revisions and cannot tell them apart: on a v1 board the pins are not
// connected, the commands still succeed, and inputs read 0. The host's rig
// configuration decides whether the BNCs exist.
bool present();

// Both ports inputs, no logging. Call once from setup(), after the early
// "DIR LOW" in main.cpp.
void begin();

// Returns nullptr on success, or a short error text.
const char *configure(uint8_t mode, uint8_t edges);

uint8_t  mode();
uint8_t  edges();
uint8_t  level(uint8_t port);        // port 3 or 4; live pin read
uint16_t overflowEpisodes();

// Drive an output. Returns nullptr on success, or a short error text (ports
// absent, or the pair is in input mode).
const char *setOutput(uint8_t port, bool high);

constexpr uint32_t kPwmPeriodMinUs     = 100;       // 10 kHz
constexpr uint32_t kPwmPeriodMaxUs     = 1000000;   // 1 Hz
constexpr uint32_t kPwmPeriodDefaultUs = 1000;      // 1 kHz
constexpr uint16_t kPwmDutyMax         = 1000;
constexpr uint8_t  kPwmTimeoutDefaultS = 10;        // host timeout after a reset; 0 = off

struct PwmState {
  uint32_t period_us;
  uint16_t duty[2];   // port 3, port 4, thousandths
  bool     running;   // the timer runs (a port has a duty between 1 and 999)
  uint32_t periods;   // periods started since boot (wraps); for checking the frequency
  uint8_t  timeout_s; // host timeout, 0 = off
  bool     timed_out; // a duty was dropped by the host timeout and none was set since
  uint8_t  timeouts;  // drops since boot, saturating at 255
};
PwmState pwm();

// Stop: both ports LOW and PWM off (duty 0 on both). The pair stays in
// output mode. Nothing happens while the ports are inputs.
void outputsOff();

// Returns nullptr on success, or a short error text. Mode 1 only. Everything
// is checked first and then applied in ONE step, so a new period never runs
// with the old duty. `set_duty` false: `port` and `duty` are ignored;
// `set_period` false: `period_us` is ignored.
const char *setPwm(bool set_duty, uint8_t port, uint16_t duty, bool set_period, uint32_t period_us);

// Host timeout in seconds, 0 = off. Allowed in every mode. Setting it also
// counts as host activity.
void setPwmTimeout(uint8_t seconds);
// A host command arrived, or transfer bytes moved (CommandProcessor).
void hostActivity();
// Drop the watched duties when the host timeout has passed. Main context
// only. Called with every watchdog refresh (Health::watchdogKick), so it
// also runs inside operations that block the main loop.
void checkHostTimeout();

// Main loop: move queued edges into the telemetry ring; end a throttle gap.
void service();

}  // namespace DioPair
