#ifndef BANK_STORE_LOGIC_H
#define BANK_STORE_LOGIC_H

#include <stddef.h>
#include <stdint.h>

#include "bank_logic.h"

// Arduino-free logic for the stored scan configuration (scan mode + the
// bank-window table), the Triggered table and the panel-info record, and the
// v3 commands that set and read them (0x05 to 0x08). Shared by
// the firmware (bank_store.cpp) and the host unit tests
// (test/test_bank_store_logic/): keep it free of Arduino, pico-sdk and Eigen.
//
// The scan configuration is per panel: which LEDs a panel carries decides its
// scan mode, window table and dead times. One firmware image serves every
// panel: the type code of the stored panel-info record selects a row of
// panel_types.h ("the row of the type" below), and a stored scan record
// overrides the row's mode and table. A panel with no known type shows no
// frame (PE06; panel_types.h). The records live in the panel's LittleFS
// region, which a firmware update (ISP or USB) leaves alone.
//
// WIRE PROTOCOL (the controller side must match).
//
//   SET_BANK_WINDOWS  0x05, v3 header, 11-byte payload (13 bytes in all):
//     [0]     action   0 = apply now, do not store (lost at the next reboot)
//                      1 = apply now and store
//                      2 = erase the stored record and return to the row of
//                          the type now (bytes 1..9 are ignored)
//     [1]     mode     0 = one LED type on the whole panel, 1 = one LED
//                      type per column (bank windows); scan_logic.h
//     [2..9]  window   4 x uint16 little-endian, ns a bank is lit per
//                      row at gray level 15 and range 0, banks 0..3 (the LED
//                      colors of a bank depend on the panel type). Limits:
//                      bank_logic.h (one window at most 45000, the four
//                      together at most 48000).
//     [10]    check    CRC-8/AUTOSAR over payload bytes 0..9. The message
//                      parity bit alone would let a two-bit error turn a
//                      store into an erase; this command changes flash, so it
//                      carries its own check. Required for every action.
//     Reply: the normal 3-byte confirmation. A payload that fails the checks
//     changes nothing and shows the PE05 glyph. Read the result back with
//     GET_BANK_WINDOWS; the confirmation alone does not prove it was applied.
//     Storing writes flash: the panel does not answer for up to about 200 ms
//     after action 1 or 2 (about 1 s the first time on a panel whose
//     filesystem was never formatted), and its display blinks once. Send
//     nothing to that panel in that time. (Storing the table that is already
//     stored writes nothing.) The new record replaces the old one in one
//     step: a power loss during a store leaves the old record or the new one.
//     A stored record outlives firmware updates in both directions: erase it
//     (action 2) to get a panel back to the row of its type. Erase touches
//     this record only: a stored Triggered table or panel-info record stays
//     (erase those with 0x07 and 0x08).
//     A panel with no known type refuses actions 0 and 1 (PE05): it runs
//     the neutral scan only. Its stored record is kept and applies once the
//     panel has a type; action 2 is accepted. The same holds for 0x07.
//     Store or erase only with the display stopped: the flash write parks
//     the scan, so a Triggered display would miss or delay trigger edges.
//
//   GET_BANK_WINDOWS  0x06, v3 header, 3-byte payload (5 bytes in all):
//     [0] page: 0 = scan mode + standard table (below), 1 = Triggered table,
//     2 = panel identity (both further down). [1..2] reserved, 0. An unknown
//     page changes nothing and shows the PE05 glyph.
//     Reply: driven on the controller's NEXT transaction on this panel, like
//     the 0x02 diagnostics reply and with the same length:
//     [status(1)] [payload(20)] [crc8] = 22 bytes; clock 24. CRC-8/AUTOSAR
//     over status + payload; status 0 = OK. The controller rules of the 0x02
//     query apply (diag_logic.h): 2 MHz or less, query and read back to back.
//     Payload, format 1:
//       [0]      format = kReplyFormat
//       [1]      flags  bit 0 the scan runs the active configuration
//                       bit 1 a valid stored record exists
//                       bit 2 active configuration == stored record
//                       bit 3 active configuration == the row of the type
//                             (the neutral scan on a panel with no known type)
//                       bit 4 the last store or erase failed, or the stored
//                             record was there at boot and did not read as
//                             valid; what the flash holds is then not known
//                             for certain
//       [2]      active mode (0 one type, 1 bank windows)
//       [3..10]  active windows, 4 x uint16 little-endian, ns
//       [11]     stored mode, kNoStoredMode (0xFF) if there is no record
//       [12..19] stored windows, 0 if there is no record
//     Answered while an error glyph is showing.
namespace BankStore {

constexpr size_t  kSetPayloadLen   = 11;
constexpr size_t  kSetCheckedLen   = 10;   // bytes covered by the check byte
constexpr size_t  kQueryLen        = 5;
constexpr uint8_t kReplyFormat     = 1;
constexpr size_t  kReplyPayloadLen = 20;
constexpr size_t  kReplyLen        = 1 + kReplyPayloadLen + 1;
constexpr size_t  kReplyReadLen    = kReplyLen + 2;
constexpr uint8_t kNoStoredMode    = 0xFF;

constexpr uint8_t kActionApply = 0;
constexpr uint8_t kActionStore = 1;
constexpr uint8_t kActionErase = 2;

constexpr uint8_t kFlagApplied      = 1u << 0;
constexpr uint8_t kFlagStoredValid  = 1u << 1;
constexpr uint8_t kFlagMatchStored  = 1u << 2;
constexpr uint8_t kFlagMatchDefault = 1u << 3;
constexpr uint8_t kFlagStoreFailed  = 1u << 4;

// A scan configuration as it travels and as it is stored.
struct Config {
  uint8_t  mode = 0;                       // 0 one type, 1 bank windows
  uint16_t window_ns[Bank::kNumBanks] = {0, 0, 0, 0};
};

inline bool same(const Config &a, const Config &b) {
  if (a.mode != b.mode) return false;
  for (int k = 0; k < Bank::kNumBanks; k++)
    if (a.window_ns[k] != b.window_ns[k]) return false;
  return true;
}

inline uint16_t get16(const uint8_t *p) { return (uint16_t)(p[0] | (p[1] << 8)); }
inline void put16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); }

