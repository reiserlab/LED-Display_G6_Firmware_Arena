#include "ArenaRows.h"

#include <EEPROM.h>

namespace ArenaRows {

uint8_t rows_   = kMaxRows;
uint8_t panels_ = (uint8_t)(kMaxRows * kCols);
uint8_t source_ = kSourceDefault;

namespace {

// EEPROM record, 5 bytes: 'G' '6' 'R', rows, ~rows. The complement byte
// catches a half-written or foreign record. Two copies, A then B. store()
// writes A completely, then B; begin() takes A if it checks out, else B. A
// reset while A is being written leaves B (the old value); a reset while B is
// being written leaves A (the new value).
constexpr uint8_t kMagic[]   = { 'G', '6', 'R' };
constexpr int     kRecordLen = (int)sizeof(kMagic) + 2;
constexpr int     kAddrA     = 0;
constexpr int     kAddrB     = 8;

enum Record : uint8_t { kValid, kBlank, kBad };

Record readRecord(int addr, uint8_t &rows_out) {
  uint8_t b[kRecordLen];
  bool blank = true;
  for (int i = 0; i < kRecordLen; ++i) {
    b[i] = EEPROM.read(addr + i);
    if (b[i] != 0xFF) blank = false;
  }
  if (blank) return kBlank;
  if (memcmp(b, kMagic, sizeof(kMagic)) != 0) return kBad;
  uint8_t r = b[sizeof(kMagic)];
  if ((uint8_t)~r != b[sizeof(kMagic) + 1]) return kBad;
  if (r < 1 || r > kMaxRows) return kBad;  // e.g. written by a build with more rows
  rows_out = r;
  return kValid;
}

void writeRecord(int addr, uint8_t r) {
  uint8_t b[kRecordLen];
  memcpy(b, kMagic, sizeof(kMagic));
  b[sizeof(kMagic)]     = r;
  b[sizeof(kMagic) + 1] = (uint8_t)~r;
  for (int i = 0; i < kRecordLen; ++i) EEPROM.update(addr + i, b[i]);  // update() skips equal bytes
}

void eraseRecord(int addr) {
  for (int i = 0; i < kRecordLen; ++i) EEPROM.update(addr + i, 0xFF);
}

void apply(uint8_t r, uint8_t src) {
  rows_   = r;
  panels_ = (uint8_t)(r * kCols);
  source_ = src;
}

}  // namespace

void begin() {
  uint8_t r = 0;
  Record a = readRecord(kAddrA, r);
  if (a == kValid) { apply(r, kSourceStored); return; }
  Record b = readRecord(kAddrB, r);
  if (b == kValid) { apply(r, kSourceStored); return; }
  apply(kMaxRows, (a == kBlank && b == kBlank) ? kSourceDefault : kSourceDamaged);
}

const char *store(uint8_t r) {
  if (r < 1 || r > kMaxRows) return "rows out of range for this build";
  uint8_t back = 0;
  writeRecord(kAddrA, r);
  if (readRecord(kAddrA, back) != kValid || back != r) return "EEPROM write did not verify";
  writeRecord(kAddrB, r);
  if (readRecord(kAddrB, back) != kValid || back != r) return "EEPROM write did not verify";
  apply(r, kSourceStored);
  return nullptr;
}

const char *clear() {
  uint8_t back = 0;
  eraseRecord(kAddrA);
  eraseRecord(kAddrB);
  if (readRecord(kAddrA, back) != kBlank || readRecord(kAddrB, back) != kBlank) return "EEPROM erase did not verify";
  apply(kMaxRows, kSourceDefault);
  return nullptr;
}

}  // namespace ArenaRows
