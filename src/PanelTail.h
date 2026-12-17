#pragma once
// ---------------------------------------------------------------------------
// Panel reply tail: decode the 16-bit message a panel sends in bytes 4-5 of
// its normal 5-byte reply, after the 3-byte confirmation.
//
// Spec: panel-reply-tail-spec-2026-12-14.md, draft 2 (panel firmware session;
// not yet in the protocol documents). Panels without this feature send 00 00
// there, which decodes as "nothing".
//
//   W = (byte4 << 8) | byte5
//   bit 15     marker
//   marker 1:  bits 14-5 temperature, 0.1 C steps (0 = 0 C or below, 1022 =
//              102.2 C or above, 1023 never sent)
//   marker 0:  bits 14-12 type (0 nothing, 1 status flags, 2 error event,
//              3-6 unassigned, 7 reserved), bits 11-5 payload (7 bits)
//   bits 4-2   CRC-3 (x^3 + x + 1, init 0, no final XOR) over bits 15-5,
//              most significant bit first
//   bits 1-0   unused: the reply arrives up to 2 bits late, so on a 5-byte
//              block these bits are not received at all.
//
// This file has no Arduino dependency, so the decoder also compiles on a host
// (tests/host/panel_tail_host_test.cpp).
// ---------------------------------------------------------------------------

#include <stdint.h>

namespace PanelTail {

enum Kind : uint8_t {
  K_NOTHING  = 0,  // 00 00 in the used bits: no message
  K_TEMP     = 1,  // value = temperature in 0.1 C
  K_STATUS   = 2,  // value = status flags (kStatus*)
  K_ERROR    = 3,  // value = glyph slot of the error: 0 = ERR, 1-99 = PE01-PE99, 100-127 = CE (clamped)
  K_UNKNOWN  = 4,  // the check is right, the type is not one this build knows
  K_REJECTED = 5,  // wrong check, or the temperature code that is never sent
};

struct Message {
  uint8_t  kind;
  uint16_t value;
};

constexpr uint8_t  kMinReplyBytes = 5;     // received bytes needed to decode a tail
constexpr uint8_t  kMaxShiftBits  = 2;
constexpr uint16_t kUsedBitsMask  = 0xFFFC;
constexpr uint16_t kTempNeverSent = 1023;

// Status flags (type 1 payload).
constexpr uint8_t kStatusRestarted    = 0x01;  // first 10 s after the panel booted
constexpr uint8_t kStatusErrorShowing = 0x02;  // an error glyph is on the panel now
constexpr uint8_t kStatusErrorEvent   = 0x04;  // errors_shown increased
constexpr uint8_t kStatusQueueDrop    = 0x08;  // queue_drops increased
constexpr uint8_t kStatusScanFault    = 0x10;  // scan_faults increased
constexpr uint8_t kStatusPsramMissing = 0x20;  // PSRAM did not initialize
constexpr uint8_t kStatusMask         = 0x7F;

inline uint8_t crc3(uint16_t v11) {  // v11 = W >> 5
  uint8_t c = 0;
  for (int i = 10; i >= 0; --i) {
    const uint8_t b = (uint8_t)(((v11 >> i) & 1u) ^ ((c >> 2) & 1u));
    c = (uint8_t)(((c << 1) & 7u) ^ (b ? 0x3u : 0u));
  }
  return c;
}

// The tail word of a reply received `shift` bits late (0-2, the shift at
// which its first 3 bytes matched). `rx` holds at least kMinReplyBytes
// received bytes. Bits 1-0 of the result are always 0: with a shift they lie
// beyond the fifth received byte.
inline uint16_t word(const uint8_t *rx, uint8_t shift) {
  const uint32_t w = ((uint32_t)rx[3] << 8) | rx[4];
  return (uint16_t)((w << shift) & kUsedBitsMask);
}

inline Message decode(uint16_t w) {
  w &= kUsedBitsMask;
  if (w == 0) return { K_NOTHING, 0 };
  if (crc3((uint16_t)(w >> 5)) != ((w >> 2) & 7u)) return { K_REJECTED, 0 };
  if (w & 0x8000u) {
    const uint16_t temp = (uint16_t)((w >> 5) & 0x3FFu);
    if (temp == kTempNeverSent) return { K_REJECTED, 0 };
    return { K_TEMP, temp };
  }
  const uint8_t  type    = (uint8_t)((w >> 12) & 7u);
  const uint16_t payload = (uint16_t)((w >> 5) & 0x7Fu);
  if (type == 1) return { K_STATUS, payload };
  if (type == 2) return { K_ERROR, payload };
  return { K_UNKNOWN, (uint16_t)(((uint16_t)type << 8) | payload) };
}

}  // namespace PanelTail