// Mode and window limits. Both scan modes use the table.
inline bool valid(const Config &c) {
  return c.mode <= 1 && Bank::check_windows(c.window_ns) == Bank::WindowCheck::Ok;
}

// CRC-8/AUTOSAR (poly 0x2F, init 0xFF, xorout 0xFF), as in every panel reply.
inline uint8_t crc8(const uint8_t *d, size_t n) {
  uint8_t c = 0xFF;
  for (size_t i = 0; i < n; ++i) {
    c ^= d[i];
    for (int b = 0; b < 8; ++b)
      c = (c & 0x80) ? (uint8_t)((c << 1) ^ 0x2F) : (uint8_t)(c << 1);
  }
  return c ^ 0xFF;
}

// Parse a SET payload (kSetPayloadLen bytes). Returns false if the check byte
// is wrong, the action is unknown or, for actions 0 and 1, the configuration
// fails valid(). `cfg` is untouched for erase and on false.
inline bool parse_set(const uint8_t *payload, uint8_t &action, Config &cfg) {
  if (crc8(payload, kSetCheckedLen) != payload[kSetCheckedLen]) return false;
  action = payload[0];
  if (action == kActionErase) return true;
  if (action != kActionApply && action != kActionStore) return false;
  Config c;
  c.mode = payload[1];
  for (int k = 0; k < Bank::kNumBanks; k++) c.window_ns[k] = get16(payload + 2 + 2 * k);
  if (!valid(c)) return false;
  cfg = c;
  return true;
}

// ---- Stored record ---------------------------------------------------------
// 16 bytes: 'B' 'W', version, mode, 4 x uint16 LE, 2 reserved (0), CRC-16.
constexpr size_t  kRecordLen     = 16;
constexpr uint8_t kRecordVersion = 1;

// CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF). Check value 0x29B1.
inline uint16_t crc16(const uint8_t *d, size_t n) {
  uint16_t c = 0xFFFF;
  for (size_t i = 0; i < n; ++i) {
    c ^= (uint16_t)(d[i] << 8);
    for (int b = 0; b < 8; ++b)
      c = (c & 0x8000) ? (uint16_t)((c << 1) ^ 0x1021) : (uint16_t)(c << 1);
  }
  return c;
}

inline void pack_record(const Config &c, uint8_t out[kRecordLen]) {
  out[0] = 'B'; out[1] = 'W'; out[2] = kRecordVersion; out[3] = c.mode;
  for (int k = 0; k < Bank::kNumBanks; k++) put16(out + 4 + 2 * k, c.window_ns[k]);
  out[12] = 0; out[13] = 0;
  put16(out + 14, crc16(out, 14));
}

