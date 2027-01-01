#ifndef REPLY_TAIL_LOGIC_H
#define REPLY_TAIL_LOGIC_H

#include <stdint.h>

// Arduino-free logic for the "reply tail": a typed 14-bit message carried in
// the two bytes that follow the 3-byte confirmation in every normal reply
// (they were always 00 00). Shared between the firmware and the host-side unit
// tests (test/test_tail_logic/), so this header must stay free of Arduino,
// pico-sdk, and Eigen includes.
//
// WIRE FORMAT (the controller side must match). W = (byte4 << 8) | byte5.
//   Temperature:  bit 15 = 1, bits 14..5 = temp (0.1 degC, 0..1022; 1023 is
//                 never sent so a bus stuck high is not a message),
//                 bits 4..2 = check, bits 1..0 = 0.
//   Other:        bit 15 = 0, bits 14..12 = type (0 = nothing, 7 reserved),
//                 bits 11..5 = payload, bits 4..2 = check, bits 1..0 = 0.
//   check:        CRC-3 (x^3 + x + 1, init 0, no final XOR) over bits 15..5,
//                 most significant bit first.
//   00 00 means "nothing to report"; it is what older firmware always sends.
//   Bits 1..0 are unused because the reply can reach the controller up to two
//   bits late, so on a 5-byte block they never arrive.
// A message is sent on at most one reply, with no acknowledgment: status
// repeats once a second and the 0x02 query holds the counters (16-bit,
// saturating). This is best-effort telemetry: a reply lost on the wire loses
// its message, and the panel queues a reply BEFORE it waits for the
// transaction, so the first tail after an idle bus is as old as the idle gap.
// The check catches every single-bit error but not every two-bit error, so the
// controller should also reject implausible jumps.
namespace Tail {

constexpr uint8_t  kTypeNone   = 0;
constexpr uint8_t  kTypeStatus = 1;
constexpr uint8_t  kTypeError  = 2;

constexpr uint16_t kTempMax    = 1022;   // 102.2 degC or above

// Status payload bits.
constexpr uint8_t kFlagRestarted    = 1u << 0;  // first kRestartedMs after boot
constexpr uint8_t kFlagErrorShowing = 1u << 1;  // an error glyph is displayed
constexpr uint8_t kFlagErrorEvent   = 1u << 2;  // errors_shown increased
constexpr uint8_t kFlagQueueDrop    = 1u << 3;  // queue_drops increased
constexpr uint8_t kFlagScanFault    = 1u << 4;  // scan_faults increased
constexpr uint8_t kFlagPsramMissing = 1u << 5;  // PSRAM did not initialize
constexpr uint8_t kEventFlags = kFlagErrorEvent | kFlagQueueDrop | kFlagScanFault;

constexpr uint32_t kRestartedMs    = 10000;  // how long `restarted` stays set
constexpr uint32_t kStatusPeriodMs = 1000;   // status repeats at this period
constexpr uint8_t  kEventHold      = 2;      // status messages an event flag lasts

inline uint8_t crc3(uint16_t v11) {
  uint8_t c = 0;
  for (int i = 10; i >= 0; --i) {
    uint8_t b = (uint8_t)(((v11 >> i) & 1u) ^ ((c >> 2) & 1u));
    c = (uint8_t)(((c << 1) & 7u) ^ (b ? 0x3u : 0u));
  }
  return c;
}

inline uint16_t pack(uint16_t v11) {
  return (uint16_t)((v11 << 5) | ((uint16_t)crc3(v11) << 2));
}

// temp: 0..kTempMax (clamped).
inline uint16_t encode_temp(uint16_t temp) {
  if (temp > kTempMax) temp = kTempMax;
  return pack((uint16_t)(0x400u | temp));
}

// type 1..7, payload 0..127. Type 0 is never encoded: "nothing" is 00 00.
inline uint16_t encode_msg(uint8_t type, uint8_t payload) {
  return pack((uint16_t)(((uint16_t)(type & 7u) << 7) | (payload & 0x7Fu)));
}

// Tenths of a degree C -> wire code, clamped to 0..kTempMax.
inline uint16_t temp_code(int16_t decidegc) {
  if (decidegc <= 0) return 0;
  if (decidegc >= (int16_t)kTempMax) return kTempMax;
  return (uint16_t)decidegc;
}

// What the firmware knows when it is about to queue a reply.
struct Inputs {
  uint32_t now_ms        = 0;      // time since boot
  bool     error_showing = false;
  bool     psram_missing = false;
  uint32_t errors_shown  = 0;      // counters: only increases are used
  uint32_t queue_drops   = 0;
  uint32_t scan_faults   = 0;
};

// Chooses the one message (or none) for the next reply. Use:
//   word = next(inputs)   before queuing the reply bytes; 0 = send 00 00
//   sent(now_ms)          after a transaction that clocked >= 5 bytes
// next() may be called again without sent(): the message was not delivered and
// is offered again (or replaced by a more urgent or newer one).
// Priority: error event, then status, then temperature. A status repeat with
// unchanged flags gives way to a waiting temperature when the last message
// sent was also a status, so sparse traffic (a block a second or slower)
// alternates the two and temperature is never starved.
class Scheduler {
 public:
  // A new temperature sample; replaces one still waiting.
  void note_temperature(int16_t decidegc) {
    temp_code_ = temp_code(decidegc);
    temp_pending_ = true;
  }

