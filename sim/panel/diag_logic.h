#ifndef DIAG_LOGIC_H
#define DIAG_LOGIC_H

#include <stddef.h>
#include <stdint.h>

// Arduino-free logic for the v3 0x02 "Query diagnostics" command: the
// temperature filter, the ADC-count -> temperature conversion, and the reply
// layout. Shared between the firmware (diag.cpp) and the host-side unit tests
// (test/test_diag_logic/), so this header must stay free of Arduino, pico-sdk,
// and Eigen includes.
//
// WIRE PROTOCOL (the controller side must match).
//   Query:  [0x03|parity] [0x02] [0x00 0x00 0x00]   (v3 header, 3 reserved
//           bytes = 5 bytes total). The length is deliberate: the panel queues
//           5 bytes on CIPO before every transaction (3-byte confirmation + 2
//           fillers), and a shorter message would leave some of them in the TX
//           FIFO, ahead of the reply.
//   Reply:  driven on the controller's NEXT transaction on this panel, exactly
//           like an ISP reply:  [status(1)] [payload(20)] [crc8]  = 22 bytes.
//           CRC-8/AUTOSAR over status + payload; status 0 == OK. The panel
//           queues 2 filler bytes after the CRC; the controller must clock
//           kReplyReadLen (24) bytes so none is left to shift the next
//           confirmation.
//   Payload (little-endian), format 1:
//     [0]      format         = kReplyFormat
//     [1..2]   temp_avg       int16, 0.1 degC, smoothed (see TempFilter);
//                             kTempInvalid if no sample has been taken yet
//     [3..4]   temp_last      int16, 0.1 degC, most recent sample
//     [5..6]   samples        uint16, samples since boot (saturating)
//     [7..10]  msg_count      uint32, SPI messages seen since boot (saturating)
//     [11..12] queue_drops    uint16, display-queue overflows (saturating)
//     [13..14] errors_shown   uint16, error glyphs raised (saturating)
//     [15..16] frames_skipped uint16, frames dropped by the display's
//                             drain-to-latest (saturating)
//     [17]     sample_us_max  uint8, longest single temperature sample
//                             (ADC read + filter update) in microseconds since
//                             boot (saturating)
//     [18..19] scan_faults    uint16, display-scanner self-heal timeouts since
//                             boot (saturating); should stay 0
//   Controller rules:
//     - Clock the reply read at 2 MHz or less (the ISP reply rate). The panel
//       holds 8 reply bytes in its TX FIFO and refills the rest by polling
//       from core 0, so at a high clock an interrupt on the panel can let the
//       FIFO run empty mid-reply.
//     - Send the query and read the reply back to back on the same panel.
//       Whatever arrives next on this panel is consumed as the reply read: a
//       display frame sent instead is lost, and a chip-select pulse with no
//       clocks (the bus-paired panel being addressed) discards the reply.
//     - Allow the panel time to arm the reply before the read (the ISP reader's
//       wait applies; the panel needs well under 100 us).
//   The query is answered even while an error glyph is showing.
namespace Diag {

constexpr uint8_t kReplyFormat     = 1;
constexpr size_t  kReplyPayloadLen = 20;
constexpr size_t  kReplyLen        = 1 + kReplyPayloadLen + 1;  // status+payload+crc
constexpr size_t  kReplyReadLen    = kReplyLen + 2;             // + the 2 queued fillers
constexpr size_t  kQueryLen        = 5;                         // header+cmd+3 reserved
constexpr int16_t kTempInvalid     = INT16_MIN;

// Exponential moving average over raw 12-bit ADC counts, alpha = 1/2^kEmaShift.
// It is weighted per SAMPLE, not per unit time: the panel samples only after a
// transaction (at most once per interval) and once per query, so the smoothing
// spans the last ~8 samples whatever their spacing. While frames stream that
// is ~0.8 s at the default 100 ms interval; on an idle bus it is the last ~8
// queries. The first sample seeds the average (no start-up ramp from zero).
constexpr uint8_t kEmaShift = 3;

struct TempFilter {
  uint32_t acc     = 0;   // average, scaled by 2^kEmaShift
  uint16_t samples = 0;   // saturating count
  uint16_t last    = 0;   // most recent raw sample