// False for a wrong length, tag, version or CRC, or a configuration that
// fails valid() (so a record from a build with looser limits is not used).
inline bool unpack_record(const uint8_t *in, size_t len, Config &cfg) {
  if (len != kRecordLen) return false;
  if (in[0] != 'B' || in[1] != 'W' || in[2] != kRecordVersion) return false;
  if (get16(in + 14) != crc16(in, 14)) return false;
  Config c;
  c.mode = in[3];
  for (int k = 0; k < Bank::kNumBanks; k++) c.window_ns[k] = get16(in + 4 + 2 * k);
  if (!valid(c)) return false;
  cfg = c;
  return true;
}

// ---- GET reply -------------------------------------------------------------
struct State {
  Config active;                 // what was last requested of the scan
  bool   applied      = false;   // the scan has picked it up
  bool   stored_valid = false;
  Config stored;
  Config build_default;
  bool   store_failed = false;
};

inline uint8_t flags_of(const State &s) {
  uint8_t f = 0;
  if (s.applied) f |= kFlagApplied;
  if (s.stored_valid) f |= kFlagStoredValid;
  if (s.stored_valid && same(s.active, s.stored)) f |= kFlagMatchStored;
  if (same(s.active, s.build_default)) f |= kFlagMatchDefault;
  if (s.store_failed) f |= kFlagStoreFailed;
  return f;
}

// Build the full reply [status][payload][crc8] into out[kReplyLen].
inline void pack_reply(const State &s, uint8_t status, uint8_t *out) {
  out[0] = status;
  uint8_t *p = out + 1;
  p[0] = kReplyFormat;
  p[1] = flags_of(s);
  p[2] = s.active.mode;
  for (int k = 0; k < Bank::kNumBanks; k++) put16(p + 3 + 2 * k, s.active.window_ns[k]);
  p[11] = s.stored_valid ? s.stored.mode : kNoStoredMode;
  for (int k = 0; k < Bank::kNumBanks; k++)
    put16(p + 12 + 2 * k, s.stored_valid ? s.stored.window_ns[k] : (uint16_t)0);
  out[kReplyLen - 1] = crc8(out, kReplyLen - 1);
}

