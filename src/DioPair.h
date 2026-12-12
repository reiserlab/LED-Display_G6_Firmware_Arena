// "Digital IO 3 (5V)" and "Digital IO 4 (5V)" BNCs (arena_10-14, arena_10-10 v2).
//
// The two ports share ONE direction line (D40 -> DIR of both SN74LVC1T45
// level shifters), so they are configured as a pair:
//   mode 0  both inputs  (boot default)
//   mode 1  both programmable outputs, driven with SET_DIGITAL_OUT (0xAA)
//           channel 3 / 4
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

// Main loop: move queued edges into the telemetry ring; end a throttle gap.
void service();

}  // namespace DioPair