  void add(uint16_t raw) {
    last = raw;
    if (samples == 0) {
      acc = (uint32_t)raw << kEmaShift;
    } else {
      acc = acc - (acc >> kEmaShift) + raw;
    }
    if (samples != UINT16_MAX) samples++;
  }

  // Rounded average in raw ADC counts.
  uint16_t average() const {
    return (uint16_t)((acc + (1u << (kEmaShift - 1))) >> kEmaShift);
  }
};

// RP2350 on-die sensor (datasheet): V = 0.706 V at 27 degC, -1.721 mV/degC,
// 12-bit ADC against a 3.3 V reference. Returns tenths of a degree C, rounded.
// Absolute accuracy is several degC without per-chip calibration (it scales
// with the ADC reference); panel-to-panel trends are the useful part.
inline int16_t raw_to_decidegc(uint16_t raw) {
  float v = (float)raw * 3.3f / 4096.0f;
  float t = 27.0f - (v - 0.706f) / 0.001721f;
  float d = t * 10.0f;
  if (d >  32767.0f) return INT16_MAX;
  if (d < -32767.0f) return (int16_t)-32767;   // INT16_MIN is kTempInvalid
  return (int16_t)(d >= 0.0f ? d + 0.5f : d - 0.5f);
}

struct Snapshot {
  int16_t  temp_avg      = kTempInvalid;
  int16_t  temp_last     = kTempInvalid;
  uint16_t samples       = 0;
  uint32_t msg_count     = 0;
  uint16_t queue_drops   = 0;
  uint16_t errors_shown  = 0;
  uint16_t frames_skipped = 0;
  uint8_t  sample_us_max = 0;
  uint16_t scan_faults   = 0;
};

inline uint16_t sat16(uint64_t v) { return v > UINT16_MAX ? UINT16_MAX : (uint16_t)v; }
inline uint32_t sat32(uint64_t v) { return v > UINT32_MAX ? UINT32_MAX : (uint32_t)v; }

// CRC-8/AUTOSAR (poly 0x2F, init 0xFF, xorout 0xFF): same algorithm as the ISP
// replies and the 3-byte confirmation slot.
inline uint8_t crc8(const uint8_t *d, size_t n) {
  uint8_t c = 0xFF;
  for (size_t i = 0; i < n; ++i) {
    c ^= d[i];
    for (int b = 0; b < 8; ++b)
      c = (c & 0x80) ? (uint8_t)((c << 1) ^ 0x2F) : (uint8_t)(c << 1);
  }
  return c ^ 0xFF;
}

inline void put16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }
inline void put32(uint8_t *p, uint32_t v) { put16(p, (uint16_t)v); put16(p + 2, (uint16_t)(v >> 16)); }

// Build the full reply [status][payload][crc8] into out[kReplyLen].
inline void pack_reply(const Snapshot &s, uint8_t status, uint8_t *out) {
  out[0] = status;
  uint8_t *p = out + 1;
  p[0] = kReplyFormat;
  put16(p + 1,  (uint16_t)s.temp_avg);
  put16(p + 3,  (uint16_t)s.temp_last);
  put16(p + 5,  s.samples);
  put32(p + 7,  s.msg_count);
  put16(p + 11, s.queue_drops);
  put16(p + 13, s.errors_shown);
  put16(p + 15, s.frames_skipped);
  p[17] = s.sample_us_max;
  put16(p + 18, s.scan_faults);
  out[kReplyLen - 1] = crc8(out, kReplyLen - 1);
}

}  // namespace Diag

#endif