// ============================================================================
// Triggered table, panel identity and the configuration checksum.
//
// TRIGGERED TABLE. In bank-window mode a Triggered pattern (one row per
// trigger edge, the 2P line-sync mode) lights each bank for the Triggered
// table's time (ns per row at level 15 and range 0; the range byte scales it
// as it does the standard table). A bank with time 0 stays dark. The ROW a
// trigger starts is longer than the sum of the four: Scan::row_cycles()
// (scan_logic.h), at range 0 the sum + 0.3 us per lit bank + 0.5 us per dark
// bank + 0.07 us, give or take 0.05 us per lit bank (each unit pulse is
// rounded to a clock cycle; a host with a tight gap must do the arithmetic
// of Scan::row_cycles()). Example: 0 0 0 16000 makes a 17.87 us row. A panel
// with no Triggered table set uses the standard table
// divided by 3 (kTrigDerivedScale), as before this table existed. Scan mode
// 0 uses the tables the same way, with all columns lit in every window.
//
// TRIGGER EDGE. A Triggered row starts on the FALLING (HIGH -> LOW) edge of
// EINT unless the Triggered configuration says rising (flag bit 0 below). It
// is a rig property (which level the line clock has during the turnaround
// gap), so it is set, stored, erased and read back together with the
// Triggered table, and it is part of the configuration checksum. A panel
// with no Triggered table set uses the falling edge. Either way a line that
// stays at one level (a disconnected EINT is pulled LOW) gives no edge: the
// panel stays dark. (Plugging or unplugging a driven cable is itself an
// edge.) Gated is not affected (lit while EINT is HIGH).
// Rules for a host:
//   - Every SET_TRIG_WINDOWS (actions 0 and 1) sets the edge as well as the
//     table. A host that writes a table must send the edge its rig needs;
//     flags 0 means falling, not "leave as it is".
//   - Change the Triggered configuration with no Triggered frame showing
//     (send an all-off or any non-Triggered frame first), read page 1 back,
//     then start the Triggered display. A change sent while a Triggered
//     frame runs takes effect within about 1 ms, and rows in between can
//     still start on the old edge.
//   - A panel whose stored record is missing or unreadable runs the derived
//     table and the falling edge and lights normally. On a rising-edge rig
//     that puts its light into the scan line, not the gap. Before every
//     Triggered display the host must read page 1 of every panel and see
//     the applied bit, the edge and the windows it expects (the page 2
//     checksum is the short form). Sending the configuration with action 0
//     at the start of a session is a good habit but no substitute: the
//     3-byte confirmation does not prove a SET was accepted.
//   - Firmware from before this setting rejects a payload with a flag set
//     (PE05 glyph, three seconds, not synchronized to the trigger) and keeps
//     reporting 0 in page 1 byte [2].
//
//   SET_TRIG_WINDOWS  0x07, v3 header, 11-byte payload (13 bytes in all):
//     [0]     action   0 = apply now, do not store
//                      1 = apply now and store
//                      2 = erase the stored table and return to the derived
//                          table (standard / 3) and the falling edge now
//                          (bytes 1..9 are ignored)
//     [1]     flags    bit 0 trigger edge: 0 = falling, 1 = rising
//                      (kTrigRising). Bits 1..7 reserved, 0: a payload with
//                      one of them set is rejected.
//     [2..9]  window   4 x uint16 little-endian, ns per row at level 15,
//                      range 0. Limits as
//                      for the standard table (one at most 45000, the four
//                      together at most 48000). These are the scan's limits,
//                      not a rig's: the HOST must check the row length
//                      (above; not the bare sum), plus about 1 us trigger
//                      latency, against the scanner's gap and line period
//                      before it sets a table.
//     [10]    check    CRC-8/AUTOSAR over the command id (0x07) followed by
//                      payload bytes 0..9. The command id is covered so that
//                      bit errors cannot turn this command into 0x05 or 0x08,
//                      which have the same length.
//     Reply and timing: as SET_BANK_WINDOWS.
//
//   GET_BANK_WINDOWS page 1, payload format 2:
//       [0]      format = kFormatTrig
//       [1]      flags  bit 0 the scan runs the active configuration
//                       bit 1 a valid stored Triggered table exists
//                       bit 2 a table is set and equals the stored one
//                       bit 3 no table is set: the active one is derived
//                       bit 4 the last store or erase of this table failed
//                             (or its stored record did not read at boot)
//       [2]      active trigger flags, as byte [1] of SET_TRIG_WINDOWS
//                (0 if no table is set)
//       [3..10]  active Triggered windows. If none is set these are the
//                derived ones rounded to 1 ns; the scan computes them from
//                the standard table directly and can differ by one clock
//                cycle (6.7 ns) per window.
//       [11]     stored trigger flags, kNoStoredMode (0xFF) if there is no
//                stored table
//       [12..19] stored windows, 0 if there is none
//
// PANEL IDENTITY. The chip's unique 64-bit id (the same bytes as the USB
// serial number) needs no storage. The panel-info record is a label written
// when a panel is commissioned. Its TYPE CODE selects the panel's row of
// panel_types.h (scan mode, standard table, dead times); the codes are listed
// there. Serial and date are stored and reported and have no meaning to the
// firmware. A store or erase that changes the type takes effect when the
// flash work is done, as a reboot would: the row of the new type, then the
// stored 0x05 and 0x07 records; tables set for the session only are dropped.
// Store or erase with the display stopped. The command is accepted while an
// error glyph shows, so a panel that shows PE06 can be given its type.
//
//   SET_PANEL_INFO  0x08, v3 header, 11-byte payload (13 bytes in all):
//     [0]     action   1 = store, 2 = erase (bytes 1..9 are ignored)
//     [1]     reserved, 0
//     [2..3]  type     uint16 LE, panel type code
//     [4..7]  serial   uint32 LE, board serial number
//     [8..9]  date     uint16 LE, days since 2000-01-01
//     [10]    check    CRC-8/AUTOSAR over the command id (0x08) followed by
//                      payload bytes 0..9
//     Reply and timing: as SET_BANK_WINDOWS with action 1 or 2.
//
//   GET_BANK_WINDOWS page 2, payload format 3:
//       [0]      format = kFormatInfo
//       [1]      flags  bit 0 the scan runs the configuration the checksum
//                             describes (a change is applied within one frame)
//                       bit 1 a valid panel-info record exists
//                       bit 2 the type is known: the scan uses a row of
//                             panel_types.h and the panel shows frames.
//                             Clear: no label, or a type code without a row
//                             in this firmware; frames get PE06.
//                       bit 3 always set: this firmware has the type table,
//                             so bit 2 means what it says and the checksum
//                             covers 26 bytes. Firmware from before the type
//                             table sets neither bit 2 nor bit 3.
//                       bit 4 the last store or erase of the record failed,
//                             or a stored label was there at boot and did
//                             not read as valid: the panel then has no type,
//                             and it is not a new panel
//       [2..9]   chip id, 8 bytes, in the order of the USB serial string
//       [10..11] type, [12..15] serial, [16..17] date (0 if no record)
//       [18..19] configuration checksum, uint16 LE: CRC-16/CCITT-FALSE over 26
//                bytes: the active scan mode, the active standard windows
//                (8 bytes), one byte of Triggered state (bit 0: a table is
//                set, 0 = derived; bits 1..7: the active trigger flags
//                shifted left by one, so bit 1 = rising edge), and the
//                active Triggered windows (8 bytes), all as pages 0 and 1
//                report them, and the four dead times in use (8 bytes, uint16
//                LE, ns: the type's, which no page reports). Firmware from
//                before the type table covered the first 18 bytes only, so
//                its values differ. A quick way to compare panels
//                and to log a configuration; a 16-bit value can collide, so
//                read pages 0 and 1 where the exact tables matter.
//
// A host must check the format byte of every reply: firmware older than this
// ignores the page byte and answers every 0x06 with page 0 (format 1).

