#pragma once

#include <Arduino.h>
#include "constants.h"

// ---------------------------------------------------------------------------
// Panel reply check: validates what every panel answers on every frame.
// It only counts and logs. Nothing in the display path reads a result, so a
// bad reply never stops or changes a frame. The check itself costs CPU time
// on every frame (a CRC-8 over every block before the send, two compares per
// panel set), whether replies are good or bad; SET_PANEL_REPLY_CHECK switches
// it off for a comparison.
//
// WHAT A PANEL SENDS. In every SPI transaction a panel clocks out 3 bytes
// that confirm the PREVIOUS message it received:
//   byte 0  header   protocol version (bits 0-6) + even parity over
//                    {version, cmd, chk} in bit 7
//   byte 1  cmd      the command byte of that message
//   byte 2  chk      CRC-8/AUTOSAR over every byte of that message, with the
//                    header's parity bit cleared
// or the empty reply 81 00 00 when the previous message was rejected (parity
// error, wrong length, unknown command, or an error display in progress),
// when there was none (the panel restarted), or when the panel had not
// finished handling the previous message before this transaction began. The
// panel firmware (panel/src/panel_spi_custom.cpp, messenger.cpp) puts the
// empty reply back after every transaction of 3 bytes or more and replaces it
// only once it has accepted the message.
//
// WHAT THE CONTROLLER DOES. Before a frame goes out, expectFrame() computes
// those 3 bytes for every panel block of the frame. After a panel set's
// transaction, check() compares what the panel returned with the 3 bytes
// stored for the block the controller sent that panel in its PREVIOUS
// transaction, then stores the new ones for the next time.
//
// RETURN-PATH BIT DELAY. The buffered return path delays the reply by one bit
// at SPI clocks of 20 MHz and more, so the comparison is tried with the
// received bytes shifted left by 0, 1 and 2 bits (the same tolerance as the
// ISP code); a match at any of them is a match, and the shift is counted.
//
// CLASSES (enum Class). Each checked reply falls in exactly one:
//   match      the 3 bytes equal the expected ones at shift 0, 1 or 2.
//   empty      the reply is 81 00 00 at shift 0, 1 or 2: the panel rejected
//              the previous block, restarted since, or was still handling it.
//   none       the first 4 received bytes are all 00 or all FF: nothing drove
//              the return line (no panel, no power, a return-path fault).
//   mismatch   anything else: the panel confirmed a different message than
//              the controller sent (a corrupted block that still passed the
//              panel's parity check, or a corrupted reply).
// A reply that is not a match after a 4- or 5-byte PSRAM index block gets
// the same three classes with kClassAfterPsram added (5, 6, 7) and its own
// counters: a reply shift on these short blocks is suspected and not settled
// on the bench, so these are kept apart and are not errors yet.
// empty, none and mismatch after a pixel block are the "bad" replies; the
// per-panel bad count counts those three.
//
// LIMITS. A match says the panel accepted a block with this command and
// CRC-8; it does not say which transaction (a panel that confirms the same
// block twice looks the same) and it says nothing about the light output.
// The counters are 32-bit and wrap (after about 20 hours at 48 panels and
// 1200 frames per second); pollers take differences.
//
// NOT CHECKED (counted as `unchecked`). A reply is not judged when the
// controller does not know what the panel received last:
//   * the first transaction after boot, and after checking was switched on;
//   * the first frame after a single-panel transaction (ISP, COMM_CHECK,
//     verify): both panels of that chip select are forgotten, because the one
//     on the other bus saw a chip-select pulse without a clock;
//   * after a non-blocking frame that ended in a fault;
//   * after the active-rows setting changed.
// A panel in a row above the active-rows setting is never addressed, so it is
// never checked and never counted.
//
// ABSENT PANELS. A "none" reply from a panel the panel inventory's last
// presence scan found absent (PanelInventory.h; setAbsent()) is counted as
// `absent`, not as a bad reply, and is not logged: an arena with empty
// positions would otherwise report an error per frame for each. The mark is
// dropped as soon as the position drives the return line (a panel was fitted,
// or was only slow to start): from then on it is judged like any other, and a
// later "none" from it is a bad reply. Without a valid inventory no panel is
// marked absent. The inventory cannot tell an empty position from a fitted
// panel without power or with a broken return line: `absent` and the
// inventory page say which positions are treated as empty, and the host
// decides whether that is the arena it expects. ALL_OFF, a mode change and a format change
// need no special case: the expected bytes always come from the block that
// was sent, whatever it was.
//
// CONTEXT. With the non-blocking send (PERF_ASYNC_FRAME) check() runs in the
// DMA-complete interrupts; otherwise in the main loop. The counters are plain
// 32-bit words (a read is atomic); setEnabled() and clearCounters() must be
// called with no frame in flight (SpiManager::waitFrameDone()). Records of
// several fields are read through the snapshot functions below.
//
// HOST. GET_PANEL_REPLY_STATS 0xD4, SET_PANEL_REPLY_CHECK 0xD5
// (CommandProcessor); hosts gate both on GET_CONTROLLER_INFO (0xC2) feature
// bit 3 (constants.h feature_bit_panel_reply_check).
// TELEMETRY. service() writes STATE records (kinds 16 and 17, Telemetry.h):
// the first reply that is not a match is logged on the next loop pass, then
// at most once per second, so a dead panel cannot fill the ring. A second
// that had bad replies and PSRAM-block replies gets one pair for each.
//
// REPLY TAIL (PanelTail.h). Bytes 4-5 of a reply can carry a message from the
// panel: its temperature, its status flags, or an error event. A tail is
// decoded only from a reply whose first 3 bytes are the expected confirmation
// or the empty reply, received in a transaction of at least 5 bytes; any other
// reply's tail is ignored. A tail that fails its check is counted
// (`rejected`) and is never a bad reply. Two more rules of the spec:
//   * the panel queues a reply before it waits for the transaction, so the
//     tail of a panel's first reply after a pause (kTailPauseUs without a
//     transaction, and the first one after boot) is as old as the pause: its
//     temperature or status is not taken (`stale`). A display slower than
//     10 frames a second therefore delivers neither;
//   * the 3-bit check misses some 2-bit errors, so a temperature more than
//     kTailTempMaxJump from the last one is taken only when the next value
//     agrees with it (`rejected` otherwise). The latest values per panel are kept
// (tail()), and service() logs them (STATE kinds 20-22, Telemetry.h):
//   * status flags: when they differ from the last record of that panel, and
//     every kTailStatusLogPeriodMs while status messages arrive (so a host
//     that lost the older records still learns the state);
//   * error events: one record each, with its own code, through a queue of
//     kTailErrorQueue - 1 events; an event that finds the queue full is
//     dropped and counted in the record of the next event that is queued;
//   * temperature: at a fixed period per panel, kTailTempPeriodDefault at
//     boot (1 Hz). setTailTempPeriod() (SET_PANEL_REPLY_CHECK 0xD5, optional
//     third byte) changes it, in 100 ms units: 1 = 10 Hz, the rate a panel
//     reports at; 0 = on change only (a panel's first value, then a move of
//     kTailTempLogDelta or more, and at least every kTailTempLogPeriodMs). At
//     10 Hz 20 panels write about 2.8 kB a second into the 64 kB ring: the
//     host must drain it often. At 1 Hz it is 280 B a second.
// HOST. GET_PANEL_TAIL 0xD8 (CommandProcessor) returns the latest values and
// counts; the log period is the optional third byte of 0xD5. Hosts gate both
// on feature bit 8 (constants.h feature_bit_panel_tail).
// Every record carries the time its value ARRIVED. Only the latest
// temperature and the latest status of a panel wait to be logged: a value
// that arrives before the previous one was logged replaces it (a pass writes
// at most kTailRecordsPerPass records). While telemetry events are off
// nothing is logged and the same values, and the queued error events, wait.
// Panels without the feature send 00 00: no message, no count. What waits is
// in RAM only: a reset loses it.
// ---------------------------------------------------------------------------
namespace PanelReply {

enum Class : uint8_t {
  CL_MATCH    = 0,
  CL_EMPTY    = 1,
  CL_NONE     = 2,
  CL_MISMATCH = 3,
  // 5, 6, 7 = CL_EMPTY, CL_NONE, CL_MISMATCH | kClassAfterPsram
  CL_NEVER    = 0xFF,  // "no such reply yet" in the last-reply fields
};
constexpr uint8_t kClassAfterPsram = 0x04;  // added to the class when the previous block was a PSRAM index block

constexpr uint8_t  kPanels   = AC::constants::panel_count_per_frame;  // panels of this build
constexpr uint8_t  kBuses    = AC::constants::region_count_per_frame;
constexpr size_t   kRxBytes  = 256;   // one panel block (203 B at most), rounded up
constexpr uint8_t  kRawBytes = 4;     // 3 reply bytes + 1 for the bit realign
constexpr uint8_t  kReplyBytes = 3;
constexpr uint32_t kTelemetryPeriodMs = 1000;
constexpr uint32_t kTailServicePeriodMs  = 20;     // how often service() looks for tail values to log
constexpr uint8_t  kTailRecordsPerPass   = 12;     // most records one such pass writes (600 a second)
constexpr uint8_t  kTailErrorQueue       = 64;     // error events waiting to be logged (one slot stays empty):
                                                   // room for one from every panel of the largest arena at once
constexpr uint8_t  kTailErrorsPerPass    = 8;      // of kTailRecordsPerPass; the rest is for status and temperature
constexpr uint32_t kTailStatusLogPeriodMs = 60000; // repeat an unchanged status this often
constexpr uint8_t  kTailTempPeriodDefault = 10;    // temperature log period at boot, 100 ms units: 1 Hz per panel
constexpr uint16_t kTailTempLogDelta     = 5;      // 0.5 C: log a temperature that moved this far
constexpr uint32_t kTailTempLogPeriodMs  = 10000;  // ...and at least this often while values arrive (period 0 only)
constexpr uint32_t kTailPauseUs          = 100000; // a panel's reply this long after its previous one is "after a pause"
constexpr uint16_t kTailTempMaxJump      = 50;     // 5.0 C: a larger step needs a second value to confirm it
constexpr uint16_t kTailTempNone   = 0xFFFF;       // TailStats::temp: no temperature received yet
constexpr uint8_t  kTailStatusNone = 0xFF;         // TailStats::status: no status received yet
constexpr uint8_t  kTailErrorNone  = 0xFF;         // TailStats::last_error: no error event received yet

struct Totals {
  uint32_t checked;     // replies judged = match + every counter below up to absent
  uint32_t match;
  uint32_t empty;
  uint32_t none;
  uint32_t mismatch;
  uint32_t psram_empty;     // the same three classes when the previous block
  uint32_t psram_none;      // was a PSRAM index block (not errors yet)
  uint32_t psram_mismatch;
  uint32_t absent;          // "none" from a panel the inventory found absent
  uint32_t unchecked;   // replies not judged (see NOT CHECKED above)
  uint32_t shift[3];    // matches by bit shift 0, 1, 2
};

struct PanelStats {
  uint32_t match;
  uint32_t empty;
  uint32_t none;
  uint32_t mismatch;
  uint32_t psram_empty;
  uint32_t psram_none;
  uint32_t psram_mismatch;
  uint32_t absent;
  uint8_t  last_class;              // class of the last reply that was not a match; CL_NEVER if none
  uint8_t  last_raw[kRawBytes];     // ...its first 4 bytes as received (not realigned)
  uint8_t  last_exp[kReplyBytes];   // ...and the 3 bytes that were expected
};

// Reply tail of one panel (PanelTail.h): latest values and counts.
struct TailStats {
  uint32_t accepted;      // temperature, status and error messages taken
  uint32_t rejected;      // tails that failed the check, and temperatures refused as implausible jumps
  uint32_t stale;         // temperature or status on the first reply after a pause: not taken
  uint32_t unknown;       // tails with a right check and a type this build does not know
  uint32_t temp_ms;       // millis() of the latest temperature, status, error event
  uint32_t status_ms;
  uint32_t error_ms;
  uint16_t temp;          // 0.1 C; kTailTempNone before the first one
  uint16_t error_events;  // error events received (saturates)
  uint8_t  status;        // PanelTail::kStatus* flags; kTailStatusNone before the first one
  uint8_t  last_error;    // latest error event: 0 = ERR, 1-99 = PE01-PE99, 100-127 = CE; kTailErrorNone before the first one
};

struct LastBad {
  uint8_t  panel;                   // 0-based; 0xFF = no bad reply since the counters were cleared
  uint8_t  cls;
  uint8_t  raw[kRawBytes];
  uint8_t  exp[kReplyBytes];
  uint32_t ms;                      // millis() of that reply
};

// Receive buffers for the two buses, one panel set at a time. They live in
// the DMAMEM area, aligned to the cache line: the SPI library discards the
// cached copy before a DMA receive there, so what the DMA wrote is what the
// CPU reads.
uint8_t *rxBuffer(uint8_t bus);

bool enabled();
void setEnabled(bool on);   // forgets every panel's expected reply; no frame may be in flight
void clearCounters();       // no frame may be in flight

// Store, for each of the first `panels` blocks at `blocks` (each
// `block_byte_count` long), the reply the panel must give in its NEXT
// transaction. Call before the frame's first transaction.
void expectFrame(const uint8_t *blocks, uint8_t panels, uint16_t block_byte_count);
// The same for a frame that waits to be sent (the spread send prepares the
// next frame while one is on the wire): stageFrame() in the main loop when the
// frame is handed over, takeStaged() in the interrupt that starts sending it.
void stageFrame(const uint8_t *blocks, uint8_t panels, uint16_t block_byte_count);
void takeStaged(uint8_t panels);

// Judge the reply `rx` (`rx_len` received bytes, at least kRawBytes) of
// `panel` against the block it was sent in its previous transaction, then make
// the block of this transaction (expectFrame) the one to compare next time.
// Also takes the reply tail (see REPLY TAIL above).
void check(uint8_t panel, const uint8_t *rx, uint16_t rx_len);

// Mark a panel as absent / fitted (the panel inventory's presence scan). Call
// with no frame in flight.
void setAbsent(uint8_t panel, bool absent);
bool absent(uint8_t panel);

// The controller no longer knows what this panel / any panel received last.
void forget(uint8_t panel);
void forgetAll();

// Call once per loop() iteration: writes the rate-limited telemetry records.
void service();

// Copies taken with interrupts masked, so the fields of one record belong
// together even while the check runs in an interrupt.
Totals     totals();
PanelStats panel(uint8_t panel);   // panel < kPanels
LastBad    lastBad();
TailStats  tail(uint8_t panel);    // panel < kPanels
// Temperature log period per panel in 100 ms units (kTailTempPeriodDefault at boot); 0 = on change.
uint8_t    tailTempPeriod();
void       setTailTempPeriod(uint8_t period_100ms);
// empty + none + mismatch of every panel, saturating at 65535 each.
void       badPerPanel(uint16_t out[kPanels]);
bool              known(uint8_t panel);       // an expected reply is stored for this panel
const uint8_t    *lastRaw(uint8_t panel);     // first 4 bytes of the panel's most recent reply (debug print only)

}  // namespace PanelReply
