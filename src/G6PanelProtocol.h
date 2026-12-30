#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string.h>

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

// Block sizes (header + cmd + pixel data + range byte).
constexpr uint16_t block_byte_count_gs2  = 53;
constexpr uint16_t block_byte_count_gs16 = 203;

// ---- Brightness range (the last byte of every display command) ----
// 0 = full, each step halves the light, 6 = 1/64. The panel shows nothing for
// a larger value (no error), so the old duty values 128 and 255 are dark. The
// controller never sends a value above range_max: it refuses the command or
// the frame instead. Ranges 5 and 6 need a panel image that has them.
// range_max is the ONLY place that holds the largest valid range.
constexpr uint8_t range_max = 6;
constexpr bool range_valid(uint8_t range) { return range <= range_max; }

// Per-trial range, TRIAL_PARAMS param[11]: 0 (or an absent byte) = the byte
// stored in the pattern, 1..range_max+1 = range 0..range_max. Anything larger
// is refused.
constexpr uint8_t trial_range_stored = 0;
constexpr bool    trial_range_param_valid(uint8_t param) { return param <= range_max + 1; }
constexpr bool    trial_range_param_overrides(uint8_t param) { return param != trial_range_stored; }
constexpr uint8_t trial_range_from_param(uint8_t param) { return (uint8_t)(param - 1); }

// First block of `block_count` display blocks whose range byte (the last byte
// of the block) is above range_max, or -1 when all are valid. A pattern file
// or a streamed frame written for the retired duty byte fails this.
inline int first_block_with_bad_range(const uint8_t *blocks, uint16_t block_count,
                                      uint16_t block_byte_count) {
  if (block_byte_count == 0) return -1;
  for (uint16_t p = 0; p < block_count; ++p) {
    if (!range_valid(blocks[(uint32_t)p * block_byte_count + block_byte_count - 1])) return (int)p;
  }
  return -1;
}

// ---- V2 (header 0x02/0x82) — PSRAM-backed display (LAB-41/42) ----
// The controller sends a 16-bit LE PSRAM frame index; the panel renders its
// locally-stored frame at that index. Low nibble = display mode (0 Oneshot /
// 1 Persistent / 2 Triggered / 3 Gated), same encoding as v1. The 0x6x set
// appends an explicit range byte; 0x5x uses the byte stored with the frame.
// The controller sends the 0x6x set only (issue #40); 0x5x is kept here for
// reference until the panel firmware drops it.
constexpr uint8_t header_version_v2                 = 0x02;  // parity 0
constexpr uint8_t header_version_v2_with_parity_bit = 0x82;  // parity 1

constexpr uint8_t cmd_disp_psram_oneshot   = 0x50;
constexpr uint8_t cmd_disp_psram_persist   = 0x51;
constexpr uint8_t cmd_disp_psram_triggered = 0x52;
constexpr uint8_t cmd_disp_psram_gated     = 0x53;
constexpr uint8_t cmd_disp_psram_range_oneshot = 0x60;  // + range byte; 0x61..0x63 follow modes

// Every display-opcode family encodes the panel display mode in the low 2 bits:
//   base+0 = oneshot, +1 = persist, +2 = triggered, +3 = gated.
// `base` is the family's oneshot opcode (cmd_disp_2lvl_oneshot / _16lvl_oneshot /
// _psram_oneshot). `mode` is the SET_PANEL_DISPLAY_MODE value (0-3); out-of-range
// falls back to persist (1). This is the single point that maps mode → opcode.
inline uint8_t disp_opcode_with_mode(uint8_t base, uint8_t mode) {
  return base | (uint8_t)((mode < 4) ? mode : 1);
}

// V2 block sizes: header + cmd + 16-bit LE index [+ 1 range byte].
constexpr uint16_t block_byte_count_psram      = 4;
constexpr uint16_t block_byte_count_psram_range = 5;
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
// byte. SET_TRIG_WINDOWS 0x07: [hdr, 0x07, action, flags, 4 x u16 LE ns, crc8]
// (flags bit 0 = Triggered fires on the rising edge, 0 = falling; bits 1-7 = 0);
// SET_PANEL_INFO 0x08: [hdr, 0x08, action, 00, type u16, serial u32, date
// u16, crc8]. Their crc8 is CRC-8/AUTOSAR over the command id and the 10
// bytes after it (0x05's covers the 10 bytes only). Actions as 0x05; 0x08
// has no action 0.
//   Page 1 payload after the format byte: flags, active trigger flags (as
//   0x07 byte [1]), active windows (8), stored trigger flags (FF = no stored
//   table), stored windows (8). Flags: bit0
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
constexpr uint8_t  trig_edge_rising                 = 1u << 0;  // 0x07 byte [1]: Triggered fires on the rising edge
constexpr uint8_t  trig_edge_flags_mask             = trig_edge_rising;  // every other bit must be 0
constexpr uint8_t  info_flag_valid                  = 1u << 1;

// Compute the parity bit (0 or 1) over a candidate message. The header byte
// is passed *without* its own parity bit (i.e. version bits only); the parity
// is set so the popcount across {version_bits, cmd, payload} is even.
//
// The parity of a sum of bit counts is the parity of the XOR of the values,
// so the bytes are folded together first, four at a time, and counted once.
// Counting each byte cost 25 processor cycles a byte: 0.33 ms for one pass
// over a 16-level frame of 40 panels (8120 bytes), and a frame read from the
// SD card is stamped twice (display mode, per-trial range). Measured on the
// bench, 2026-12-30; debug/overnight-test-results-2026-12-30.md, finding 8.
inline uint8_t compute_parity_bit(uint8_t version_byte,
                                  uint8_t cmd,
                                  const uint8_t *payload,
                                  size_t payload_len) {
  uint32_t fold = (uint32_t)(version_byte & 0x7F) ^ (uint32_t)cmd;
  size_t i = 0;
  for (; i + 4 <= payload_len; i += 4) {
    uint32_t word;
    memcpy(&word, payload + i, sizeof(word));   // any alignment
    fold ^= word;
  }
  for (; i < payload_len; ++i) fold ^= payload[i];
  return (uint8_t)(__builtin_popcount(fold) & 1);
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
// `cmd_id` selects mode + block shape; `range` is used only for the 0x6x
// opcodes, which carry it. Returns the block byte count (4 or 5).
inline uint16_t build_psram_index_block(uint8_t *block, uint16_t index,
                                        uint8_t cmd_id, uint8_t range) {
  bool explicit_range = (cmd_id & 0xF0) == 0x60;
  block[0] = header_version_v2;          // parity stamped below
  block[1] = cmd_id;
  block[2] = (uint8_t)(index & 0xFF);
  block[3] = (uint8_t)((index >> 8) & 0xFF);
  uint16_t len = block_byte_count_psram;
  if (explicit_range) { block[4] = range; len = block_byte_count_psram_range; }
  stamp_header_parity(block, len);
  return len;
}

} // namespace G6
