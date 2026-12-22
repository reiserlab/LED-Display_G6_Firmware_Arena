#pragma once
#include <stdint.h>
#include <stddef.h>

// G6 panel protocol v1 wire constants and helpers.
// See: public/docs/development/g6_01-panel-protocol.md
namespace G6 {

// Header byte: bits 0..6 = protocol version, bit 7 = even parity over the
// entire message (version bits + cmd + payload, parity bit excluded).
constexpr uint8_t header_version_v1                  = 0x01;  // parity 0
constexpr uint8_t header_version_v1_with_parity_bit  = 0x81;  // parity 1

// V1 display opcodes — all four panel display modes at both grayscale levels.
// The active mode is selected by SET_PANEL_DISPLAY_MODE (0x1B); default = persist.
constexpr uint8_t cmd_disp_2lvl_oneshot    = 0x10;
constexpr uint8_t cmd_disp_2lvl_persist    = 0x11;
constexpr uint8_t cmd_disp_2lvl_triggered  = 0x12;
constexpr uint8_t cmd_disp_2lvl_gated      = 0x13;
constexpr uint8_t cmd_disp_16lvl_oneshot   = 0x30;
constexpr uint8_t cmd_disp_16lvl_persist   = 0x31;
constexpr uint8_t cmd_disp_16lvl_triggered = 0x32;
constexpr uint8_t cmd_disp_16lvl_gated     = 0x33;

// Block sizes (header + cmd + pixel data + duty_cycle).
constexpr uint16_t block_byte_count_gs2  = 53;
constexpr uint16_t block_byte_count_gs16 = 203;

// ---- V2 (header 0x02/0x82) — PSRAM-backed display (LAB-41/42) ----
// The controller sends a 16-bit LE PSRAM frame index; the panel renders its
// locally-stored frame at that index. Low nibble = display mode (0 Oneshot /
// 1 Persistent / 2 Triggered / 3 Gated), same encoding as v1. The 0x6x set
// appends an explicit duty_cycle byte; 0x5x uses the duty stored with the frame.
// The controller sends the 0x6x set only (issue #40); 0x5x is kept here for
// reference until the panel firmware drops it.
constexpr uint8_t header_version_v2                 = 0x02;  // parity 0
constexpr uint8_t header_version_v2_with_parity_bit = 0x82;  // parity 1

constexpr uint8_t cmd_disp_psram_oneshot   = 0x50;
constexpr uint8_t cmd_disp_psram_persist   = 0x51;
constexpr uint8_t cmd_disp_psram_triggered = 0x52;
constexpr uint8_t cmd_disp_psram_gated     = 0x53;
constexpr uint8_t cmd_disp_psram_duty_oneshot = 0x60;  // +duty; 0x61..0x63 follow modes

// Every display-opcode family encodes the panel display mode in the low 2 bits:
//   base+0 = oneshot, +1 = persist, +2 = triggered, +3 = gated.
// `base` is the family's oneshot opcode (cmd_disp_2lvl_oneshot / _16lvl_oneshot /
// _psram_oneshot). `mode` is the SET_PANEL_DISPLAY_MODE value (0-3); out-of-range
// falls back to persist (1). This is the single point that maps mode → opcode.
inline uint8_t disp_opcode_with_mode(uint8_t base, uint8_t mode) {
  return base | (uint8_t)((mode < 4) ? mode : 1);
}

// V2 block sizes: header + cmd + 16-bit LE index [+ 1 duty byte].
constexpr uint16_t block_byte_count_psram      = 4;
constexpr uint16_t block_byte_count_psram_duty = 5;
// build_psram_index_block() is defined below, after stamp_header_parity().

// ---- V3 (header 0x03/0x83) — panel diagnostics query ----
// A 5-byte query [hdr, 0x02, 00 00 00]. The panel answers on the NEXT
// transaction to it, two-phase like ISP: [status][20 payload][CRC-8/AUTOSAR
// over status + payload] = 22 bytes, followed by 2 filler bytes; the reader
// must clock all 24. Only panel firmware with the query answers it; older
// firmware takes the header as a wrong protocol version and shows PE04.
constexpr uint8_t  header_version_v3            = 0x03;
constexpr uint8_t  cmd_panel_diag               = 0x02;
constexpr uint16_t block_byte_count_panel_diag  = 5;
constexpr uint16_t panel_diag_reply_byte_count  = 22;  // status + 20 + crc
constexpr uint16_t panel_diag_read_byte_count   = 24;  // reply + 2 fillers

// ---- V3 — bank-window table (panel firmware bank_store_logic.h) ----
// SET 0x05: [hdr, 0x05, action, mode, 4 x u16 LE ns, crc8] = 13 bytes; the
// crc8 is CRC-8/AUTOSAR over the 10 bytes action..last window. The panel
// answers with its normal confirmation and is deaf for about 200 ms after
// action 1 or 2 (about 1 s for the first store on a panel whose filesystem
// was never formatted). GET 0x06: a 5-byte query answered like the
// diagnostics query (22 bytes + 2 fillers on the next transaction).
constexpr uint8_t  cmd_panel_set_bank_windows       = 0x05;
constexpr uint8_t  cmd_panel_get_bank_windows       = 0x06;
constexpr uint16_t block_byte_count_set_bank_windows = 13;
constexpr uint8_t  bank_window_count                = 4;
constexpr uint8_t  bank_action_apply                = 0;  // RAM only
constexpr uint8_t  bank_action_store                = 1;  // apply and store
constexpr uint8_t  bank_action_erase                = 2;  // erase the stored record
constexpr uint32_t bank_window_max_ns               = 45000;
constexpr uint32_t bank_window_total_max_ns         = 48000;
// Reply payload offsets (after the panel status byte).
constexpr uint8_t  bank_reply_format                = 1;
constexpr uint8_t  bank_flag_applied                = 1u << 0;
constexpr uint8_t  bank_flag_stored_valid           = 1u << 1;
constexpr uint8_t  bank_flag_match_default          = 1u << 3;
constexpr uint8_t  bank_flag_store_failed           = 1u << 4;

// ---- V3 — Triggered table, panel label, identity (panel bank_store_logic.h) ----
// GET 0x06 takes a page in its first payload byte: 0 scan mode + standard
// table (format 1, above), 1 Triggered table (format 2), 2 identity (format
// 3). Firmware without pages answers every page with page 0: check the format
// byte. SET_TRIG_WINDOWS 0x07: [hdr, 0x07, action, 00, 4 x u16 LE ns, crc8];
// SET_PANEL_INFO 0x08: [hdr, 0x08, action, 00, type u16, serial u32, date
// u16, crc8]. Their crc8 is CRC-8/AUTOSAR over the command id and the 10
// bytes after it (0x05's covers the 10 bytes only). Actions as 0x05; 0x08
// has no action 0.
//   Page 1 payload after the format byte: flags, 00, active windows (8), 00
//   if a stored table exists else FF, stored windows (8). Flags: bit0
//   applied, bit1 stored table valid, bit2 set and equal to the stored one,
//   bit3 no table set (the windows are derived: standard / 3), bit4 last
//   store or erase failed.
//   Page 2: flags (bit0 applied, bit1 label valid, bit4 last store or erase
//   failed), chip id (8), type u16, serial u32, date u16 (days since
//   2000-01-01), configuration checksum u16.
constexpr uint8_t  cmd_panel_set_trig_windows       = 0x07;
constexpr uint8_t  cmd_panel_set_info               = 0x08;
constexpr uint8_t  bank_page_standard               = 0;
constexpr uint8_t  bank_page_trig                   = 1;
constexpr uint8_t  bank_page_identity               = 2;
constexpr uint8_t  trig_reply_format                = 2;
constexpr uint8_t  identity_reply_format            = 3;
constexpr uint8_t  trig_flag_derived                = 1u << 3;
constexpr uint8_t  info_flag_valid                  = 1u << 1;

// Compute the parity bit (0 or 1) over a candidate message. The header byte
// is passed *without* its own parity bit (i.e. version bits only); the parity
// is set so the popcount across {version_bits, cmd, payload} is even.
inline uint8_t compute_parity_bit(uint8_t version_byte,
                                  uint8_t cmd,
                                  const uint8_t *payload,
                                  size_t payload_len) {
  uint8_t version_bits = version_byte & 0x7F;
  int ones = __builtin_popcount(version_bits) + __builtin_popcount(cmd);
  for (size_t i = 0; i < payload_len; ++i) {
    ones += __builtin_popcount(payload[i]);
  }
  return ones & 1;
}

// Validate the parity bit on a wire-format message (header byte first).
// Returns true if parity is correct.
inline bool validate_parity(const uint8_t *msg, size_t msg_len) {
  if (msg_len < 2) return false;
  uint8_t header = msg[0];
  uint8_t expected = compute_parity_bit(header, msg[1], msg + 2, msg_len - 2);
  uint8_t actual   = (header >> 7) & 0x01;
  return expected == actual;
}

// Stamp a parity-correct header byte into msg[0] for a buffer that already
// has {version_only_header, cmd, payload...} laid out.
inline void stamp_header_parity(uint8_t *msg, size_t msg_len) {
  if (msg_len < 2) return;
  uint8_t version = msg[0] & 0x7F;
  uint8_t p = compute_parity_bit(version, msg[1], msg + 2, msg_len - 2);
  msg[0] = version | (p << 7);
}

// Lay out a V2 "display PSRAM index" block into `block` and stamp parity.
// `cmd_id` selects mode + duty shape; `duty` is used only for the 0x6x
// explicit-duty opcodes. Returns the block byte count (4 or 5).
inline uint16_t build_psram_index_block(uint8_t *block, uint16_t index,
                                        uint8_t cmd_id, uint8_t duty) {
  bool explicit_duty = (cmd_id & 0xF0) == 0x60;
  block[0] = header_version_v2;          // parity stamped below
  block[1] = cmd_id;
  block[2] = (uint8_t)(index & 0xFF);
  block[3] = (uint8_t)((index >> 8) & 0xFF);
  uint16_t len = block_byte_count_psram;
  if (explicit_duty) { block[4] = duty; len = block_byte_count_psram_duty; }
  stamp_header_parity(block, len);
  return len;
}

} // namespace G6