constexpr uint8_t kPageStd    = 0;
constexpr uint8_t kPageTrig   = 1;
constexpr uint8_t kPageInfo   = 2;
constexpr uint8_t kFormatTrig = 2;
constexpr uint8_t kFormatInfo = 3;
constexpr uint8_t kFlagDerived = 1u << 3;   // page 1: no Triggered table set
constexpr uint8_t kFlagTypeKnown = 1u << 2; // page 2: the type has a row; the panel shows frames
constexpr uint8_t kFlagTypeTable = 1u << 3; // page 2: always set by firmware that has the type table
constexpr size_t  kChipIdLen  = 8;

inline uint32_t get32(const uint8_t *p) {
  return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
inline void put32(uint8_t *p, uint32_t v) {
  p[0] = (uint8_t)v; p[1] = (uint8_t)(v >> 8); p[2] = (uint8_t)(v >> 16); p[3] = (uint8_t)(v >> 24);
}

inline bool same_windows(const uint16_t a[Bank::kNumBanks], const uint16_t b[Bank::kNumBanks]) {
  for (int k = 0; k < Bank::kNumBanks; k++) if (a[k] != b[k]) return false;
  return true;
}

// The Triggered windows a panel uses when no Triggered table is set: the
// standard table times `scale` (Triggered base / standard base, 1/3 in every
// build so far), rounded to the nearest ns. A bank that is on never reports 0
// (0 means "dark").
constexpr float kTrigDerivedScale = 1.0f / 3.0f;
inline void derive_trig(const uint16_t std_ns[Bank::kNumBanks], float scale,
                        uint16_t out[Bank::kNumBanks]) {
  for (int k = 0; k < Bank::kNumBanks; k++) {
    uint32_t v = (uint32_t)((float)std_ns[k] * scale + 0.5f);
    if (v == 0 && std_ns[k] != 0) v = 1;
    out[k] = (uint16_t)(v > 0xFFFFu ? 0xFFFFu : v);
  }
}

// Check byte of the 0x07 and 0x08 SET payloads: CRC-8 over the command id
// followed by payload bytes 0..9.
inline uint8_t set_check(uint8_t cmd_id, const uint8_t *payload) {
  uint8_t b[1 + kSetCheckedLen];
  b[0] = cmd_id;
  for (size_t i = 0; i < kSetCheckedLen; i++) b[1 + i] = payload[i];
  return crc8(b, sizeof(b));
}
constexpr uint8_t kCmdSetTrig = 0x07;
constexpr uint8_t kCmdSetInfo = 0x08;

// Trigger flags: byte [1] of SET_TRIG_WINDOWS, bytes [2] and [11] of the
// page 1 reply, byte [3] of the stored record.
constexpr uint8_t kTrigRising    = 1u << 0;   // Triggered row on the rising edge
constexpr uint8_t kTrigFlagsMask = kTrigRising;

// Parse a SET_TRIG_WINDOWS payload. False if the check byte is wrong, the
// action is unknown or, for actions 0 and 1, a reserved flag bit is set or
// the table breaks the limits. `w` and `flags` are untouched for erase and
// on false.
inline bool parse_set_trig(const uint8_t *payload, uint8_t &action, uint16_t w[Bank::kNumBanks],
                           uint8_t &flags) {
  if (set_check(kCmdSetTrig, payload) != payload[kSetCheckedLen]) return false;
  action = payload[0];
  if (action == kActionErase) return true;
  if (action != kActionApply && action != kActionStore) return false;
  if (payload[1] & ~kTrigFlagsMask) return false;
  uint16_t t[Bank::kNumBanks];
  for (int k = 0; k < Bank::kNumBanks; k++) t[k] = get16(payload + 2 + 2 * k);
  if (Bank::check_trig_windows(t) != Bank::WindowCheck::Ok) return false;
  for (int k = 0; k < Bank::kNumBanks; k++) w[k] = t[k];
  flags = payload[1];
  return true;
}

// Stored Triggered table: 'T' 'W', version, flags, 4 x uint16 LE, 2 reserved,
// CRC-16. A table with no flag set (falling edge) is written as version 1
// with 0 in the flags byte: byte for byte the record of the firmware from
// before the trigger edge could be set, so that firmware still reads it.
// Flags other than 0 make a version 2 record. Older firmware does not accept
// version 2 and runs the derived table and the falling edge instead (GET
// page 1 shows it): after a downgrade, check a rising-edge panel before use.
constexpr uint8_t kTrigRecordVersion   = 2;
constexpr uint8_t kTrigRecordVersionV1 = 1;

inline void pack_trig_record(const uint16_t w[Bank::kNumBanks], uint8_t flags,
                             uint8_t out[kRecordLen]) {
  out[0] = 'T'; out[1] = 'W';
  out[2] = flags ? kTrigRecordVersion : kTrigRecordVersionV1;
  out[3] = flags;
  for (int k = 0; k < Bank::kNumBanks; k++) put16(out + 4 + 2 * k, w[k]);
  out[12] = 0; out[13] = 0;
  put16(out + 14, crc16(out, 14));
}

inline bool unpack_trig_record(const uint8_t *in, size_t len, uint16_t w[Bank::kNumBanks],
                               uint8_t &flags) {
  if (len != kRecordLen) return false;
  if (in[0] != 'T' || in[1] != 'W') return false;
  if (in[2] != kTrigRecordVersion && in[2] != kTrigRecordVersionV1) return false;
  if (get16(in + 14) != crc16(in, 14)) return false;
  uint8_t f = (in[2] == kTrigRecordVersionV1) ? 0 : in[3];
  if (f & ~kTrigFlagsMask) return false;
  uint16_t t[Bank::kNumBanks];
  for (int k = 0; k < Bank::kNumBanks; k++) t[k] = get16(in + 4 + 2 * k);
  if (Bank::check_trig_windows(t) != Bank::WindowCheck::Ok) return false;
  for (int k = 0; k < Bank::kNumBanks; k++) w[k] = t[k];
  flags = f;
  return true;
}

struct TrigState {
  bool     set = false;                     // a Triggered table is set (else derived)
  uint8_t  flags = 0;                       // active trigger flags (0 when derived)
  uint16_t active[Bank::kNumBanks] = {0, 0, 0, 0};   // the table in use, set or derived
  bool     applied      = false;
  bool     stored_valid = false;
  uint8_t  stored_flags = 0;
  uint16_t stored[Bank::kNumBanks] = {0, 0, 0, 0};
  bool     store_failed = false;
};

inline uint8_t trig_flags_of(const TrigState &s) {
  uint8_t f = 0;
  if (s.applied) f |= kFlagApplied;
  if (s.stored_valid) f |= kFlagStoredValid;
  if (s.set && s.stored_valid && s.flags == s.stored_flags && same_windows(s.active, s.stored))
    f |= kFlagMatchStored;
  if (!s.set) f |= kFlagDerived;
  if (s.store_failed) f |= kFlagStoreFailed;
  return f;
}

inline void pack_trig_reply(const TrigState &s, uint8_t status, uint8_t *out) {
  out[0] = status;
  uint8_t *p = out + 1;
  p[0] = kFormatTrig;
  p[1] = trig_flags_of(s);
  p[2] = s.flags;
  for (int k = 0; k < Bank::kNumBanks; k++) put16(p + 3 + 2 * k, s.active[k]);
  p[11] = s.stored_valid ? s.stored_flags : kNoStoredMode;
  for (int k = 0; k < Bank::kNumBanks; k++)
    put16(p + 12 + 2 * k, s.stored_valid ? s.stored[k] : (uint16_t)0);
  out[kReplyLen - 1] = crc8(out, kReplyLen - 1);
}

// ---- Panel info ------------------------------------------------------------
struct Info {
  uint16_t type   = 0;
  uint32_t serial = 0;
  uint16_t date   = 0;   // days since 2000-01-01
};

inline bool same(const Info &a, const Info &b) {
  return a.type == b.type && a.serial == b.serial && a.date == b.date;
}

// Parse a SET_PANEL_INFO payload. Only store (1) and erase (2) exist.
inline bool parse_set_info(const uint8_t *payload, uint8_t &action, Info &info) {
  if (set_check(kCmdSetInfo, payload) != payload[kSetCheckedLen]) return false;
  action = payload[0];
  if (action == kActionErase) return true;
  if (action != kActionStore) return false;
  if (payload[1] != 0) return false;
  info.type   = get16(payload + 2);
  info.serial = get32(payload + 4);
  info.date   = get16(payload + 8);
  return true;
}

// Stored panel info: 'P' 'I', version, 0, type, serial, date, 2 reserved, CRC-16.
constexpr uint8_t kInfoRecordVersion = 1;

inline void pack_info_record(const Info &i, uint8_t out[kRecordLen]) {
  out[0] = 'P'; out[1] = 'I'; out[2] = kInfoRecordVersion; out[3] = 0;
  put16(out + 4, i.type); put32(out + 6, i.serial); put16(out + 10, i.date);
  out[12] = 0; out[13] = 0;
  put16(out + 14, crc16(out, 14));
}

inline bool unpack_info_record(const uint8_t *in, size_t len, Info &i) {
  if (len != kRecordLen) return false;
  if (in[0] != 'P' || in[1] != 'I' || in[2] != kInfoRecordVersion) return false;
  if (get16(in + 14) != crc16(in, 14)) return false;
  i.type = get16(in + 4); i.serial = get32(in + 6); i.date = get16(in + 10);
  return true;
}

// The configuration checksum of page 2: everything the scan uses.
constexpr size_t kConfigCrcLen = 2 + 6 * Bank::kNumBanks;
inline uint16_t config_crc(uint8_t mode, const uint16_t std_ns[Bank::kNumBanks],
                           bool trig_set, const uint16_t trig_ns[Bank::kNumBanks],
                           uint8_t trig_flags, const uint16_t dead_ns[Bank::kNumBanks]) {
  uint8_t b[kConfigCrcLen];
  b[0] = mode;
  for (int k = 0; k < Bank::kNumBanks; k++) put16(b + 1 + 2 * k, std_ns[k]);
  b[9] = (uint8_t)((trig_set ? 1 : 0) | (trig_flags << 1));
  for (int k = 0; k < Bank::kNumBanks; k++) put16(b + 10 + 2 * k, trig_ns[k]);
  for (int k = 0; k < Bank::kNumBanks; k++) put16(b + 18 + 2 * k, dead_ns[k]);
  return crc16(b, sizeof(b));
}

inline void pack_info_reply(const uint8_t chip_id[kChipIdLen], bool applied, bool info_valid,
                            const Info &info, bool type_known, bool store_failed,
                            uint16_t cfg_crc, uint8_t status, uint8_t *out) {
  out[0] = status;
  uint8_t *p = out + 1;
  p[0] = kFormatInfo;
  p[1] = (uint8_t)((applied ? kFlagApplied : 0) | (info_valid ? kFlagStoredValid : 0)
                   | (type_known ? kFlagTypeKnown : 0) | kFlagTypeTable
                   | (store_failed ? kFlagStoreFailed : 0));
  for (size_t k = 0; k < kChipIdLen; k++) p[2 + k] = chip_id[k];
  put16(p + 10, info_valid ? info.type : (uint16_t)0);
  put32(p + 12, info_valid ? info.serial : 0u);
  put16(p + 16, info_valid ? info.date : (uint16_t)0);
  put16(p + 18, cfg_crc);
  out[kReplyLen - 1] = crc8(out, kReplyLen - 1);
}

}  // namespace BankStore


#endif