  // An error glyph was raised; code = glyph slot (1..99 = PE01..PE99).
  void note_error(uint8_t code) {
    error_code_ = (uint8_t)(code > 127u ? 127u : code);
    error_pending_ = true;
  }

  uint16_t next(const Inputs &in) {
    observe(in);
    if (error_pending_) {
      offered_ = Offered::Error;
      return encode_msg(kTypeError, error_code_);
    }
    const uint8_t f = flags(in);
    const bool changed = !status_sent_once_ || f != last_flags_;
    const bool repeat =
        (uint32_t)(in.now_ms - last_status_ms_) >= kStatusPeriodMs &&
        !(temp_pending_ && last_sent_was_status_);
    if (changed || repeat) {
      offered_ = Offered::Status;
      offered_flags_ = f;
      return encode_msg(kTypeStatus, f);
    }
    if (temp_pending_) {
      offered_ = Offered::Temp;
      offered_temp_ = temp_code_;
      return encode_temp(temp_code_);
    }
    offered_ = Offered::None;
    return 0;
  }

  // now_ms: when the transaction ended (not when the message was offered:
  // the firmware can wait a long time between the two).
  void sent(uint32_t now_ms) {
    if (offered_ != Offered::None)
      last_sent_was_status_ = offered_ == Offered::Status;
    switch (offered_) {
      case Offered::Error:
        error_pending_ = false;
        break;
      case Offered::Status:
        status_sent_once_ = true;
        last_flags_ = offered_flags_;
        last_status_ms_ = now_ms;
        if ((offered_flags_ & kFlagErrorEvent) && hold_error_) hold_error_--;
        if ((offered_flags_ & kFlagQueueDrop)  && hold_drop_)  hold_drop_--;
        if ((offered_flags_ & kFlagScanFault)  && hold_fault_) hold_fault_--;
        break;
      case Offered::Temp:
        // A newer sample noted since the offer stays pending.
        if (temp_code_ == offered_temp_) temp_pending_ = false;
        break;
      case Offered::None:
        break;
    }
    offered_ = Offered::None;
  }

 private:
  enum class Offered : uint8_t { None, Error, Status, Temp };

  // Latch counter increases as event flags that last kEventHold status
  // messages. The first call only records the starting values.
  void observe(const Inputs &in) {
    if (seen_) {
      if (in.errors_shown != errors_shown_) hold_error_ = kEventHold;
      if (in.queue_drops  != queue_drops_)  hold_drop_  = kEventHold;
      if (in.scan_faults  != scan_faults_)  hold_fault_ = kEventHold;
    }
    seen_ = true;
    errors_shown_ = in.errors_shown;
    queue_drops_  = in.queue_drops;
    scan_faults_  = in.scan_faults;
    if (in.now_ms >= kRestartedMs) restart_over_ = true;   // latched: no wrap
  }

  uint8_t flags(const Inputs &in) const {
    uint8_t f = 0;
    if (!restart_over_)   f |= kFlagRestarted;
    if (in.error_showing) f |= kFlagErrorShowing;
    if (hold_error_)      f |= kFlagErrorEvent;
    if (hold_drop_)       f |= kFlagQueueDrop;
    if (hold_fault_)      f |= kFlagScanFault;
    if (in.psram_missing) f |= kFlagPsramMissing;
    return f;
  }

  bool     temp_pending_ = false;
  uint16_t temp_code_ = 0;
  bool     error_pending_ = false;
  uint8_t  error_code_ = 0;

  bool     seen_ = false;
  uint32_t errors_shown_ = 0, queue_drops_ = 0, scan_faults_ = 0;
  uint8_t  hold_error_ = 0, hold_drop_ = 0, hold_fault_ = 0;
  bool     restart_over_ = false;

  bool     status_sent_once_ = false;
  uint8_t  last_flags_ = 0;
  uint32_t last_status_ms_ = 0;
  bool     last_sent_was_status_ = false;

  Offered  offered_ = Offered::None;
  uint8_t  offered_flags_ = 0;
  uint16_t offered_temp_ = 0;
};

}  // namespace Tail

#endif
