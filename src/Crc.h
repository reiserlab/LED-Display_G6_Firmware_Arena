#pragma once
#include <stdint.h>
#include <stddef.h>

// CRC primitives used by the G6 pattern-file reader.
//   - CRC-8/AUTOSAR : pattern-file header byte 17 (over header bytes 0-16)
//   - CRC-16/CCITT  : per-frame trailer (over {FR magic, frame index, blocks})
// Parameters and test vectors per g6_01-panel-protocol.md § CRC-8 algorithm
// and g6_04-pattern-file-format.md § Per-frame CRC-16.
namespace G6 {

// CRC-8/AUTOSAR: poly 0x2F, init 0xFF, refin=false, refout=false, xorout 0xFF.
// Universal check value 0xDF over the ASCII string "123456789".
// Byte-at-a-time table lookup (256 B table): the panel-reply check
// (PanelReply.h) runs this over every panel block of every frame.
namespace crc_detail {
struct Crc8Table {
  uint8_t t[256];
  constexpr Crc8Table() : t() {
    for (int i = 0; i < 256; ++i) {
      uint8_t c = (uint8_t)i;
      for (int bit = 0; bit < 8; ++bit) c = (c & 0x80) ? (uint8_t)((c << 1) ^ 0x2F) : (uint8_t)(c << 1);
      t[i] = c;
    }
  }
};
constexpr Crc8Table crc8_table{};
}  // namespace crc_detail

// Incremental form: start with crc8_autosar_init, feed the bytes in any number
// of calls, then XOR the result with crc8_autosar_xorout.
constexpr uint8_t crc8_autosar_init   = 0xFF;
constexpr uint8_t crc8_autosar_xorout = 0xFF;
constexpr uint8_t crc8_autosar_update(uint8_t crc, const uint8_t *data, size_t len) {
  for (size_t i = 0; i < len; ++i) crc = crc_detail::crc8_table.t[crc ^ data[i]];
  return crc;
}

constexpr uint8_t crc8_autosar(const uint8_t *data, size_t len) {
  return crc8_autosar_update(crc8_autosar_init, data, len) ^ crc8_autosar_xorout;
}

namespace crc_detail {
constexpr uint8_t crc8_check_input[9] = {'1', '2', '3', '4', '5', '6', '7', '8', '9'};
static_assert(crc8_autosar(crc8_check_input, 9) == 0xDF, "CRC-8/AUTOSAR check value");
}  // namespace crc_detail

// CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, refin=false, refout=false,
// xorout 0x0000. Universal check value 0x29B1 over the ASCII string
// "123456789".
namespace crc_detail {
struct Crc16Table {
  uint16_t t[256];
  constexpr Crc16Table() : t() {
    for (int i = 0; i < 256; ++i) {
      uint16_t c = (uint16_t)(i << 8);
      for (int bit = 0; bit < 8; ++bit) c = (c & 0x8000) ? (uint16_t)((c << 1) ^ 0x1021) : (uint16_t)(c << 1);
      t[i] = c;
    }
  }
};
constexpr Crc16Table crc16_table{};
}  // namespace crc_detail

// Byte-at-a-time table lookup (512 B table): about 8x faster than the bitwise
// loop, which cost roughly a third of a 16-level frame's SD load time.
// In pieces: crc = crc16_ccitt_false_update(0xFFFF, a, na); crc = ..._update(crc, b, nb).
inline uint16_t crc16_ccitt_false_update(uint16_t crc, const uint8_t *data, size_t len) {
  for (size_t i = 0; i < len; ++i) {
    crc = (uint16_t)((crc << 8) ^ crc_detail::crc16_table.t[(uint8_t)(crc >> 8) ^ data[i]]);
  }
  return crc;
}

inline uint16_t crc16_ccitt_false(const uint8_t *data, size_t len) {
  return crc16_ccitt_false_update(0xFFFF, data, len);
}

// CRC-32/ISO-HDLC (PKZIP): poly 0xEDB88320 (reflected), init 0xFFFFFFFF,
// xorout 0xFFFFFFFF. 4-bit nibble table (~64 B).
// Usage: crc = crc32_update(0xFFFFFFFFu, data, len) ^ 0xFFFFFFFFu
// Universal check value 0xCBF43926 over "123456789".
inline uint32_t crc32_update(uint32_t crc, const uint8_t *data, size_t len) {
  static const uint32_t T[16] = {
    0x00000000u, 0x1db71064u, 0x3b6e20c8u, 0x26d930acu,
    0x76dc4190u, 0x6b6b51f4u, 0x4db26158u, 0x5005713cu,
    0xedb88320u, 0xf00f9344u, 0xd6d6a3e8u, 0xcb61b38cu,
    0x9b64c2b0u, 0x86d3d2d4u, 0xa00ae278u, 0xbdbdf21cu,
  };
  for (size_t i = 0; i < len; ++i) {
    crc = T[(crc ^ data[i]) & 0xfu] ^ (crc >> 4);
    crc = T[(crc ^ (data[i] >> 4)) & 0xfu] ^ (crc >> 4);
  }
  return crc;
}

} // namespace G6
